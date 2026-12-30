import { createServer } from "node:http";
import { randomUUID } from "node:crypto";
import { readFile, rename, unlink, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { codeBuddyHeaders } from "../core/auth.js";
import {
  activeWorkBuddySession,
  authenticationHeaders,
  credentialFingerprint,
  describeCredential,
  fetchWorkBuddyModels,
  probeWorkBuddyLogin,
  readSessionStore,
  resolveCredential,
  startWorkBuddyLogin,
  upsertWorkBuddySession,
  writeSessionStore,
} from "../core/index.js";
import { MAX_ERROR_BYTES, readBoundedJson } from "../core/bounded.js";
import { DISPLAY_NAME, EFFORTS } from "../core/constants.js";
import { WorkBuddyError, businessError, upstreamFailure } from "../core/errors.js";
import { repairToolHistory } from "../core/replay.js";
import { accumulate, createAggregate, deltaOf, finalizeAggregate, toOpenAIChunk, upstreamSSE } from "../core/sse.js";
import { resolveReasoning } from "../core/thinking.js";
import { assertAuthorized } from "./config.js";
import { applyKeysPatch, credentialAuthFor, describeKeys, requestUserId, sessionFileForUser } from "./keys.js";
import { applyModelOverrides } from "./models.js";
import { assertVisionSupport, buildUpstreamBody, requestedMaxTokens, toOpenAIModel } from "./openai.js";
import { createRewriter } from "./rewrite.js";

const MAX_BODY_BYTES = 64 * 1024 * 1024;

function log(event, fields = {}) {
  console.info(JSON.stringify({ at: new Date().toISOString(), event, ...fields }));
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        reject(new WorkBuddyError("请求体过大", "invalid_request_error", { status: 413, type: "invalid_request_error" }));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", (error) => reject(new WorkBuddyError(`读取请求失败：${error.message}`, "invalid_request_error", { status: 400 })));
  });
}

function sendJson(res, status, payload, headers = {}) {
  const body = JSON.stringify(payload);
  res.writeHead(status, { "content-type": "application/json; charset=utf-8", "content-length": Buffer.byteLength(body), ...headers });
  res.end(body);
}

function sendError(res, error) {
  if (error instanceof WorkBuddyError) {
    const { status, headers, body } = error.toOpenAI();
    // 429 显式禁止重试：openai-python / LangChain 会读 x-should-retry（见 _base_client.py），
    // 否则 DeerFlow 的 max_retries 会把限流当成瞬时故障反复重试、白烧配额。
    const retryHint = status === 429 ? { "x-should-retry": "false" } : {};
    sendJson(res, status, body, { ...headers, ...retryHint });
    return;
  }
  log("internal.error", { message: error?.message });
  sendJson(res, 500, { error: { message: error?.message ?? "内部错误", type: "internal_error", code: "internal_error" } });
}

/** Cached catalogue with a stale snapshot used only when refresh fails. */
function createCatalogStore(config, credentials) {
  const caches = new Map();
  const build = (raw) => {
    const { models, warnings } = applyModelOverrides(raw, config.models);
    for (const warning of warnings) log("models.override_warning", { message: warning });
    return { raw, models };
  };
  return {
    async get({ refresh = false, signal, auth } = {}) {
      const credential = await credentials.get({ signal, auth });
      // 目录只跟凭据有关（不同 Key 目录不同），缓存键就是凭据指纹。
      const fingerprint = credentialFingerprint(credential);
      const cached = caches.get(fingerprint);
      const fresh = cached && Date.now() - cached.at < config.upstream.catalogTtlMs;
      if (fresh && !refresh) return { ...cached, stale: false };
      try {
        const raw = await fetchWorkBuddyModels(credential, {
          signal,
          timeoutMs: config.upstream.discoveryTimeoutMs,
          configUrl: config.upstream.configUrl,
        });
        const built = build(raw);
        const entry = { fingerprint, at: Date.now(), raw: built.raw, models: built.models };
        caches.set(fingerprint, entry);
        return { ...entry, stale: false };
      } catch (error) {
        if (cached) return { ...cached, stale: true, error: error.message };
        throw error;
      }
    },
    peek() {
      return caches.values().next().value;
    },
    reset() {
      caches.clear();
    },
  };
}

function createCredentialProvider(config) {
  return {
    async get({ signal, auth } = {}) {
      // 没有公共密钥：调用方必须给出按用户解析好的 auth
      if (!auth) {
        throw new WorkBuddyError("请求缺少用户身份，无法选择密钥", "user_key_missing", { status: 403, type: "invalid_request_error" });
      }
      return resolveCredential(auth, { signal });
    },
  };
}

