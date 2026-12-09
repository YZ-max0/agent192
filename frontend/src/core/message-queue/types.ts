/** Wire types for the gateway's per-thread inbound message queue. */

/**
 * Where a queued message is in its lifecycle.
 *
 * ``queued`` — waiting for the thread to go idle; the sender can still edit or
 * drop it. ``draining`` — the dispatcher has claimed it and is creating the run;
 * edits and drops now fail with 409. ``sent`` / ``cancelled`` / ``failed`` are
 * terminal and never appear in the queue list.
 */
export type QueuedMessageStatus =
  | "queued"
  | "draining"
  | "sent"
  | "cancelled"
  | "failed";

export interface QueuedMessage {
  id: string;
  thread_id: string;
  text: string;
  status: QueuedMessageStatus;
  /** 1-based place in this thread's queue — exactly the order it will be sent in. */
  position: number;
  sender_id: string;
  /** False once the run for this message is already being created. */
  cancellable: boolean;
  created_at: number;
  updated_at: number;
  error: string | null;
}

export interface ThreadMessageQueue {
  thread_id: string;
  /** A run is answering on this thread right now, or a claim is in flight. */
  busy: boolean;
  count: number;
  items: QueuedMessage[];
}
