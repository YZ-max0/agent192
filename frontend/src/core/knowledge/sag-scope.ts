/**
 * SAG（本地语料库）的按对话范围契约。
 *
 * 与 RAG 的 `knowledge_scope` 平行：三态 `all / selected / disabled`，挂在
 * 当前 HumanMessage 的 `additional_kwargs.sag_scope` 上随请求发出，服务端由
 * SagScopeMiddleware 投影进 run context，并在每次 `sag2_search` 调用时覆盖
 * 模型自选的库。所以这里只是"意图"，真正的强制点在服务端。
 *
 * 为什么不写进 agent 配置：agent 配置只有开/关（mcp_plugins），没有"哪些库"，
 * 而用户要的是按对话挑库。开/关的默认值来自设置页（agent 级），库的选择留在这里。
 */
export const SAG_SCOPE_KEY = "sag_scope";

const MAX_LIBRARIES = 20;
const MAX_LIBRARY_LENGTH = 128;

export type SagScopeSnapshot = {
  version: 1;
  mode: "all" | "selected" | "disabled";
  libraries?: string[];
};

export type SagScopeSelection =
  | { mode: "all" }
  | { mode: "disabled" }
  | { mode: "selected"; libraries: string[] };

export const ALL_SAG_SCOPE: SagScopeSelection = { mode: "all" };

function normalizeLibrary(name: string): string {
  const cleaned = name.trim();
  if (!cleaned) throw new Error("SAG library name must not be blank.");
  if ([...cleaned].length > MAX_LIBRARY_LENGTH) {
    throw new Error("SAG library name is too long.");
  }
  return cleaned;
}

function stableUniqueLibraries(names: readonly string[]): string[] {
  const result: string[] = [];
  const seen = new Set<string>();
  for (const name of names) {
    const cleaned = normalizeLibrary(name);
    if (!seen.has(cleaned)) {
      result.push(cleaned);
      seen.add(cleaned);
    }
  }
  if (result.length > MAX_LIBRARIES) {
    throw new Error("Too many SAG libraries selected.");
  }
  return result;
}

export function cloneSagScopeSelection(
  selection: SagScopeSelection,
): SagScopeSelection {
  if (selection.mode !== "selected") return { mode: selection.mode };
  return { mode: "selected", libraries: [...selection.libraries] };
}

/** Canonical wire form. `all`/`disabled` never carry a library list. */
export function buildSagScopeSnapshot(
  selection: SagScopeSelection,
): SagScopeSnapshot {
  if (selection.mode !== "selected") {
    return { version: 1, mode: selection.mode };
  }
  return {
    version: 1,
    mode: "selected",
    libraries: stableUniqueLibraries(selection.libraries),
  };
}

export function sagScopeToSelection(
  snapshot: SagScopeSnapshot | null | undefined,
): SagScopeSelection {
  if (snapshot?.mode !== "selected") {
    return { mode: snapshot?.mode ?? "all" };
  }
  try {
    return {
      mode: "selected",
      libraries: stableUniqueLibraries(snapshot.libraries ?? []),
    };
  } catch {
    // A malformed snapshot must not break the composer; fall back to "no
    // restriction" rather than silently narrowing retrieval.
    return { mode: "all" };
  }
}

/**
 * Toggle one library against the full catalogue.
 *
 * Checking the last remaining unchecked library collapses back to `all` so the
 * snapshot stays small and "everything" reads the same however you got there.
 * Unchecking the final library is refused: `selected` with zero libraries is
 * invalid, and silently turning SAG off would be a surprising side effect.
 */
export function toggleSagLibrary(
  selection: SagScopeSelection,
  name: string,
  catalogue: readonly string[],
): SagScopeSelection {
  if (selection.mode === "disabled") return selection;
  const all = stableUniqueLibraries(catalogue);
  const current =
    selection.mode === "selected" ? [...selection.libraries] : [...all];
  const target = normalizeLibrary(name);
  const next = current.includes(target)
    ? current.filter((item) => item !== target)
    : [...current, target];
  if (next.length === 0) return selection;
  if (all.length > 0 && next.length >= all.length) return { mode: "all" };
  return { mode: "selected", libraries: next };
}

export function isSagLibrarySelected(
  selection: SagScopeSelection,
  name: string,
): boolean {
  if (selection.mode === "all") return true;
  if (selection.mode === "disabled") return false;
  return selection.libraries.includes(name);
}

/** Badge text: `null` means "no label worth showing". */
export function describeSagScope(
  selection: SagScopeSelection,
  total: number,
): string | null {
  if (selection.mode === "disabled") return "closed";
  if (selection.mode === "all") return "all";
  if (total > 0 && selection.libraries.length >= total) return "all";
  return String(selection.libraries.length);
}
