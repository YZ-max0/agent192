import { basename, join } from "node:path";

import { WorkBuddyError } from "../core/errors.js";

/** 把用户 id 变成安全的文件名片段（防止路径穿越与非法字符）。 */
export function sessionFileForUser(directory, userId) {
  const safe = String(userId)
    .replace(/[^A-Za-z0-9._-]/g, "_")
    .replace(/\.{2,}/g, "_")
    .replace(/^[._]+/, "_")
    .slice(0, 64) || "user";
  return join(directory, "sessions", `user-${safe}.json`);
}

/** 请求头名：DeerFlow 侧注入当前登录用户（由网关 contextvar 解析，客户端无法伪造）。 */
export const USER_HEADER = "x-workbuddy-user";

export function requestUserId(headers) {
  const raw = headers?.[USER_HEADER];
  const value = Array.isArray(raw) ? raw[0] : raw;
  return typeof value === "string" ? value.trim() : "";
}

/**
 * 决定这次请求用哪把上游密钥：只认 keys.byUser[userId]。
 *   1. keys.byUser[userId].apiKey —— 该用户自己的 Key
 *   2. keys.byUser[userId].sessionFile —— 该用户自己的登录会话
 * 没有 userId，或该用户没有任何凭据 → 403 user_key_missing。
 * 没有公共密钥：未绑定用户不得借用别人的凭据。
 */
export function credentialAuthFor(config, userId) {
  const id = typeof userId === "string" ? userId.trim() : "";
  const owned = id ? config.keys?.byUser?.[id] : undefined;
  if (owned && typeof owned.apiKey === "string" && owned.apiKey.trim() !== "") {
    return { mode: "api-key", apiKey: owned.apiKey.trim(), source: "user", userId: id };
  }
  if (owned && typeof owned.sessionFile === "string" && owned.sessionFile.trim() !== "") {
    return { mode: "session", sessionFile: owned.sessionFile.trim(), source: "user-session", userId: id };
  }
  throw new WorkBuddyError(id ? `用户 ${id} 尚未绑定密钥` : "请求缺少用户身份（x-workbuddy-user），无法选择密钥", "user_key_missing", {
    status: 403,
    type: "invalid_request_error",
  });
}
/** /admin/keys 的响应：只回指纹，不回明文。 */
export function describeKeys(config, fingerprintOf) {
  const entry = (record, source) => ({
    label: record?.label ?? "",
    source,
    kind: record?.apiKey ? "api-key" : record?.sessionFile ? "session" : "unknown",
    fingerprint: record?.apiKey ? fingerprintOf(record.apiKey) : record?.sessionFile ? `session:${basename(record.sessionFile)}` : "",
  });
  // 没有公共密钥：只列每用户条目。
  return {
    ok: true,
    users: Object.entries(config.keys?.byUser ?? {}).map(([userId, record]) => ({
      userId,
      ...(record?.apiKey || record?.sessionFile ? entry(record, "user") : { label: record?.label ?? "", source: "user", kind: "unknown", fingerprint: "" }),
    })),
  };
}

/**
 * 应用一次密钥补丁（纯函数，先校验后落盘）：
 *   { userId, apiKey: null }                → 删除该用户的条目
 *   { userId, apiKey, label }              → 写入该用户的条目
 * 没有公共密钥：userId 必填，缺省或空白一律 400。
 */
export function applyKeysPatch(keys, patch) {
  if (patch === null || typeof patch !== "object" || Array.isArray(patch)) {
    throw new WorkBuddyError("请求体必须是一个对象", "invalid_request_error", { status: 400 });
  }
  const next = { byUser: { ...(keys?.byUser ?? {}) } };

  if (!("userId" in patch) && !("apiKey" in patch)) return next;

  const userId = typeof patch.userId === "string" ? patch.userId.trim() : "";
  if (!userId) {
    throw new WorkBuddyError("必须指定 userId：密钥只属于个人，没有公共密钥", "invalid_request_error", { status: 400 });
  }
  const label = typeof patch.label === "string" ? patch.label.trim() : undefined;

  if (patch.apiKey === null) {
    delete next.byUser[userId];
    return next;
  }
  if (typeof patch.apiKey !== "string" || patch.apiKey.trim() === "") {
    throw new WorkBuddyError("apiKey 必须是非空字符串，或传 null 删除", "invalid_request_error", { status: 400 });
  }
  const record = { apiKey: patch.apiKey.trim(), ...(label ? { label } : {}) };
  next.byUser[userId] = record;
  return next;
}