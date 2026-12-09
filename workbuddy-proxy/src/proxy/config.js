import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { CHAT_URL, CONFIG_URL, STREAM_IDLE_TIMEOUT_MS } from "../core/constants.js";
import { WorkBuddyError } from "../core/errors.js";

export const ACCESS_TOKEN_ENV = "WORKBUDDY_PROXY_TOKEN";
export const DEFAULTS = Object.freeze({
  host: "127.0.0.1",
  port: 8520,
  accessToken: "",
  auth: { mode: "api-key" },
  upstream: {
    chatUrl: CHAT_URL,
    configUrl: CONFIG_URL,
    catalogTtlMs: 600_000,
    // 建立响应头的上限：上游长时间不返回首字节时尽早失败
    responseTimeoutMs: 120_000,
    // 流式空闲上限：两个事件之间超过该时长即中止（对应插件的 STREAM_IDLE_TIMEOUT_MS）
    streamIdleTimeoutMs: STREAM_IDLE_TIMEOUT_MS,
    // 系统提示词兼容改写（对应插件 sanitizeWorkBuddyRequest 里的 rewrite）
    rewrite: {
      enabled: true,
      identity: "You are CodeBuddy, an AI coding assistant.",
      brands: ["DeepSeek Harness"],
      replacements: [],
    },
  },
  keys: { default: null, byUser: {}, fallback: "default" },
  models: { enabled: null, whitelist: null, hide: [], overrides: {}, add: [], defaultThinking: null },
});

function merge(base, patch) {
  if (patch === undefined || patch === null) return base;
  // base 为 null/数组/原始类型时不是容器：直接采用 patch（否则会对 null 做索引）。
  if (base === null || base === undefined || Array.isArray(base) || typeof base !== "object") return patch;
  const result = { ...base };
  for (const [key, value] of Object.entries(patch)) result[key] = merge(base[key], value);
  return result;
}

/** Load config.json (optional) and apply env overrides; never logs secrets. */
export async function loadConfig(path, env = process.env) {
  let raw = {};
  if (path) {
    try {
      raw = JSON.parse(await readFile(resolve(path), "utf8"));
    } catch (error) {
      if (error.code === "ENOENT") throw new WorkBuddyError(`配置文件不存在：${resolve(path)}`, "config_invalid", { status: 500 });
      throw new WorkBuddyError(`配置文件无法解析：${error.message}`, "config_invalid", { status: 500 });
    }
  }
  const config = merge(DEFAULTS, raw);
  if (path) config.configPath = resolve(path);
  if (env.WORKBUDDY_PROXY_PORT) config.port = Number(env.WORKBUDDY_PROXY_PORT);
  if (env.WORKBUDDY_PROXY_HOST) config.host = env.WORKBUDDY_PROXY_HOST;
  config.accessToken = raw.accessToken ?? env[ACCESS_TOKEN_ENV] ?? "";
  if (config.auth?.sessionFile) config.auth.sessionFile = resolve(config.auth.sessionFile);
  if (config.auth?.apiKeyFile) config.auth.apiKeyFile = resolve(config.auth.apiKeyFile);

  if (!Number.isInteger(config.port) || config.port <= 0 || config.port > 65535) {
    throw new WorkBuddyError(`端口无效：${config.port}`, "config_invalid", { status: 500 });
  }
  for (const key of ["hide", "add"]) {
    if (!Array.isArray(config.models?.[key])) config.models[key] = [];
  }
  if (config.keys?.byUser === null || typeof config.keys?.byUser !== "object") config.keys.byUser = {};
  if (config.keys.fallback !== "reject") config.keys.fallback = "default";
  if (config.models?.overrides === null || typeof config.models?.overrides !== "object") config.models.overrides = {};
  if (config.models?.defaultThinking !== null && typeof config.models?.defaultThinking !== "object") {
    config.models.defaultThinking = null;
  }

  const loopback = config.host === "127.0.0.1" || config.host === "localhost" || config.host === "::1";
  if (!loopback && !config.accessToken) {
    throw new WorkBuddyError(`监听 ${config.host} 时必须配置访问令牌（${ACCESS_TOKEN_ENV} 或 config.json 的 accessToken）`, "config_invalid", { status: 500 });
  }
  return config;
}

export function assertAuthorized(config, headers) {
  const expected = config.accessToken;
  if (!expected) return;
  const bearer = typeof headers.authorization === "string" && headers.authorization.startsWith("Bearer ")
    ? headers.authorization.slice(7).trim()
    : undefined;
  const provided = bearer ?? (typeof headers["x-api-key"] === "string" ? headers["x-api-key"].trim() : "");
  if (provided !== expected) {
    throw new WorkBuddyError("反代访问令牌无效", "invalid_api_key", { status: 401, type: "invalid_request_error" });
  }
}
