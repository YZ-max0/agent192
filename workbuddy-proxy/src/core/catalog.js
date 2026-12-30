import { MAX_CATALOG_BYTES, readBoundedJson } from "./bounded.js";
import { API_KEY_ENV, CONFIG_URL, DISCOVERY_TIMEOUT_MS, DISPLAY_NAME, EFFORTS, FALLBACK_MODELS, THINKING_LEVELS } from "./constants.js";
import { WorkBuddyError } from "./errors.js";
import { codeBuddyHeaders } from "./auth.js";

export function text(...values) {
  return values.find((value) => typeof value === "string" && value.length > 0);
}

export function positiveInteger(...values) {
  return values.find((value) => Number.isSafeInteger(value) && value > 0);
}

/** Per-model reasoning contract decoded from the /v3/config entry. */
export function remoteReasoning(raw, fallback) {
  const reasoning = raw.supportsReasoning ?? fallback?.reasoning ?? raw.onlyReasoning === true;
  if (!reasoning) return { reasoning: false };
  const declared = raw.thinkingLevelMap && typeof raw.thinkingLevelMap === "object" ? raw.thinkingLevelMap : undefined;
  const thinkingLevelMap = declared
    ? Object.fromEntries(THINKING_LEVELS.map((level) => [level,
        Object.hasOwn(declared, level) && (typeof declared[level] === "string" || declared[level] === null) ? declared[level] : null]))
    : { ...(fallback?.thinkingLevelMap ?? {}), ...(raw.onlyReasoning === true ? { off: null } : {}) };
  const effort = raw.reasoning?.effort;
  // 没有档位表时，服务端自己声明的默认档位必然可用：映射到自身，避免把默认档位判成不支持。
  if (!declared && EFFORTS.includes(effort) && thinkingLevelMap[effort] == null) thinkingLevelMap[effort] = effort;
  const defaultReasoningEffort = EFFORTS.includes(effort) && thinkingLevelMap[effort] !== null ? effort : undefined;
  return {
    reasoning: true,
    thinkingLevelMap,
    ...(defaultReasoningEffort ? { defaultReasoningEffort } : {}),
    ...(typeof raw.thinkingFormat === "string" ? { thinkingFormat: raw.thinkingFormat } : {}),
    ...(raw.onlyReasoning === true ? { onlyReasoning: true } : {}),
  };
}

/**
 * Only the models the current credential is allowed to use for the CLI agent are exposed:
 * data.agents[name=cli].models is the authorization result, data.models is the catalogue.
 */
export function modelsFromConfig(data, { fallbackModels = FALLBACK_MODELS } = {}) {
  const agents = Array.isArray(data?.agents) ? data.agents : data?.agent?.agents;
  const cli = Array.isArray(agents) ? agents.find((agent) => agent?.name === "cli") : undefined;
  const allowed = Array.isArray(cli?.models) ? cli.models : [];
  const source = Array.isArray(data?.models) ? data.models : [];
  const byId = new Map(source.map((model) => [model?.id, model]));
  return allowed.flatMap((id) => {
    const raw = byId.get(id);
    if (!raw) return [];
    const fallback = fallbackModels.find((model) => model.id === id);
    const contextWindow = positiveInteger(raw.maxInputTokens, raw.maxAllowedSize, fallback?.contextWindow);
    const maxTokens = positiveInteger(raw.maxOutputTokens, fallback?.maxTokens);
    if (!contextWindow || !maxTokens) return [];
    return [{
      id,
      name: text(raw.name, fallback?.name, id),
      contextWindow,
      maxTokens,
      supportsImages: raw.supportsImages === true || fallback?.supportsImages === true,
      ...remoteReasoning(raw, fallback),
    }];
  });
}

/** WorkBuddy accepts either credential style; API keys send both headers. */
export function authenticationHeaders(credential) {
  const value = typeof credential?.value === "string" ? credential.value.trim() : "";
  if (!value) {
    throw new WorkBuddyError(`缺少 ${DISPLAY_NAME} 凭据（${credential?.ref ?? API_KEY_ENV}）`, "missing_credential", {
      status: 401,
      type: "invalid_request_error",
    });
  }
  return { authorization: `Bearer ${value}`, ...(credential.kind === "bearer" ? {} : { "x-api-key": value }) };
}

const isAbortSignal = (value) => typeof value === "object" && value !== null && typeof value.addEventListener === "function" && typeof value.aborted === "boolean";

export async function fetchWorkBuddyModels(credential, options = {}) {
  const normalized = isAbortSignal(options) ? { signal: options } : options;
  const { signal, fetchImpl = fetch, timeoutMs = DISCOVERY_TIMEOUT_MS, configUrl = CONFIG_URL } = normalized;
  signal?.throwIfAborted?.();
  const timeout = AbortSignal.timeout(timeoutMs);
  const merged = signal ? AbortSignal.any([signal, timeout]) : timeout;

  let response;
  try {
    response = await fetchImpl(configUrl, {
      headers: { accept: "application/json", ...authenticationHeaders(credential), ...codeBuddyHeaders() },
      signal: merged,
    });
  } catch (error) {
    if (signal?.aborted) throw new WorkBuddyError(`${DISPLAY_NAME} 模型列表获取已取消`, "discovery_aborted", { status: 499, cause: error });
    if (error?.name === "TimeoutError") {
      throw new WorkBuddyError(`${DISPLAY_NAME} 模型配置接口超时（${timeoutMs}ms）`, "discovery_failed", { status: 504, type: "upstream_timeout", cause: error });
    }
    throw new WorkBuddyError(`无法连接 ${DISPLAY_NAME} 模型配置接口`, "discovery_failed", { status: 503, type: "upstream_unavailable", cause: error });
  }
  if (!response.ok) {
    throw new WorkBuddyError(`${DISPLAY_NAME} 模型配置接口返回 ${response.status}`, "discovery_failed", { status: 503, type: "upstream_unavailable", upstreamCode: String(response.status) });
  }
  const body = await readBoundedJson(response, MAX_CATALOG_BYTES, "上游模型目录");
  if (body?.code !== 0) {
    throw new WorkBuddyError(`${DISPLAY_NAME} 模型配置接口错误：${body?.msg ?? body?.code ?? "响应无法解析"}`, "discovery_failed", { status: 503, type: "upstream_unavailable" });
  }
  const models = modelsFromConfig(body.data);
  if (models.length === 0) {
    throw new WorkBuddyError(
      "上游没有返回 CLI 可用模型：凭据无效，或该 Key/账号未开通 CLI 模型权限",
      "discovery_failed",
      { status: 503, type: "upstream_unavailable" },
    );
  }
  return models;
}

/** Stable fingerprint used as a catalogue cache key: never the credential itself. */
export function credentialFingerprint(credential) {
  const value = typeof credential?.value === "string" ? credential.value : "";
  return `${credential?.kind ?? "api-key"}:${value.length}:…${value.slice(-4)}`;
}