function requireModel(catalog, requested) {
  if (typeof requested !== "string" || requested.trim() === "") {
    throw new WorkBuddyError("缺少 model 参数", "invalid_request_error", { status: 400 });
  }
  const model = catalog.models.find((entry) => entry.id === requested);
  if (!model) {
    throw new WorkBuddyError(
      `模型 ${requested} 不在当前凭据的 CLI 授权列表内；可用：${catalog.models.map((m) => m.id).join(", ")}`,
      "model_not_available",
      { status: 400, type: "invalid_request_error" },
    );
  }
  return model;
}

export function createProxyServer(config) {
  const credentials = createCredentialProvider(config);
  const catalogStore = createCatalogStore(config, credentials);
  const rewriter = createRewriter(config.upstream.rewrite);

  /** 每次请求按 x-workbuddy-user 决定用哪把上游密钥。 */
  function authFor(req) {
    return credentialAuthFor(config, requestUserId(req.headers));
  }

  /** 系统提示词兼容改写 + 工具历史修复，两者都只作用于本次请求的副本。 */
  function prepareMessages(body, requestId) {
    const rewritten = rewriter.apply(body?.messages);
    if (rewritten.changed > 0) log("rewrite.applied", { request: requestId, messages: rewritten.changed });
    const repaired = repairToolHistory(rewritten.messages);
    const { toolCalls, toolMessages, messages } = repaired.changes;
    if (toolCalls + toolMessages + messages > 0) {
      log("history.repaired", { request: requestId, toolCalls, toolMessages, messages });
    }
    return { messages: repaired.messages, rewritten: rewritten.changed, repaired: toolCalls + toolMessages + messages };
  }

  /** 上游在 responseIdleMs 内没有任何事件时中止，避免连接一直挂着。 */
  function createIdleWatchdog(controller) {
    const idleMs = config.upstream.streamIdleTimeoutMs;
    let timer;
    let expired = false;
    const arm = () => {
      clearTimeout(timer);
      if (!Number.isFinite(idleMs) || idleMs <= 0) return;
      timer = setTimeout(() => {
        expired = true;
        controller.abort();
      }, idleMs);
      timer.unref?.();
    };
    return { arm, stop: () => clearTimeout(timer), get expired() { return expired; } };
  }

  async function handleModels(req, res, url) {
    assertAuthorized(config, req.headers);
    const requested = decodeURIComponent(url.pathname.replace(/^\/v1\/models\/?/, ""));
    const catalog = await catalogStore.get({ refresh: url.searchParams.get("refresh") === "1", auth: authFor(req) });
    if (requested) {
      const model = requireModel(catalog, requested);
      sendJson(res, 200, toOpenAIModel(model));
      return;
    }
    sendJson(res, 200, {
      object: "list",
      data: catalog.models.map(toOpenAIModel),
      ...(catalog.stale ? { workbuddy: { stale: true, error: catalog.error } } : {}),
    });
  }

  async function handleChat(req, res, body) {
    assertAuthorized(config, req.headers);
    const requestId = randomUUID();
    const started = Date.now();
    const auth = authFor(req);
    if (auth.userId || auth.source !== "legacy") {
      log("chat.auth", { request: requestId, source: auth.source, user: auth.userId || null });
    }
    const catalog = await catalogStore.get({ auth });
    const model = requireModel(catalog, body.model);
    assertVisionSupport(model, body);
    const reasoning = resolveReasoning(model, body.reasoning_effort);
    for (const warning of reasoning.warnings) log("reasoning.warning", { request: requestId, message: warning });
    const { maxTokens, clamped, requested } = requestedMaxTokens(body, model);
    if (clamped) log("max_tokens.clamped", { request: requestId, requested, limit: model.maxTokens });

    const wantsStream = body.stream === true;
    const prepared = prepareMessages(body, requestId);
    const messages = prepared.messages;
    const outgoing = Array.isArray(messages) ? { ...body, messages } : body;
    const upstreamBody = buildUpstreamBody(outgoing, model, { reasoning: reasoning.params, maxTokens });
    log("chat.request", {
      request: requestId,
      model: model.id,
      auth: auth.source,
      user: auth.userId || null,
      stream: wantsStream,
      messages: Array.isArray(messages) ? messages.length : 0,
      tools: Array.isArray(body.tools) ? body.tools.length : 0,
      bodyBytes: Buffer.byteLength(JSON.stringify(upstreamBody)),
      rewritten: prepared.rewritten,
      repaired: prepared.repaired,
    });
    const credential = await credentials.get({ auth });
    const controller = new AbortController();
    const abortUpstream = () => controller.abort();
    res.on("close", abortUpstream);

    const responseDeadline = Number.isFinite(config.upstream.responseTimeoutMs) && config.upstream.responseTimeoutMs > 0
      ? AbortSignal.timeout(config.upstream.responseTimeoutMs)
      : undefined;

    let upstream;
    try {
      upstream = await fetch(config.upstream.chatUrl, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          accept: "text/event-stream",
          ...authenticationHeaders(credential),
          ...codeBuddyHeaders(),
        },
        body: JSON.stringify(upstreamBody),
        signal: responseDeadline ? AbortSignal.any([controller.signal, responseDeadline]) : controller.signal,
      });
    } catch (error) {
      res.off("close", abortUpstream);
      if (controller.signal.aborted) return;
      if (error?.name === "TimeoutError") {
        throw new WorkBuddyError(`${DISPLAY_NAME} 推理接口在 ${config.upstream.responseTimeoutMs}ms 内未返回响应`, "upstream_timeout", {
          status: 504,
          type: "upstream_timeout",
          cause: error,
        });
      }
      throw new WorkBuddyError(`无法连接 WorkBuddy 推理接口：${error.message}`, "upstream_unavailable", {
        status: 503,
        type: "upstream_unavailable",
        cause: error,
      });
    }

    const contentType = upstream.headers.get("content-type") ?? "";
    if (!upstream.ok || !contentType.includes("text/event-stream")) {
      const payload = await readBoundedJson(upstream, MAX_ERROR_BYTES, "上游错误").catch(() => null);
      if (!upstream.ok || payload?.error || businessError(payload)) {
        res.off("close", abortUpstream);
        throw upstreamFailure({ status: upstream.status, headers: upstream.headers, payload, fallbackMessage: payload?.message });
      }
      log("chat.completed", { request: requestId, model: model.id, ms: Date.now() - started, stream: false });
      sendJson(res, 200, { ...payload, object: "chat.completion", model: model.id });
      res.off("close", abortUpstream);
      return;
    }

    if (!wantsStream) {
      const state = createAggregate();
      const watchdog = createIdleWatchdog(controller);
      try {
        watchdog.arm();
        let firstChunk = 0;
        for await (const event of upstreamSSE(upstream.body, { signal: controller.signal })) {
          if (event.done) break;
          if (firstChunk === 0) {
            firstChunk = Date.now();
            log("chat.first_chunk", { request: requestId, ms: firstChunk - started });
          }
          watchdog.arm();
          accumulate(state, event.payload);
        }
      } catch (error) {
        res.off("close", abortUpstream);
        if (watchdog.expired) {
          throw new WorkBuddyError(`WorkBuddy 流在 ${config.upstream.streamIdleTimeoutMs}ms 内没有数据`, "upstream_idle_timeout", {
            status: 504,
            type: "upstream_timeout",
          });
        }
        throw error;
      } finally {
        watchdog.stop();
      }
      res.off("close", abortUpstream);
      void upstream.body?.cancel?.().catch(() => {});
      if (state.finishReason === undefined && state.content === "" && state.toolCalls.size === 0 && !state.reasoning) {
        throw new WorkBuddyError("WorkBuddy 未返回可用内容", "upstream_incomplete_stream", { status: 502, type: "upstream_error" });
      }
      log("chat.completed", { request: requestId, model: model.id, ms: Date.now() - started, stream: false, finish: state.finishReason });
      sendJson(res, 200, finalizeAggregate(state, { model: model.id, created: Math.floor(started / 1000) }));
      return;
    }

    res.writeHead(200, {
      "content-type": "text/event-stream; charset=utf-8",
      "cache-control": "no-cache, no-transform",
      connection: "keep-alive",
      "x-request-id": requestId,
    });

    let finished = false;
    let id;
    const created = Math.floor(started / 1000);
    const watchdog = createIdleWatchdog(controller);
    try {
      watchdog.arm();
      let firstChunk = 0;
      for await (const event of upstreamSSE(upstream.body, { signal: controller.signal })) {
        if (event.done) break;
        if (firstChunk === 0) {
          firstChunk = Date.now();
          log("chat.first_chunk", { request: requestId, ms: firstChunk - started });
        }
        watchdog.arm();
        const chunk = toOpenAIChunk(event.payload, { model: model.id, id, created });
        if (chunk.id) id = chunk.id;
        if (deltaOf(event.payload).finishReason) finished = true;
        res.write(`data: ${JSON.stringify(chunk)}\n\n`);
      }
      if (!finished && !controller.signal.aborted) {
        res.write(`data: ${JSON.stringify({ error: { message: "WorkBuddy 流式响应未给出结束原因，按不完整响应处理", type: "upstream_error", code: "upstream_incomplete_stream" } })}\n\n`);
      }
      log("chat.completed", { request: requestId, model: model.id, ms: Date.now() - started, stream: true, finished });
    } catch (error) {
      const timedOut = watchdog.expired;
      if (!controller.signal.aborted || timedOut) {
        const code = timedOut ? "upstream_idle_timeout" : error.code ?? "upstream_error";
        const message = timedOut ? `WorkBuddy 流在 ${config.upstream.streamIdleTimeoutMs}ms 内没有数据` : error.message;
        log("chat.stream_error", { request: requestId, code, message });
        if (!res.writableEnded) res.write(`data: ${JSON.stringify({ error: { message, type: "upstream_error", code } })}\n\n`);
      }
    } finally {
      watchdog.stop();
      res.off("close", abortUpstream);
      void upstream.body?.cancel?.().catch(() => {});
      if (!controller.signal.aborted && !res.writableEnded) {
        res.write("data: [DONE]\n\n");
        res.end();
      }
    }
  }

  /** 读当前配置文件 → 变换 → 原子写回（保留其它字段，权限 600）。 */
  async function persistProxyConfig(mutate) {
    const path = config.configPath;
    if (!path) {
      throw new WorkBuddyError("启动时未指定 --config，无法持久化配置", "config_invalid", { status: 500 });
    }
    const current = JSON.parse(await readFile(path, "utf8").catch(() => "{}"));
    const next = mutate(current);
    const temporary = `${path}.tmp-${process.pid}`;
    await writeFile(temporary, `${JSON.stringify(next, null, 2)}\n`, { mode: 0o600 });
    await rename(temporary, path);
  }

  /** 上游完整目录 + 每个模型是否被选中（enabled）。 */
  /** 管理接口也要按调用者身份取凭据：优先请求头 x-workbuddy-user，其次 query / body 的 userId。 */
  function adminAuth(req, url, body) {
    const fromHeader = requestUserId(req.headers);
    const userId = fromHeader || String(url?.searchParams?.get("userId") ?? body?.userId ?? "").trim();
    if (!userId) {
      throw new WorkBuddyError("必须指定 userId：没有公共密钥，管理接口也要按用户取凭据", "invalid_request_error", { status: 400 });
    }
    return credentialAuthFor(config, userId);
  }

  async function handleAdminModels(req, res, url) {
    assertAuthorized(config, req.headers);
    const entry = await catalogStore.get({ refresh: url.searchParams.get("refresh") === "1", auth: adminAuth(req, url) });
    const raw = entry.raw ?? entry.models;
    const active = new Set(entry.models.map((model) => model.id));
    sendJson(res, 200, {
      ok: true,
      total: raw.length,
      count: active.size,
      stale: entry.stale === true,
      models: raw.map((model) => ({
        id: model.id,
        name: model.name,
        contextWindow: model.contextWindow,
        maxTokens: model.maxTokens,
        supportsVision: model.supportsImages,
        thinking: model.reasoning
          ? { levels: Object.entries(model.thinkingLevelMap ?? {}).filter(([, value]) => typeof value === "string").map(([level]) => level), default: model.defaultReasoningEffort ?? null, required: model.onlyReasoning === true }
          : null,
        enabled: active.has(model.id),
      })),
    });
  }

  /** 每个模型当前的"允许档位 / 默认档 / 来源"，供界面渲染。 */
  function buildThinkingView(entry) {
    const raw = new Map((entry.raw ?? entry.models).map((model) => [model.id, model]));
    const overrides = config.models.overrides ?? {};
    return {
      ok: true,
      global: {
        levels: config.models.defaultThinking?.levels ?? [],
        default: config.models.defaultThinking?.default ?? null,
      },
      models: entry.models.map((model) => {
        const effectiveLevels = Object.entries(model.thinkingLevelMap ?? {})
          .filter(([, value]) => typeof value === "string")
          .map(([level]) => level);
        const upstreamLevels = Object.entries(raw.get(model.id)?.thinkingLevelMap ?? {})
          .filter(([, value]) => typeof value === "string")
          .map(([level]) => level);
        const override = overrides[model.id];
        const hasOverride = Boolean(override && typeof override === "object"
          && (override.thinking !== undefined || override.reasoningEfforts !== undefined || override.reasoning_efforts !== undefined));
        return {
          id: model.id,
          name: model.name,
          required: model.onlyReasoning === true,
          effectiveLevels,
          upstreamLevels,
          default: model.defaultReasoningEffort ?? null,
          source: hasOverride ? "override" : upstreamLevels.length > 0 ? "upstream" : "global",
        };
      }),
    };
  }

  /** 校验并合并一次思考强度设置；纯函数，便于先校验后落盘。 */
  function applyThinkingPatch(models, entry, body) {
    const known = new Map(entry.models.map((model) => [model.id, model]));
    const wantedDefault = body?.default;
    if (wantedDefault !== undefined && wantedDefault !== null && !EFFORTS.includes(wantedDefault)) {
      throw new WorkBuddyError(`未知档位 ${wantedDefault}；可用：${EFFORTS.join("/")}`, "invalid_request_error", { status: 400 });
    }
    const patches = body?.models ?? {};
    if (patches === null || typeof patches !== "object" || Array.isArray(patches)) {
      throw new WorkBuddyError("models 必须是对象", "invalid_request_error", { status: 400 });
    }
    const next = { ...models, overrides: { ...(models.overrides ?? {}) } };

    if (wantedDefault !== undefined && wantedDefault !== null) {
      const existing = models.defaultThinking && typeof models.defaultThinking === "object" ? models.defaultThinking : {};
      const levels = Array.isArray(existing.levels) && existing.levels.length > 0 ? existing.levels : EFFORTS.slice(0, 4);
      if (!levels.includes(wantedDefault)) {
        throw new WorkBuddyError(`全局默认档 ${wantedDefault} 不在允许集合 ${levels.join("/")} 内`, "invalid_request_error", { status: 400 });
      }
      next.defaultThinking = { ...existing, levels, default: wantedDefault, required: existing.required !== false };
    }

    for (const [id, patch] of Object.entries(patches)) {
      const model = known.get(id);
      if (!model) throw new WorkBuddyError(`模型 ${id} 不在当前目录内`, "invalid_request_error", { status: 400 });
      const base = next.overrides[id] && typeof next.overrides[id] === "object" ? { ...next.overrides[id] } : {};

      if (patch === null) {
        delete base.thinking;
        if (Object.keys(base).length === 0) delete next.overrides[id];
        else next.overrides[id] = base;
        continue;
      }
      if (typeof patch !== "object" || Array.isArray(patch)) {
        throw new WorkBuddyError(`模型 ${id} 的设置必须是对象或 null`, "invalid_request_error", { status: 400 });
      }

      const currentLevels = Array.isArray(base.thinking?.levels)
        ? base.thinking.levels
        : Object.entries(model.thinkingLevelMap ?? {}).filter(([, value]) => typeof value === "string").map(([level]) => level);
      const levels = Array.isArray(patch.levels) ? patch.levels : currentLevels;
      if (!Array.isArray(levels) || levels.length === 0) {
        throw new WorkBuddyError(`模型 ${id} 必须至少保留一个档位`, "invalid_request_error", { status: 400 });
      }
      const unknown = levels.filter((level) => !EFFORTS.includes(level));
      if (unknown.length > 0) {
        throw new WorkBuddyError(`模型 ${id} 含未知档位：${unknown.join(", ")}`, "invalid_request_error", { status: 400 });
      }
      if (patch.default !== undefined && patch.default !== null && !levels.includes(patch.default)) {
        throw new WorkBuddyError(`模型 ${id} 的默认档 ${patch.default} 不在允许集合内`, "invalid_request_error", { status: 400 });
      }
      const requestedDefault = patch.default ?? base.thinking?.default ?? levels[0];
      const defaultLevel = levels.includes(requestedDefault) ? requestedDefault : levels[0];
      next.overrides[id] = {
        ...base,
        thinking: { levels: [...levels], default: defaultLevel, required: patch.required ?? base.thinking?.required ?? model.onlyReasoning === true },
      };
    }
    return next;
  }

  const LOGIN_TTL_MS = 10 * 60_000;
  /** userId → 进行中的登录（空串代表实例级共享账号）。 */
  const pendingLogins = new Map();

  function sessionFileFor(userId) {
    if (!userId) {
      throw new WorkBuddyError("必须指定 userId：登录会话只属于个人，没有公共会话", "invalid_request_error", { status: 400 });
    }
    return sessionFileForUser(dirname(config.configPath ?? "."), userId);
  }

  async function saveSession(userId, result) {
    if (!userId) throw new WorkBuddyError("必须指定 userId：登录会话只属于个人，没有公共会话", "invalid_request_error", { status: 400 });
    const file = sessionFileFor(userId);
    const existing = await readSessionStore(file).catch(() => undefined);
    const store = upsertWorkBuddySession(existing ?? { sessions: [], activeId: undefined }, result);
    await writeSessionStore(file, store);
    const session = activeWorkBuddySession(store);

    const nextKeys = { ...(config.keys ?? {}), byUser: { ...(config.keys?.byUser ?? {}) } };
    const previous = nextKeys.byUser[userId] && typeof nextKeys.byUser[userId] === "object" ? { ...nextKeys.byUser[userId] } : {};
    delete previous.apiKey;
    nextKeys.byUser[userId] = { ...previous, sessionFile: file, label: session.label };
    await persistProxyConfig((current) => ({ ...current, keys: nextKeys }));
    config.keys = nextKeys;
    catalogStore.reset();
    log("admin.login_saved", { userId: userId || null, sessionId: session.id, label: session.label });
    return session;
  }

  /** 读磁盘上该用户已保存的会话（没有就 null）。页面刷新后靠它恢复"已登录"。 */
  async function savedSessionFor(userId) {
    let store;
    try {
      store = await readSessionStore(sessionFileFor(userId));
    } catch {
      return null;
    }
    const session = activeWorkBuddySession(store);
    if (!session) return null;
    const refreshExpiresAt = Number(session?.auth?.refreshExpiresAt);
    if (Number.isFinite(refreshExpiresAt) && refreshExpiresAt <= Date.now()) return null;
    return session;
  }

  /**
   * 浏览器账号登录：每个 DeerFlow 用户各自一份会话（userId 为空时是实例级共享账号）。
   * 反代在后台探测，页面只展示链接与状态，因此无头服务器也能用。
   */
  async function handleAdminLogin(req, res, url, body) {
    assertAuthorized(config, req.headers);
    const userId = String(body?.userId ?? url.searchParams.get("userId") ?? "").trim();
    if (!userId) {
      throw new WorkBuddyError("必须指定 userId：登录会话只属于个人，没有公共会话", "invalid_request_error", { status: 400 });
    }
    const slot = userId;

    if (url.pathname === "/admin/login/start") {
      const pending = await startWorkBuddyLogin({});
      const at = Date.now();
      pendingLogins.set(slot, { ...pending, at, userId });
      log("admin.login_started", { userId: userId || null, expiresAt: at + LOGIN_TTL_MS });
      sendJson(res, 200, { ok: true, authUrl: pending.authUrl, expiresAt: at + LOGIN_TTL_MS });
      return;
    }

    if (url.pathname === "/admin/login/status") {
      const pending = pendingLogins.get(slot);
      if (!pending) {
        // 没有进行中的登录：看看磁盘上有没有已经保存的会话（页面刷新后仍要显示已登录）
        const saved = await savedSessionFor(userId);
        if (saved) {
          sendJson(res, 200, { status: "ok", restored: true, userId, account: { id: saved.id, label: saved.label } });
          return;
        }
        sendJson(res, 200, { status: "idle", userId: userId || null });
        return;
      }
      if (Date.now() - pending.at > LOGIN_TTL_MS) {
        pendingLogins.delete(slot);
        sendJson(res, 200, { status: "expired", userId: userId || null });
        return;
      }
      let result;
      try {
        result = await probeWorkBuddyLogin(pending);
      } catch (error) {
        pendingLogins.delete(slot);
        sendJson(res, 200, { status: "error", message: error.message, userId: userId || null });
        return;
      }
      if (result.status !== "ok") {
        sendJson(res, 200, { status: "pending", userId: userId || null });
        return;
      }
      pendingLogins.delete(slot);
      const session = await saveSession(userId, result);
      sendJson(res, 200, { status: "ok", userId: userId || null, account: { id: session.id, label: session.label } });
      return;
    }

    if (url.pathname === "/admin/login/logout") {
      pendingLogins.delete(slot);
      await unlink(sessionFileFor(userId)).catch(() => {});
      const nextKeys = { ...(config.keys ?? {}), byUser: { ...(config.keys?.byUser ?? {}) } };
      const entry = nextKeys.byUser[userId] && typeof nextKeys.byUser[userId] === "object" ? { ...nextKeys.byUser[userId] } : {};
      delete entry.sessionFile;
      // 只剩登录留下的 label 时整条移除；用户自己的 Key 必须保留。
      if (typeof entry.apiKey === "string" && entry.apiKey.trim() !== "") nextKeys.byUser[userId] = entry;
      else delete nextKeys.byUser[userId];
      await persistProxyConfig((current) => ({ ...current, keys: nextKeys }));
      config.keys = nextKeys;
      catalogStore.reset();
      log("admin.login_cleared", { userId: userId || null });
      sendJson(res, 200, { ok: true, userId: userId || null });
      return;
    }

    throw new WorkBuddyError("未知路由", "not_found", { status: 404 });
  }

  /** 密钥管理：列表只回指纹；写入前先用新 Key 拉一次目录验证。 */
  async function handleAdminKeys(req, res, body) {
    assertAuthorized(config, req.headers);
    const fingerprintOf = (value) => credentialFingerprint({ kind: "api-key", value, source: "config" });

    if (req.method === "GET") {
      sendJson(res, 200, describeKeys(config, fingerprintOf));
      return;
    }

    // 不再有公共密钥：所有写入都必须带 userId（管理员为自己或为他人）。
    const targetUser = typeof body?.userId === "string" ? body.userId.trim() : "";
    if (!targetUser) {
      throw new WorkBuddyError("必须指定 userId：密钥只属于个人，没有公共密钥", "invalid_request_error", { status: 400 });
    }
    const nextKeys = applyKeysPatch(config.keys, { ...body, userId: targetUser });
    const candidate = body?.apiKey;
    if (typeof candidate === "string" && candidate.trim() !== "") {
      try {
        await fetchWorkBuddyModels(
          { kind: "api-key", value: candidate.trim(), source: "config" },
          { timeoutMs: config.upstream.discoveryTimeoutMs, configUrl: config.upstream.configUrl },
        );
      } catch (error) {
        throw new WorkBuddyError(`新密钥不可用：${error.message}`, "invalid_api_key", { status: 400, type: "invalid_request_error" });
      }
    }

    await persistProxyConfig((current) => ({ ...current, keys: nextKeys }));
    config.keys = nextKeys;
    catalogStore.reset();
    log("admin.keys_updated", {
      userId: targetUser,
      removed: body?.apiKey === null,
    });
    sendJson(res, 200, describeKeys(config, fingerprintOf));
  }

  async function handleAdminThinking(req, res, body, url) {
    assertAuthorized(config, req.headers);
    if (req.method === "GET") {
      sendJson(res, 200, buildThinkingView(await catalogStore.get({ auth: adminAuth(req, url) })));
      return;
    }

    const entry = await catalogStore.get({ auth: adminAuth(req, url, body) });
    const nextModels = applyThinkingPatch(config.models, entry, body);
    await persistProxyConfig((current) => ({ ...current, models: nextModels }));
    config.models = nextModels;
    catalogStore.reset();
    log("admin.thinking_updated", {
      globalDefault: body?.default ?? null,
      models: Object.keys(body?.models ?? {}).length,
    });
    sendJson(res, 200, buildThinkingView(await catalogStore.get({ auth: adminAuth(req, url, body) })));
  }

  async function handleAdminModelsWrite(req, res, body, url) {
    assertAuthorized(config, req.headers);
    const enabled = body?.enabled;
    if (!Array.isArray(enabled) || enabled.some((id) => typeof id !== "string")) {
      throw new WorkBuddyError("enabled 必须是模型 id 数组", "invalid_request_error", { status: 400 });
    }
    const entry = await catalogStore.get({ auth: adminAuth(req, url, body) });
    const known = new Set((entry.raw ?? entry.models).map((model) => model.id));
    const unknown = enabled.filter((id) => !known.has(id));
    if (unknown.length > 0) {
      throw new WorkBuddyError(`这些模型不在当前目录：${unknown.join(", ")}`, "invalid_request_error", { status: 400 });
    }

    const selection = [...new Set(enabled)].sort();
    await persistProxyConfig((current) => ({
      ...current,
      models: { ...(current.models ?? {}), enabled: selection },
    }));
    config.models = { ...config.models, enabled: selection };
    catalogStore.reset();
    log("admin.models_updated", { enabled: selection.length, total: known.size });
    sendJson(res, 200, { ok: true, enabled: selection.length, total: known.size });
  }

  async function handleAdminStatus(req, res, url) {
    assertAuthorized(config, req.headers);
    const userId = requestUserId(req.headers) || (url?.searchParams?.get("userId") ?? "").trim();
    let auth;
    let credentialError = null;
    try {
      auth = credentialAuthFor(config, userId);
    } catch (error) {
      credentialError = error.message;
    }
    let credential = null;
    if (auth) {
      try {
        credential = await credentials.get({ auth });
      } catch (error) {
        credentialError = error.message;
      }
    }
    const cached = catalogStore.peek();
    sendJson(res, 200, {
      ok: true,
      userId: userId || null,
      credential: {
        ...(credential ? describeCredential(credential) : { kind: "none", source: "none" }),
        fingerprint: credential ? credentialFingerprint(credential) : null,
        source: auth?.source ?? "none",
      },
      ...(credentialError ? { credentialError } : {}),
      models: cached ? { count: cached.models.length, total: (cached.raw ?? cached.models).length, ageMs: Date.now() - cached.at } : null,
      rewrite: { enabled: config.upstream.rewrite?.enabled === true, brands: config.upstream.rewrite?.brands ?? [] },
      limits: { streamIdleTimeoutMs: config.upstream.streamIdleTimeoutMs, responseTimeoutMs: config.upstream.responseTimeoutMs },
    });
  }


  const server = createServer(async (req, res) => {
    const url = new URL(req.url ?? "/", `http://${req.headers.host ?? "localhost"}`);
    try {
      if (req.method === "GET" && url.pathname === "/healthz") {
        const cached = catalogStore.peek();
        sendJson(res, 200, {
          ok: true,
          // 没有公共凭据：healthz 不再报告某个全局凭据，按需用 /admin/status?userId=
          credential: null,
          models: cached ? { count: cached.models.length, ageMs: Date.now() - cached.at } : null,
        });
        return;
      }
      if (req.method === "GET" && url.pathname === "/admin/status") {
        await handleAdminStatus(req, res, url);
        return;
      }
      if (url.pathname.startsWith("/admin/login/")) {
        let body;
        if (req.method === "POST") {
          const raw = await readBody(req);
          try {
            body = raw.trim() === "" ? {} : JSON.parse(raw);
          } catch {
            throw new WorkBuddyError("请求体不是合法 JSON", "invalid_request_error", { status: 400 });
          }
        }
        await handleAdminLogin(req, res, url, body);
        return;
      }
      if (url.pathname === "/admin/keys") {
        if (req.method === "GET") {
          await handleAdminKeys(req, res, undefined);
          return;
        }
        if (req.method === "POST") {
          const raw = await readBody(req);
          let body;
          try {
            body = JSON.parse(raw);
          } catch {
            throw new WorkBuddyError("请求体不是合法 JSON", "invalid_request_error", { status: 400 });
          }
          await handleAdminKeys(req, res, body);
          return;
        }
      }
      if (url.pathname === "/admin/thinking") {
        if (req.method === "GET") {
          await handleAdminThinking(req, res, undefined, url);
          return;
        }
        if (req.method === "POST") {
          const raw = await readBody(req);
          let body;
          try {
            body = JSON.parse(raw);
          } catch {
            throw new WorkBuddyError("请求体不是合法 JSON", "invalid_request_error", { status: 400 });
          }
          await handleAdminThinking(req, res, body, url);
          return;
        }
      }
      if (url.pathname === "/admin/models") {
        if (req.method === "GET") {
          await handleAdminModels(req, res, url);
          return;
        }
        if (req.method === "POST") {
          const raw = await readBody(req);
          let body;
          try {
            body = JSON.parse(raw);
          } catch {
            throw new WorkBuddyError("请求体不是合法 JSON", "invalid_request_error", { status: 400 });
          }
          await handleAdminModelsWrite(req, res, body, url);
          return;
        }
      }
      if (req.method === "GET" && url.pathname.startsWith("/v1/models")) {
        await handleModels(req, res, url);
        return;
      }
      if (req.method === "POST" && url.pathname === "/v1/chat/completions") {
        const raw = await readBody(req);
        let body;
        try {
          body = JSON.parse(raw);
        } catch {
          throw new WorkBuddyError("请求体不是合法 JSON", "invalid_request_error", { status: 400 });
        }
        await handleChat(req, res, body);
        return;
      }
      sendJson(res, 404, { error: { message: `未知路由 ${req.method} ${url.pathname}`, type: "invalid_request_error", code: "not_found" } });
    } catch (error) {
      if (!res.headersSent) sendError(res, error);
      else res.end();
    }
  });

  return { server, catalogStore };
}