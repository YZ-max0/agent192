import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";

import {
  dropQueuedMessage,
  editQueuedMessage,
  fetchThreadMessageQueue,
  isQueuedOnBusyThreadError,
} from "@/core/message-queue/api";

const realFetch = globalThis.fetch;
const calls: { url: string; method: string; body?: unknown }[] = [];

function stubFetch(response: { ok?: boolean; body?: unknown; status?: number }) {
  calls.length = 0;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    // Narrow the union explicitly: String() on a Request/URL would stringify
    // to "[object Object]" (and eslint rightly flags it).
    const url = input instanceof Request ? input.url : input instanceof URL ? input.toString() : input;
    // Only JSON string bodies are parsed here; Blob/FormData bodies are not used by these tests.
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ url, method: init?.method ?? "GET", body });
    return {
      ok: response.ok ?? true,
      status: response.status ?? 200,
      statusText: "",
      json: async () => response.body ?? {},
    } as unknown as Response;
  }) as typeof globalThis.fetch;
}

function lastCall() {
  const call = calls[calls.length - 1];
  if (!call) throw new Error("no request was made");
  return call;
}

beforeEach(() => {
  rs.resetModules();
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

test("lists the thread queue from the gateway endpoint", async () => {
  stubFetch({ body: { thread_id: "t 1", busy: true, count: 0, items: [] } });
  const state = await fetchThreadMessageQueue("t 1");
  expect(state.count).toBe(0);
  expect(lastCall().method).toBe("GET");
  expect(lastCall().url).toContain("/api/threads/t%201/queue");
});

test("edits a queued message with a PATCH carrying only the new text", async () => {
  stubFetch({ body: { id: "mq_1", text: "fixed" } });
  await editQueuedMessage("t1", "mq_1", "fixed");
  expect(lastCall().method).toBe("PATCH");
  expect(lastCall().url).toContain("/api/threads/t1/queue/mq_1");
  expect(lastCall().body).toEqual({ text: "fixed" });
});

test("drops a queued message with a DELETE", async () => {
  stubFetch({ ok: true, status: 204 });
  await dropQueuedMessage("t1", "mq_1");
  expect(lastCall().method).toBe("DELETE");
  expect(lastCall().url).toContain("/api/threads/t1/queue/mq_1");
});

// ── the 409 that means "saved", not "rejected" ────────────────────────────────

const QUEUED_DETAIL =
  "Thread is already running a task; your message was queued at position 1 (queue id mq_abc) and will be sent automatically.";

test("recognises the gateway's queued 409 by status and message", () => {
  const sdkError = Object.assign(
    new Error(`HTTP 409: {"detail":"${QUEUED_DETAIL}"}`),
    { status: 409 },
  );
  expect(isQueuedOnBusyThreadError(sdkError)).toBe(true);
});

test("recognises the queued 409 when only the message is available", () => {
  // Some SDK paths surface the raw text without a numeric status.
  expect(
    isQueuedOnBusyThreadError(
      'HTTP 409: {"detail":"Thread is already running a task; your message was queued at position 2 (queue id mq_x)"}',
    ),
  ).toBe(true);
});

test("does NOT swallow a plain busy-thread conflict (nothing was stored)", () => {
  // No durable queue behind the gateway: the message really was refused, so the
  // user must still see an error.
  const plain = Object.assign(
    new Error('HTTP 409: {"detail":"Thread is already running a task"}'),
    { status: 409 },
  );
  expect(isQueuedOnBusyThreadError(plain)).toBe(false);
});

test("does NOT swallow unrelated conflicts or server errors", () => {
  expect(
    isQueuedOnBusyThreadError(
      Object.assign(
        new Error('HTTP 409: {"detail":"Idempotency-Key already used"}'),
        { status: 409 },
      ),
    ),
  ).toBe(false);
  expect(
    isQueuedOnBusyThreadError(
      Object.assign(new Error(`HTTP 500: {"detail":"${QUEUED_DETAIL}"}`), {
        status: 500,
      }),
    ),
  ).toBe(false);
  expect(isQueuedOnBusyThreadError(null)).toBe(false);
  expect(isQueuedOnBusyThreadError(undefined)).toBe(false);
});
