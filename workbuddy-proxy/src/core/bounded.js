import { WorkBuddyError } from "./errors.js";

export const MAX_CATALOG_BYTES = 4 * 1024 * 1024;
export const MAX_ERROR_BYTES = 16 * 1024;

/**
 * 读上游响应体，超过 maxBytes 立即中止并抛错。
 * 上游异常或恶意时，避免整段响应把进程内存吃满（对应参考插件的 readBounded）。
 */
export async function readBoundedText(response, maxBytes, action) {
  const declared = Number(response?.headers?.get?.("content-length"));
  if (Number.isFinite(declared) && declared > maxBytes) {
    await response.body?.cancel?.().catch?.(() => {});
    throw new WorkBuddyError(`${action}响应超过 ${Math.round(maxBytes / 1024)} KiB`, "response_too_large", {
      status: 502,
      type: "upstream_error",
    });
  }
  if (!response?.body) return "";

  const chunks = [];
  let size = 0;
  for await (const chunk of response.body) {
    size += chunk.byteLength;
    if (size > maxBytes) {
      throw new WorkBuddyError(`${action}响应超过 ${Math.round(maxBytes / 1024)} KiB`, "response_too_large", {
        status: 502,
        type: "upstream_error",
      });
    }
    chunks.push(chunk);
  }
  return Buffer.concat(chunks.map((chunk) => Buffer.from(chunk))).toString("utf8");
}

/** 有界读取 + JSON 解析；解析失败返回 null（与旧的 .catch(() => null) 行为一致）。 */
export async function readBoundedJson(response, maxBytes, action) {
  const text = await readBoundedText(response, maxBytes, action);
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}
