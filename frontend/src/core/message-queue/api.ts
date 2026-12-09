import { throwGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

import type { QueuedMessage, ThreadMessageQueue } from "./types";

function queueUrl(threadId: string, path = ""): string {
  return `${getBackendBaseURL()}/api/threads/${encodeURIComponent(threadId)}/queue${path}`;
}

export async function fetchThreadMessageQueue(
  threadId: string,
): Promise<ThreadMessageQueue> {
  const response = await fetch(queueUrl(threadId));
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to load the queued messages: ${response.statusText}`,
    );
  }
  return response.json();
}

/** Rewrite a still-waiting message; the run that eventually starts sees the new text. */
export async function editQueuedMessage(
  threadId: string,
  queueId: string,
  text: string,
): Promise<QueuedMessage> {
  const response = await fetch(
    queueUrl(threadId, `/${encodeURIComponent(queueId)}`),
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    },
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to save the queued message: ${response.statusText}`,
    );
  }
  return response.json();
}

/** Give up on a waiting message. Rejects once its run is already being created. */
export async function dropQueuedMessage(
  threadId: string,
  queueId: string,
): Promise<void> {
  const response = await fetch(
    queueUrl(threadId, `/${encodeURIComponent(queueId)}`),
    {
      method: "DELETE",
    },
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to drop the queued message: ${response.statusText}`,
    );
  }
}

const BUSY_THREAD_CONFLICT = "already running a task";
const QUEUED_CONFLICT = "queued at position";

function errorStatus(error: unknown): number | undefined {
  if (typeof error !== "object" || error === null) return undefined;
  const status = Reflect.get(error, "status");
  return typeof status === "number" ? status : undefined;
}

function errorMessage(error: unknown): string {
  if (typeof error === "string") return error;
  if (error instanceof Error) return error.message;
  if (typeof error === "object" && error !== null) {
    return String(Reflect.get(error, "message") ?? "");
  }
  return "";
}

/**
 * True for the gateway's "your message was queued" 409.
 *
 * A thread runs one agent turn at a time. Instead of dropping a message that
 * arrives while it is busy, ``POST /runs`` stores it and answers 409 with
 * ``Thread is already running a task; your message was queued at position N``.
 * That is a success for the sender: the turn is safe, it will be sent
 * automatically, and the queue strip is the place to edit or drop it — not an
 * error toast.
 *
 * The match is on phrases because the gateway has no structured error code yet;
 * both phrases are required so a plain busy-thread conflict (no durable queue
 * available, nothing stored) still surfaces as an error.
 */
export function isQueuedOnBusyThreadError(error: unknown): boolean {
  const status = errorStatus(error);
  const message = errorMessage(error);
  return (
    (status === 409 || message.includes("HTTP 409")) &&
    message.includes(BUSY_THREAD_CONFLICT) &&
    message.includes(QUEUED_CONFLICT)
  );
}
