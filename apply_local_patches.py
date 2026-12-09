#!/usr/bin/env python3
"""重新应用 DeerFlow 本地补丁（上游同步会覆盖 config.yaml 与 community/ragflow/*）。

用法：
    python3 apply_local_patches.py           # 应用（幂等，可重复执行）
    python3 apply_local_patches.py --check   # 只检查状态，不写文件

背景（2026-10-30 16:25）：一次 "sync: 全收上游 upstream-latest" 覆盖了整个
community/ragflow/ 目录与 config.yaml（root 属主，mtime 全变 16:25），把下列
三处调优静默重置回上游默认值。本脚本用文本精确替换恢复，**保留全部注释与格式**。

补丁清单：
  1. knowledge_search.max_chars_per_chunk  800 -> 3000
     理由：单块上限不应兼任预算控制器；3000 覆盖实测 P99（2078），17k 级超长块
     在任何窗口值下都要靠总预算裁，窗口值再大无意义（见第 4 项）。
  2. task_continuity.enabled  false -> true
     理由：启用上游内建 recall memory（history_search / history_read / task_note）
     与摘要前原文归档。
  3. summarization.trigger.value  98304 -> 65536
     理由：摘要判定看 AIMessage 上报的 total_tokens（实测峰值 76171），
     98304 下永不触发 => 归档目录恒空。
  4. knowledge_search.max_total_chars  8000 -> 16000
     + tool_output.tool_overrides.knowledge_search = 20000
     理由：12 查询真实矩阵 1500/8000 截断率 7.1%（6/85 块）→ 3000/16000 降到 1.1%（1/87）。
     必须成对改：原 externalize_min_chars=8000 会把 >8000 的结果整条外置成文件引用，
     模型看不到正文；tool_overrides 把 knowledge_search 的有效阈值抬到
     min(20000, fallback_max_chars=30000)=20000，全局 8000 不动。

代码侧补丁见 patches/*.patch（git apply）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CONFIG = Path("/home/pc/deer-flow/config.yaml")

TOP_LEVEL = re.compile(r"^[a-z_]+:")


def is_top(name: str):
    """匹配顶格（无缩进）的顶层键行，容忍行尾换行。"""
    return lambda s: s.rstrip("\n") == name


def find_block(lines: list[str], is_start) -> tuple[int, int] | None:
    """返回 [start, end) 行区间；end 为块结束（不包含）。"""
    for i, line in enumerate(lines):
        if is_start(line):
            j = i + 1
            while j < len(lines) and not (TOP_LEVEL.match(lines[j]) or lines[j].startswith("- name:")):
                j += 1
            return i, j
    return None


def set_scalar(lines: list[str], idx: int, key: str, value: str) -> bool:
    """把第 idx 行的标量值改成 value，保留缩进、行尾换行符与行尾注释。

    ★ 必须保留 newline：lines 来自 splitlines(keepends=True)，若重建时丢掉行尾
    "\\n"，会把下一行黏到本行（2026-10-30 首版踩过：max_chars_per_chunk 与
    max_total_chars 被合并成一行）。
    """
    line = lines[idx]
    newline = "\n" if line.endswith("\n") else ""
    body = line[:-1] if newline else line
    m = re.match(r"^(\s*)" + re.escape(key) + r":(\s*)([^#]*?)(\s*#.*)?$", body)
    if not m:
        return False
    indent, _, _, comment = m.groups()
    new = f"{indent}{key}: {value}" + (f"  {comment.strip()}" if comment else "") + newline
    if line == new:
        return False
    lines[idx] = new
    return True


def _patch_scalar_in_tool(lines: list[str], apply: bool, tool: str, key: str, want: str) -> str:
    """把某个 tool 段内的标量键改成 want。返回可读状态行。"""
    blk = find_block(lines, lambda s: s.strip() == f"- name: {tool}")
    if blk is None:
        return f"✗ 未找到 {tool} 段"
    start, end = blk
    for i in range(start, end):
        m = re.match(r"^\s*" + re.escape(key) + r":\s*(\S+)", lines[i])
        if m:
            cur = m.group(1)
            if cur == want:
                return f"✓ {tool}.{key} 已是 {want}"
            if apply:
                set_scalar(lines, i, key, want)
                return f"● {tool}.{key} {cur} -> {want}"
            return f"✗ {tool}.{key} 当前 {cur}，应为 {want}"
    return f"✗ {tool} 段内无 {key}"


def patch_task_continuity(lines: list[str], apply: bool) -> str:
    blk = find_block(lines, is_top("task_continuity:"))
    if blk is None:
        return "✗ 未找到 task_continuity 段"
    start, end = blk
    for i in range(start, end):
        m = re.match(r"^\s*enabled:\s*(\S+)", lines[i])
        if m:
            cur = m.group(1)
            if cur == "true":
                return "✓ task_continuity.enabled 已是 true"
            if apply:
                set_scalar(lines, i, "enabled", "true")
                return f"● task_continuity.enabled {cur} -> true"
            return f"✗ task_continuity.enabled 当前 {cur}，应为 true"
    return "✗ task_continuity 段内无 enabled"


def patch_trigger(lines: list[str], apply: bool) -> str:
    blk = find_block(lines, is_top("summarization:"))
    if blk is None:
        return "✗ 未找到 summarization 段"
    start, end = blk
    trig = None
    for i in range(start, end):
        if re.match(r"^\s*trigger:\s*$", lines[i]):
            trig = i
            break
    if trig is None:
        return "✗ summarization 段内无 trigger 列表"
    for i in range(trig + 1, end):
        if TOP_LEVEL.match(lines[i]) or re.match(r"^\s*keep:", lines[i]):
            break
        m = re.match(r"^\s*value:\s*(\S+)", lines[i])
        if m:
            cur = m.group(1)
            if cur == "65536":
                return "✓ summarization.trigger.value 已是 65536"
            if apply:
                set_scalar(lines, i, "value", "65536")
                return f"● summarization.trigger.value {cur} -> 65536"
            return f"✗ summarization.trigger.value 当前 {cur}，应为 65536"
    return "✗ trigger 列表内无 value"


def patch_tool_overrides(lines: list[str], apply: bool) -> str:
    """确保 tool_output 段内有 tool_overrides.knowledge_search = 20000。

    有效阈值 = min(tool_overrides[name], fallback_max_chars)，见
    tool_output_budget_middleware._effective_trigger()。缺这一条时，
    max_total_chars=16000 会让整条检索结果被外置成文件引用，模型看不到正文。
    """
    blk = find_block(lines, is_top("tool_output:"))
    if blk is None:
        return "✗ 未找到 tool_output 段"
    start, end = blk
    for i in range(start, end):
        if re.match(r"^\s*tool_overrides:\s*$", lines[i]):
            for j in range(i + 1, end):
                if re.match(r"^\s{0,3}\S", lines[j]):  # 缩进回退 => 子块结束
                    break
                m = re.match(r"^\s*knowledge_search:\s*(\S+)", lines[j])
                if m:
                    cur = m.group(1)
                    if cur == "20000":
                        return "✓ tool_output.tool_overrides.knowledge_search 已是 20000"
                    if apply:
                        set_scalar(lines, j, "knowledge_search", "20000")
                        return f"● tool_overrides.knowledge_search {cur} -> 20000"
                    return f"✗ tool_overrides.knowledge_search 当前 {cur}，应为 20000"
            if apply:
                lines.insert(i + 1, "    knowledge_search: 20000\n")
                return "● tool_overrides.knowledge_search 缺失 -> 20000"
            return "✗ tool_overrides 存在但缺 knowledge_search"
    if apply:
        indent = "  "
        lines.insert(start + 1, f"{indent}tool_overrides:\n{indent}  knowledge_search: 20000\n")
        return "● tool_output.tool_overrides 缺失 -> 新增 knowledge_search: 20000"
    return "✗ tool_output 段内无 tool_overrides"


def main() -> int:
    apply = "--check" not in sys.argv
    if not CONFIG.exists():
        print("✗ 配置文件不存在：", CONFIG)
        return 2
    lines = CONFIG.read_text(encoding="utf-8").splitlines(keepends=True)

    results = [
        _patch_scalar_in_tool(lines, apply, "knowledge_search", "max_chars_per_chunk", "3000"),
        _patch_scalar_in_tool(lines, apply, "knowledge_search", "max_total_chars", "16000"),
        patch_tool_overrides(lines, apply),
        patch_task_continuity(lines, apply),
        patch_trigger(lines, apply),
    ]
    total = 5
    print(("[应用] " if apply else "[检查] ") + str(CONFIG))
    for r in results:
        print("   " + r)

    if apply:
        CONFIG.write_text("".join(lines), encoding="utf-8")
        print("   已写回。")
        pending = [r for r in results if r.startswith("✗")]
        return 1 if pending else 0
    bad = [r for r in results if r.startswith("✗")]
    print(f"\n   {total - len(bad)}/{total} 已就位，{len(bad)} 项待恢复")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
