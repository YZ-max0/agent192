import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect } from "react";
import { toast } from "sonner";

import { useI18n } from "@/core/i18n/hooks";

import {
  dropQueuedMessage,
  editQueuedMessage,
  fetchThreadMessageQueue,
} from "./api";

export const messageQueueQueryKey = (threadId: string) =>
  ["message-queue", threadId] as const;

/**
 * Fired when a send lands in the queue, so the strip appears immediately instead
 * of waiting for its next poll.
 *
 * A window event rather than shared React state: the 409 is raised inside
 * ``useThreadStream``'s ``onError`` (deep in the SDK plumbing) and consumed by a
 * component mounted next to the composer, and both already share one document.
 * It also lets other surfaces (a future sidebar badge) join without threading
 * props through the chat page.
 */
const MESSAGE_QUEUE_CHANGED_EVENT = "deerflow:message-queue-changed";

export function notifyMessageQueueChanged(threadId: string): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent<{ threadId: string }>(MESSAGE_QUEUE_CHANGED_EVENT, {
      detail: { threadId },
    }),
  );
}

function useMessageQueueChangedSubscription(
  threadId: string,
  onChange: () => void,
): void {
  const handler = useCallback(
    (event: Event) => {
      const detail = (event as CustomEvent<{ threadId?: string }>).detail;
      if (detail?.threadId && detail.threadId !== threadId) return;
      onChange();
    },
    [onChange, threadId],
  );

  useEffect(() => {
    if (typeof window === "undefined") return;
    window.addEventListener(MESSAGE_QUEUE_CHANGED_EVENT, handler);
    return () =>
      window.removeEventListener(MESSAGE_QUEUE_CHANGED_EVENT, handler);
  }, [handler]);
}

/**
 * The thread's pending messages.
 *
 * Polls only while something is waiting: an empty queue can only become non-empty
 * through a send, and that send fires :func:`notifyMessageQueueChanged`. Polling
 * an idle thread forever would be pure noise.
 */
export function useThreadMessageQueue(
  threadId: string,
  options: { enabled?: boolean } = {},
) {
  const queryClient = useQueryClient();
  const enabled = options.enabled !== false && Boolean(threadId);

  const refresh = useCallback(() => {
    void queryClient.invalidateQueries({
      queryKey: messageQueueQueryKey(threadId),
    });
  }, [queryClient, threadId]);

  useMessageQueueChangedSubscription(threadId, refresh);

  return useQuery({
    queryKey: messageQueueQueryKey(threadId),
    queryFn: () => fetchThreadMessageQueue(threadId),
    enabled,
    // Keep the strip in step with the dispatcher: a row disappears the moment its
    // run starts, and the sender should see that without a manual refresh.
    refetchInterval: (query) => {
      const data = query.state.data;
      return data && data.count > 0 ? 2000 : false;
    },
    refetchIntervalInBackground: false,
  });
}

export function useEditQueuedMessage(threadId: string) {
  const queryClient = useQueryClient();
  const { t } = useI18n();
  return useMutation({
    mutationFn: ({ queueId, text }: { queueId: string; text: string }) =>
      editQueuedMessage(threadId, queueId, text),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: messageQueueQueryKey(threadId),
      });
    },
    onError: (error: Error) => {
      toast.error(`${t.messageQueue.editFailed}: ${error.message}`);
      // A 409 here means the dispatcher claimed the row while the user was
      // typing; refresh so the strip shows "sending now" instead of a stale edit.
      void queryClient.invalidateQueries({
        queryKey: messageQueueQueryKey(threadId),
      });
    },
  });
}

export function useDropQueuedMessage(threadId: string) {
  const queryClient = useQueryClient();
  const { t } = useI18n();
  return useMutation({
    mutationFn: (queueId: string) => dropQueuedMessage(threadId, queueId),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: messageQueueQueryKey(threadId),
      });
    },
    onError: (error: Error) => {
      toast.error(`${t.messageQueue.dropFailed}: ${error.message}`);
      void queryClient.invalidateQueries({
        queryKey: messageQueueQueryKey(threadId),
      });
    },
  });
}
