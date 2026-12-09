"use client";

import { useQuery } from "@tanstack/react-query";
import { DatabaseIcon, Loader2Icon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";
import { useI18n } from "@/core/i18n/hooks";
import {
  ALL_SAG_SCOPE,
  buildSagScopeSnapshot,
  cloneSagScopeSelection,
  isSagLibrarySelected,
  sagScopeToSelection,
  toggleSagLibrary,
  type SagScopeSelection,
} from "@/core/knowledge/sag-scope";
import { listSag2Libraries } from "@/core/knowledge/sag2-api";
import { cn } from "@/lib/utils";

import { Tooltip } from "./tooltip";

const COPY = {
  zh: {
    trigger: "SAG 库",
    title: "SAG 本地语料库",
    description:
      "只对本次对话生效：选中的库会作为每轮 sag2_search 的检索范围，模型自己指定的库会被覆盖。",
    all: "全部库",
    selected: "指定库",
    disabled: "关闭 SAG",
    apply: "应用",
    cancel: "取消",
    empty: "语料库暂无内容，先上传文档并存进知识库。",
    loadFailed: "读取 SAG 语料库失败。",
    unavailable: "sag2 语料库未就绪",
    keepOne: "至少保留一个库；要全部关掉请选「关闭 SAG」。",
    files: (count: number) => `${count} 个文件`,
  },
  en: {
    trigger: "SAG",
    title: "SAG local corpus",
    description:
      "Applies to this conversation only: the selected libraries become the retrieval scope of every sag2_search call, overriding what the model asks for.",
    all: "All libraries",
    selected: "Specific libraries",
    disabled: "Turn SAG off",
    apply: "Apply",
    cancel: "Cancel",
    empty: "The corpus is empty. Upload documents and save them to a library first.",
    loadFailed: "Could not load the SAG corpus.",
    unavailable: "sag2 corpus is not ready",
    keepOne: "Keep at least one library, or choose “Turn SAG off”.",
    files: (count: number) => `${count} file${count === 1 ? "" : "s"}`,
  },
} as const;

export function SagLibrarySelector({
  selection,
  onChange,
  disabled = false,
}: {
  selection: SagScopeSelection;
  onChange: (next: SagScopeSelection) => void;
  disabled?: boolean;
}) {
  const { locale } = useI18n();
  const copy = locale.startsWith("zh") ? COPY.zh : COPY.en;
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<SagScopeSelection>(selection);

  const librariesQuery = useQuery({
    queryKey: ["sag2", "libraries"],
    queryFn: listSag2Libraries,
    enabled: open,
    staleTime: 30_000,
  });

  const libraries = librariesQuery.data?.libraries ?? [];
  const catalogue = useMemo(
    () => libraries.map((library) => library.name),
    [libraries],
  );
  const unavailableReason = librariesQuery.data?.error;

  useEffect(() => {
    if (open) setDraft(cloneSagScopeSelection(selection));
  }, [open, selection]);

  const summary =
    selection.mode === "disabled"
      ? copy.disabled
      : selection.mode === "all" ||
          (catalogue.length > 0 && selection.libraries.length >= catalogue.length)
        ? copy.all
        : `${selection.libraries.length}`;

  const trigger = (
    <Button
      aria-label={`${copy.trigger}: ${summary}`}
      aria-pressed={selection.mode !== "disabled"}
      className={cn(
        "text-muted-foreground",
        selection.mode !== "disabled" &&
          "text-foreground hover:text-foreground hover:bg-transparent",
      )}
      data-testid="sag-library-trigger"
      disabled={disabled || Boolean(unavailableReason)}
      size="sm"
      type="button"
      variant="ghost"
      onClick={() => setOpen(true)}
    >
      <DatabaseIcon className="size-4" />
      {copy.trigger}
    </Button>
  );

  const draftNeedsLibrary =
    draft.mode === "selected" && draft.libraries.length === 0;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <Tooltip content={unavailableReason ?? `${copy.trigger}: ${summary}`}>
        {trigger}
      </Tooltip>
      <DialogContent className="flex max-h-[85vh] flex-col sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{copy.title}</DialogTitle>
          <DialogDescription>{copy.description}</DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap gap-4 text-sm">
          {(["all", "selected", "disabled"] as const).map((mode) => (
            <label className="flex items-center gap-2" key={mode}>
              <input
                checked={draft.mode === mode}
                name="sag-scope-mode"
                type="radio"
                onChange={() =>
                  setDraft((current) =>
                    mode === "selected"
                      ? current.mode === "selected"
                        ? current
                        : { mode, libraries: [] }
                      : { mode },
                  )
                }
              />
              {mode === "all"
                ? copy.all
                : mode === "selected"
                  ? copy.selected
                  : copy.disabled}
            </label>
          ))}
        </div>

        {draft.mode === "selected" && (
          <ScrollArea className="min-h-40 flex-1 pr-3">
            {librariesQuery.isPending ? (
              <Loader2Icon className="text-muted-foreground mx-auto mt-8 size-5 animate-spin" />
            ) : librariesQuery.isError || unavailableReason ? (
              <p className="text-destructive p-3 text-sm">{copy.loadFailed}</p>
            ) : libraries.length === 0 ? (
              <p className="text-muted-foreground p-3 text-sm">{copy.empty}</p>
            ) : (
              <div className="space-y-1">
                {libraries.map((library) => (
                  <label
                    className="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-muted/50"
                    key={library.name}
                  >
                    <input
                      aria-label={library.name}
                      checked={isSagLibrarySelected(draft, library.name)}
                      type="checkbox"
                      onChange={() =>
                        setDraft((current) =>
                          toggleSagLibrary(current, library.name, catalogue),
                        )
                      }
                    />
                    <span className="min-w-0 flex-1 truncate font-mono">
                      {library.name}
                    </span>
                    <span className="text-muted-foreground text-xs">
                      {copy.files(library.files)}
                    </span>
                  </label>
                ))}
              </div>
            )}
          </ScrollArea>
        )}

        {draftNeedsLibrary && (
          <p className="text-destructive text-xs">{copy.keepOne}</p>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => setOpen(false)}>
            {copy.cancel}
          </Button>
          <Button
            disabled={draftNeedsLibrary}
            type="button"
            onClick={() => {
              // Build the snapshot here so the parent can never store an
              // out-of-shape selection that the server would reject.
              onChange(sagScopeToSelection(buildSagScopeSnapshot(draft)));
              setOpen(false);
            }}
          >
            {copy.apply}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export const DEFAULT_SAG_SCOPE_SELECTION = ALL_SAG_SCOPE;
