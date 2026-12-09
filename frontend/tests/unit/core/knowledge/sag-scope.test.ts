import { describe, expect, test } from "@rstest/core";

import {
  ALL_SAG_SCOPE,
  buildSagScopeSnapshot,
  cloneSagScopeSelection,
  describeSagScope,
  isSagLibrarySelected,
  SAG_SCOPE_KEY,
  sagScopeToSelection,
  toggleSagLibrary,
  type SagScopeSelection,
} from "@/core/knowledge/sag-scope";

const CATALOGUE = ["alpha", "beta", "gamma"];

describe("SAG scope 线上契约", () => {
  test("键名与后端一致", () => {
    expect(SAG_SCOPE_KEY).toBe("sag_scope");
  });

  test("all / disabled 不携带库列表", () => {
    expect(buildSagScopeSnapshot({ mode: "all" })).toEqual({
      version: 1,
      mode: "all",
    });
    expect(buildSagScopeSnapshot({ mode: "disabled" })).toEqual({
      version: 1,
      mode: "disabled",
    });
  });

  test("selected 会去空白并按首次出现去重", () => {
    expect(
      buildSagScopeSnapshot({
        mode: "selected",
        libraries: [" beta", "alpha ", "beta"],
      }),
    ).toEqual({ version: 1, mode: "selected", libraries: ["beta", "alpha"] });
  });

  test("拒绝空库名，避免发出后端一定拒绝的快照", () => {
    expect(() =>
      buildSagScopeSnapshot({ mode: "selected", libraries: ["  "] }),
    ).toThrow();
  });

  test("拒绝超过 20 个库", () => {
    const libraries = Array.from({ length: 21 }, (_, index) => `lib-${index}`);
    expect(() =>
      buildSagScopeSnapshot({ mode: "selected", libraries }),
    ).toThrow();
  });

  test("解析快照时保持三态", () => {
    expect(sagScopeToSelection({ version: 1, mode: "all" })).toEqual({
      mode: "all",
    });
    expect(sagScopeToSelection({ version: 1, mode: "disabled" })).toEqual({
      mode: "disabled",
    });
    expect(
      sagScopeToSelection({
        version: 1,
        mode: "selected",
        libraries: ["alpha"],
      }),
    ).toEqual({ mode: "selected", libraries: ["alpha"] });
  });

  test("缺失或畸形快照回退到 all，而不是静默收窄", () => {
    expect(sagScopeToSelection(null)).toEqual({ mode: "all" });
    expect(sagScopeToSelection(undefined)).toEqual({ mode: "all" });
    expect(
      sagScopeToSelection({
        version: 1,
        mode: "selected",
        libraries: ["  "],
      }),
    ).toEqual({ mode: "all" });
  });

  test("快照往返保持等价", () => {
    const selection: SagScopeSelection = {
      mode: "selected",
      libraries: ["beta", "alpha"],
    };
    expect(sagScopeToSelection(buildSagScopeSnapshot(selection))).toEqual(
      selection,
    );
  });
});

describe("SAG 库勾选行为", () => {
  test("all 模式下取消一个库就变成 selected", () => {
    expect(toggleSagLibrary(ALL_SAG_SCOPE, "beta", CATALOGUE)).toEqual({
      mode: "selected",
      libraries: ["alpha", "gamma"],
    });
  });

  test("把最后一个未勾选的库勾上就收敛回 all", () => {
    const nearlyAll: SagScopeSelection = {
      mode: "selected",
      libraries: ["alpha", "beta"],
    };
    expect(toggleSagLibrary(nearlyAll, "gamma", CATALOGUE)).toEqual({
      mode: "all",
    });
  });

  test("不允许把库清空：清空不是关闭 SAG 的隐式方式", () => {
    const only: SagScopeSelection = { mode: "selected", libraries: ["alpha"] };
    expect(toggleSagLibrary(only, "alpha", CATALOGUE)).toEqual(only);
  });

  test("disabled 状态下勾选不改状态", () => {
    const disabled: SagScopeSelection = { mode: "disabled" };
    expect(toggleSagLibrary(disabled, "alpha", CATALOGUE)).toEqual(disabled);
  });

  test("selected 模式下逐个取消不会误判为 all", () => {
    const partial: SagScopeSelection = { mode: "selected", libraries: ["alpha"] };
    expect(toggleSagLibrary(partial, "beta", CATALOGUE)).toEqual({
      mode: "selected",
      libraries: ["alpha", "beta"],
    });
  });

  test("目录为空时不会把选择折叠成 all", () => {
    const partial: SagScopeSelection = { mode: "selected", libraries: ["alpha"] };
    expect(toggleSagLibrary(partial, "beta", [])).toEqual({
      mode: "selected",
      libraries: ["alpha", "beta"],
    });
  });

  test("isSagLibrarySelected 三态口径", () => {
    expect(isSagLibrarySelected({ mode: "all" }, "alpha")).toBe(true);
    expect(isSagLibrarySelected({ mode: "disabled" }, "alpha")).toBe(false);
    expect(
      isSagLibrarySelected(
        { mode: "selected", libraries: ["alpha"] },
        "beta",
      ),
    ).toBe(false);
  });

  test("clone 不共享数组引用", () => {
    const original: SagScopeSelection = {
      mode: "selected",
      libraries: ["alpha"],
    };
    const copy = cloneSagScopeSelection(original);
    expect(copy).toEqual(original);
    if (copy.mode === "selected") copy.libraries.push("beta");
    expect(original).toEqual({ mode: "selected", libraries: ["alpha"] });
  });

  test("摘要文本覆盖三态", () => {
    expect(describeSagScope({ mode: "all" }, 3)).toBe("all");
    expect(describeSagScope({ mode: "disabled" }, 3)).toBe("closed");
    expect(
      describeSagScope({ mode: "selected", libraries: ["alpha"] }, 3),
    ).toBe("1");
    expect(
      describeSagScope(
        { mode: "selected", libraries: ["alpha", "beta", "gamma"] },
        3,
      ),
    ).toBe("all");
  });
});
