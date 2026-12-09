"use client";

import {
  ChevronDownIcon,
  ChevronUpIcon,
  Clock3Icon,
  LoaderCircleIcon,
  PencilIcon,
  XIcon,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useI18n } from "@/core/i18n/hooks";
import {
  useDropQueuedMessage,
  useEditQueuedMessage,
  useThreadMessageQueue,
} from "@/core/message-queue";
import type { QueuedMessage } from "@/core/message-queue";
import { cn } from "@/lib/utils";

/**
 * The sender's side of the gateway's message queue.
 *
 * A thread answers one turn at a time. A message sent while it is busy is no
 * longer refused — the gateway stores it and sends it automatically, in order,
 * once the thread is free. This strip is where that promise becomes visible and
 * reversible: the position is shown exactly as the dispatcher will honour it, and
 * a message that has not started yet can be rewritten or dropped.
 *
 * Renders nothing when the queue is empty, so it costs an idle chat nothing but
 * one query that stops polling.
 */
export function ThreadMessageQueue({ threadId }: { threadId: string }) {
  const { t } = useI18n();
  const queue = useThreadMessageQueue(threadId);
  const editMessage = useEditQueuedMessage(threadId);
  const dropMessage = useDropQueuedMessage(threadId);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [collapsed, setCollapsed] = useState(false);

  const items = useMemo(() => queue.data?.items ?? [], [queue.data]);

  // A message that started (or was dropped elsewhere) must not leave a stale
  // editor open on a row that no longer exists.
  useEffect(() => {
    if (editingId && !items.some((item) => item.id === editingId)) {
      setEditingId(null);
    }
  }, [editingId, items]);

  if (items.length === 0) {
    return null;
  }

  const busySending = items.some((item) => !item.cancellable);

  return (
    <section
      aria-label={t.messageQueue.label}
      data-testid="thread-message-queue"
      className="bg-muted/40 mb-2 w-full rounded-2xl border px-3 py-2 text-sm"
    >
      <header className="flex items-center gap-2">
        {busySending ? (
          <LoaderCircleIcon className="text-muted-foreground size-4 shrink-0 animate-spin" />
        ) : (
          <Clock3Icon className="text-muted-foreground size-4 shrink-0" />
        )}
        <span className="font-medium">
          {t.messageQueue.heading(items.length)}
        </span>
        <span className="text-muted-foreground hidden truncate text-xs sm:inline">
          {t.messageQueue.hint}
        </span>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="ml-auto size-6 shrink-0"
          aria-label={
            collapsed ? t.messageQueue.expand : t.messageQueue.collapse
          }
          onClick={() => setCollapsed((value) => !value)}
        >
          {collapsed ? (
            <ChevronDownIcon className="size-4" />
          ) : (
            <ChevronUpIcon className="size-4" />
          )}
        </Button>
      </header>

      {!collapsed && (
        <ul className="mt-2 flex flex-col gap-1.5">
          {items.map((item) => (
            <QueueRow
              key={item.id}
              item={item}
              editing={editingId === item.id}
              draft={draft}
              saving={editMessage.isPending && editingId === item.id}
              dropping={dropMessage.isPending}
              onStartEdit={() => {
                setEditingId(item.id);
                setDraft(item.text);
              }}
              onCancelEdit={() => setEditingId(null)}
              onDraftChange={setDraft}
              onSaveEdit={() => {
                const text = draft.trim();
                if (!text || text === item.text) {
                  setEditingId(null);
                  return;
                }
                editMessage.mutate(
                  { queueId: item.id, text },
                  { onSuccess: () => setEditingId(null) },
                );
              }}
              onDrop={() => dropMessage.mutate(item.id)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function QueueRow({
  item,
  editing,
  draft,
  saving,
  dropping,
  onStartEdit,
  onCancelEdit,
  onDraftChange,
  onSaveEdit,
  onDrop,
}: {
  item: QueuedMessage;
  editing: boolean;
  draft: string;
  saving: boolean;
  dropping: boolean;
  onStartEdit: () => void;
  onCancelEdit: () => void;
  onDraftChange: (value: string) => void;
  onSaveEdit: () => void;
  onDrop: () => void;
}) {
  const { t } = useI18n();
  const sending = !item.cancellable;

  return (
    <li
      data-testid="thread-message-queue-item"
      className={cn(
        "rounded-xl border px-2.5 py-1.5",
        sending ? "bg-background/60 opacity-70" : "bg-background",
      )}
    >
      <div className="flex items-start gap-2">
        <Badge
          variant={sending ? "secondary" : "outline"}
          className="mt-0.5 shrink-0 tabular-nums"
        >
          {sending
            ? t.messageQueue.sending
            : t.messageQueue.position(item.position)}
        </Badge>

        {editing ? (
          <div className="flex min-w-0 flex-1 flex-col gap-1.5">
            <Textarea
              value={draft}
              autoFocus
              rows={2}
              maxLength={8000}
              aria-label={t.messageQueue.editLabel}
              onChange={(event) => onDraftChange(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                  event.preventDefault();
                  onSaveEdit();
                }
                if (event.key === "Escape") {
                  event.preventDefault();
                  onCancelEdit();
                }
              }}
              className="min-h-0 resize-none text-sm"
            />
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                disabled={saving || !draft.trim()}
                onClick={onSaveEdit}
              >
                {t.messageQueue.save}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={saving}
                onClick={onCancelEdit}
              >
                {t.messageQueue.cancelEdit}
              </Button>
            </div>
          </div>
        ) : (
          <p className="min-w-0 flex-1 break-words whitespace-pre-wrap">
            {item.text}
          </p>
        )}

        {!editing && !sending && (
          <div className="flex shrink-0 items-center gap-0.5">
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-6"
              aria-label={t.messageQueue.edit}
              title={t.messageQueue.edit}
              onClick={onStartEdit}
            >
              <PencilIcon className="size-3.5" />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-6"
              aria-label={t.messageQueue.drop}
              title={t.messageQueue.drop}
              disabled={dropping}
              onClick={onDrop}
            >
              <XIcon className="size-3.5" />
            </Button>
          </div>
        )}
      </div>

      {sending && (
        <p className="text-muted-foreground mt-1 text-xs">
          {t.messageQueue.sendingHint}
        </p>
      )}
    </li>
  );
}
