import { DISPLAY_NAME } from "./constants.js";

/** OpenAI error `type` that matches an HTTP status when the caller does not name one. */
export function typeForStatus(status) {
  if (status === 429) return "rate_limit_exceeded";
  if (status >= 500) return "upstream_error";
  return "invalid_request_error";
}

/** Upstream failure carrying the OpenAI-facing shape every host needs. */
export class WorkBuddyError extends Error {
  constructor(message, code, { status = 502, type = typeForStatus(status), retryAfterMs, upstreamCode, cause } = {}) {
    super(message, cause === undefined ? undefined : { cause });
    this.name = "WorkBuddyError";
    this.code = code;
    this.status = status;
    this.type = type;
    this.retryAfterMs = retryAfterMs;
    this.upstreamCode = upstreamCode;
  }

  toOpenAI() {
    const headers = { "content-type": "application/json" };
    if (Number.isFinite(this.retryAfterMs)) {
      headers["retry-after"] = String(Math.max(1, Math.ceil(this.retryAfterMs / 1000)));
    }
    return {
      status: this.status,
      headers,
      body: { error: { message: this.message, type: this.type, code: this.code, ...(this.upstreamCode ? { upstream_code: this.upstreamCode } : {}) } },
    };
  }
}

/** `Retry-After` is either delta-seconds or an HTTP date. */
export function parseRetryAfter(value) {
  if (typeof value !== "string" || value.trim() === "") return undefined;
  const seconds = Number(value.trim());
  if (Number.isFinite(seconds) && seconds >= 0) return seconds * 1000;
  const at = Date.parse(value);
  return Number.isFinite(at) ? Math.max(0, at - Date.now()) : undefined;
}

/** WorkBuddy embeds the reset instant in the message instead of a header. */
export function rateLimitResetAt(message) {
  if (typeof message !== "string") return undefined;
  const match = message.match(/\b(20\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01]) (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d) UTC\+8\b/);
  if (!match) return undefined;
  const utc = Date.parse(match[1].replace(" ", "T") + "+08:00");
  if (!Number.isFinite(utc)) return undefined;
  const roundTrip = new Date(utc + 8 * 60 * 60 * 1000).toISOString().slice(0, 19).replace("T", " ");
  return roundTrip === match[1] ? `${match[1]} UTC+8` : undefined;
}

/** Business code carried in a 200 body, or null when the body is not a WorkBuddy envelope. */
export function businessError(data) {
  const code = String(data?.code ?? data?.error?.code ?? "");
  if (!/^\d{1,9}(?:-\d{1,9})?$/.test(code) || code === "0") return null;
  return { code, message: String(data?.msg ?? data?.message ?? data?.error?.message ?? "") };
}

/** Map one upstream failure onto the OpenAI error surface. */
export function upstreamFailure({ status, headers, payload, fallbackMessage }) {
  const retryAfterMs = parseRetryAfter(headers?.get?.("retry-after"));
  const failure = businessError(payload);
  const upstreamCode = failure?.code;
  const message = failure?.message || fallbackMessage || `${DISPLAY_NAME} 请求失败（HTTP ${status}）`;

  if (status === 401 || status === 403) {
    return new WorkBuddyError(`${DISPLAY_NAME} 凭据无效或无权限（HTTP ${status}）：${message}`, "invalid_api_key", {
      status: 401,
      type: "invalid_request_error",
      upstreamCode,
    });
  }
  if (failure?.code === "6004" || failure?.code === "11-128" && status === 429) {
    const resetAt = rateLimitResetAt(message);
    return new WorkBuddyError(
      `${DISPLAY_NAME} 当前模型触发频率限制${resetAt ? `，上游预计于 ${resetAt} 重置` : ""}：${message}`,
      "rate_limit_exceeded",
      { status: 429, type: "rate_limit_exceeded", retryAfterMs, upstreamCode },
    );
  }
  if (status === 429) {
    return new WorkBuddyError(`${DISPLAY_NAME} 频率或额度受限：${message}`, "rate_limit_exceeded", {
      status: 429,
      type: "rate_limit_exceeded",
      retryAfterMs,
      upstreamCode,
    });
  }
  if (status >= 500) {
    return new WorkBuddyError(`${DISPLAY_NAME} 上游错误（HTTP ${status}）：${message}`, "upstream_error", {
      status: 502,
      type: "upstream_error",
      retryAfterMs,
      upstreamCode,
    });
  }
  if (failure) {
    return new WorkBuddyError(`${DISPLAY_NAME} 请求失败（HTTP ${status}，业务码 ${failure.code}）：${message}`, "invalid_request_error", {
      status: status === 200 ? 400 : status,
      type: "invalid_request_error",
      upstreamCode,
    });
  }
  return new WorkBuddyError(`WorkBuddy 请求失败（HTTP ${status}）：${message}`, "invalid_request_error", {
    status,
    type: "invalid_request_error",
  });
}
