import { readFile, writeFile, mkdir } from "node:fs/promises";
import { dirname } from "node:path";
import {
  activeWorkBuddySession,
  loginWorkBuddy,
  parseWorkBuddySessions,
  refreshWorkBuddySession,
  serializeWorkBuddySessions,
  sessionNeedsRefresh,
  upsertWorkBuddySession,
} from "./auth.js";
import { API_KEY_ENV, LEGACY_API_KEY_ENV, DISPLAY_NAME } from "./constants.js";
import { WorkBuddyError } from "./errors.js";

function missingCredential(reason) {
  return new WorkBuddyError(`${DISPLAY_NAME} 凭据不可用：${reason}`, "missing_credential", {
    status: 503,
    type: "upstream_unavailable",
  });
}

/** API-key mode: config value first, then WORKBUDDY_API_KEY / CODEBUDDY_API_KEY. */
export function loadApiKeyCredential({ apiKey, env = process.env } = {}) {
  const value = apiKey ?? env[API_KEY_ENV] ?? env[LEGACY_API_KEY_ENV];
  if (typeof value !== "string" || value.trim() === "") {
    throw missingCredential(`请设置 ${API_KEY_ENV} 环境变量或在 config.json 里填写 apiKey`);
  }
  const source = apiKey ? "config" : env[API_KEY_ENV] ? `env:${API_KEY_ENV}` : `env:${LEGACY_API_KEY_ENV}`;
  return { kind: "api-key", value: value.trim(), source };
}

export async function readSessionStore(file) {
  let raw;
  try {
    raw = await readFile(file, "utf8");
  } catch (error) {
    throw missingCredential(`登录会话文件不存在（${file}），请先运行 workbuddy-proxy login`);
  }
  try {
    return parseWorkBuddySessions(raw);
  } catch (error) {
    throw missingCredential(error.message);
  }
}

export async function writeSessionStore(file, store) {
  await mkdir(dirname(file), { recursive: true });
  await writeFile(file, serializeWorkBuddySessions(store), "utf8");
}

/** Session mode: refresh once when the access token is (almost) expired. */
export async function resolveSessionCredential(file, { signal } = {}) {
  let store = await readSessionStore(file);
  let session = activeWorkBuddySession(store);
  if (!session) throw missingCredential("登录会话列表为空");

  if (sessionNeedsRefresh(session)) {
    let refreshed;
    try {
      refreshed = await refreshWorkBuddySession(session, signal);
    } catch (error) {
      throw new WorkBuddyError(`刷新 ${DISPLAY_NAME} 登录令牌失败：${error.message}`, "invalid_api_key", {
        status: 401,
        type: "invalid_request_error",
        cause: error,
      });
    }
    store = upsertWorkBuddySession(store, {
      id: session.id,
      label: session.label,
      createdAt: session.createdAt,
      auth: refreshed.auth,
      account: refreshed.account,
    });
    await writeSessionStore(file, store);
    session = store.sessions.find((entry) => entry.id === session.id) ?? session;
  }

  return {
    kind: "bearer",
    value: session.auth.accessToken,
    source: `session:${session.label}`,
    sessionId: session.id,
  };
}

/** Interactive device-code login appended to the store file. */
export async function loginToStore(file, { onAuthUrl, signal } = {}) {
  const result = await loginWorkBuddy(onAuthUrl, signal);
  const existing = await readSessionStore(file).catch(() => undefined);
  const store = upsertWorkBuddySession(existing ?? { sessions: [], activeId: undefined }, result);
  await writeSessionStore(file, store);
  const session = activeWorkBuddySession(store);
  return { id: session.id, label: session.label, account: session.account };
}

/** Credential description safe to log: never the secret. */
export function describeCredential(credential) {
  return {
    kind: credential.kind,
    source: credential.source,
    ...(credential.sessionId ? { sessionId: credential.sessionId } : {}),
  };
}

export async function resolveCredential(spec = {}, { signal } = {}) {
  const mode = spec.mode ?? (spec.sessionFile ? "session" : "api-key");
  if (mode === "session") return resolveSessionCredential(spec.sessionFile, { signal });
  return loadApiKeyCredential({ apiKey: spec.apiKey });
}
