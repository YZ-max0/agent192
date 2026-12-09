import { WorkBuddyError } from "../core/errors.js";

/** 请求头名：DeerFlow 侧注入当前登录用户（由网关 contextvar 解析，客户端无法伪造）。 */
export const USER_HEADER = "x-workbuddy-user";

export function requestUserId(headers) {
  const raw = headers?.[USER_HEADER];
  const value = Array.isArray(raw) ? raw[0] : raw;
  return typeof value === "string" ? value.trim() : "";
}

/**
 * 决定这次请求用哪把上游密钥：
 *   1. keys.byUser[userId] —— 该用户自己的 Key
 *   2. keys.default       —— 公共 Key（fallback=default 时）
 *   3. config.auth        —— 兼容旧配置（api-key / 浏览器会话）
 * fallback=reject 时，带了 userId 却没有专属 Key 直接 403，严格隔离。
 */
export function credentialAuthFor(config, userId) {
  const id = typeof userId === "string" ? userId.trim() : "";
  const owned = id ? config.keys?.byUser?.[id] : undefined;
  if (owned && typeof owned.apiKey === "string" && owned.apiKey.trim() !== "") {
    return { mode: "api-key", apiKey: owned.apiKey.trim(), source: "user", userId: id };
  }

  if (id && (config.keys?.fallback ?? "default") === "reject") {
    throw new WorkBuddyError(`用户 ${id} 尚未绑定 WorkBuddy 密钥`, "user_key_missing", {
      status: 403,
      type: "invalid_request_error",
    });
  }

  const shared = config.keys?.default;
  if (shared && typeof shared.apiKey === "string" && shared.apiKey.trim() !== "") {
    return { mode: "api-key", apiKey: shared.apiKey.trim(), source: "default", userId: id };
  }
  return { ...config.auth, source: "legacy", userId: id };
}

/** /admin/keys 的响应：只回指纹，不回明文。 */
export function describeKeys(config, fingerprintOf) {
  const entry = (record, source) => ({
    label: record?.label ?? "",
    source,
    fingerprint: record?.apiKey ? fingerprintOf(record.apiKey) : "",
  });
  return {
    ok: true,
    fallback: config.keys?.fallback ?? "default",
    default: config.keys?.default ? entry(config.keys.default, "default") : null,
    users: Object.entries(config.keys?.byUser ?? {}).map(([userId, record]) => ({ userId, ...entry(record, "user") })),
  };
}

/**
 * 应用一次密钥补丁（纯函数，先校验后落盘）：
 *   { apiKey: null }                     → 删除该条目
 *   { userId: "u1", apiKey, label }      → 写入用户条目
 *   { userId: null|"", apiKey, label }   → 写入公共条目
 */
export function applyKeysPatch(keys, patch) {
  if (patch === null || typeof patch !== "object" || Array.isArray(patch)) {
    throw new WorkBuddyError("请求体必须是一个对象", "invalid_request_error", { status: 400 });
  }
  const next = {
    fallback: keys?.fallback ?? "default",
    default: keys?.default ?? null,
    byUser: { ...(keys?.byUser ?? {}) },
  };

  if (patch.fallback !== undefined) {
    if (patch.fallback !== "default" && patch.fallback !== "reject") {
      throw new WorkBuddyError('fallback 只能是 "default" 或 "reject"', "invalid_request_error", { status: 400 });
    }
    next.fallback = patch.fallback;
  }

  if (!("userId" in patch) && !("apiKey" in patch)) return next;

  const userId = typeof patch.userId === "string" ? patch.userId.trim() : "";
  const label = typeof patch.label === "string" ? patch.label.trim() : undefined;

  if (patch.apiKey === null) {
    if (userId) delete next.byUser[userId];
    else next.default = null;
    return next;
  }
  if (typeof patch.apiKey !== "string" || patch.apiKey.trim() === "") {
    throw new WorkBuddyError("apiKey 必须是非空字符串，或传 null 删除", "invalid_request_error", { status: 400 });
  }
  const record = { apiKey: patch.apiKey.trim(), ...(label ? { label } : {}) };
  if (userId) next.byUser[userId] = record;
  else next.default = record;
  return next;
}
