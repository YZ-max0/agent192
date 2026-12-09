#!/usr/bin/env python3
"""端到端校验 knowledge_search 的输出预算：配置生效值 → RAGFlow 实检 → 格式化 → 预算闸门。

用途：每次改 tools.knowledge_search 的 max_chars_per_chunk / max_total_chars，
或改 tool_output.tool_overrides 之后跑一遍，确认
  ① 截断率（相对「无限预算基线」的逐条 citation 比对）是否达预期；
  ② 输出长度是否仍在 tool_output 的有效外置阈值以内（超了会被整条换成文件引用，
     模型看不到正文——这是静默失效，最危险的一种）。

用法：
    cd backend && uv run python ../scripts/verify_retrieval_budget.py
退出码：0 = 达标（截断率 ≤ MAX_RATE 且不外置），2 = 不达标，1 = 配置解析失败。
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for env_file in (ROOT / ".env", ROOT / "backend" / ".env"):
    if env_file.exists():
        from dotenv import load_dotenv

        load_dotenv(env_file, override=False)
os.environ.setdefault("DEER_FLOW_PROJECT_ROOT", str(ROOT))

from deerflow.agents.middlewares import tool_output_budget_middleware as mw  # noqa: E402
from deerflow.community.ragflow import tools as rtools  # noqa: E402
from deerflow.config.app_config import get_app_config  # noqa: E402

MAX_RATE = 2.0  # 可接受的截断率上限（%）

QUERIES = [
    "AGV类型分页查询接口的参数是什么",
    "新增AGV类型 接口 Body 参数 必填",
    "根据ID查询AGV类型",
    "SOP 流程步骤 责任人",
    "FaceTime 激活 FAQ",
    "借款逾期 坏账 如何处理",
    "CEO 工作台 首页 板块 功能",
    "LDS 用户与权限 配置",
    "常见问题 答案",
    "接口请求参数位置 参数名 类型 含义",
    "登录接口 字段 鉴权 token",
    "数据库连接 超时 重试",
]

ENTRY_RE = re.compile(r"\[citation:(\d+)\]\(#knowledge-[^)]+\)")


def parse_entries(text: str) -> list[str]:
    """按 citation 头切分，返回每条条目正文（不含头）。"""
    starts = [m.start() for m in ENTRY_RE.finditer(text)]
    out: list[str] = []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else len(text)
        body = text[s:e]
        nl = body.find("\n")
        out.append(body[nl + 1 :].rstrip() if nl >= 0 else body)
    return out


async def main() -> int:
    settings, err = await asyncio.to_thread(rtools._settings_or_error)
    if settings is None:
        print("!! settings 解析失败：", err)
        return 1

    print("=== 生效参数（来自 config.yaml） ===")
    print(f"  page_size            = {settings.page_size}")
    print(f"  max_chars_per_chunk  = {settings.max_chars_per_chunk}")
    print(f"  max_total_chars      = {settings.max_total_chars}")
    print(f"  datasets             = {len(settings.datasets or [])} 个")
    print()

    full = settings.model_copy(update={"max_chars_per_chunk": 100_000, "max_total_chars": 1_000_000})

    def pinned(s):
        return lambda app_config=None: (s, None)

    tot_entries = tot_cut = tot_cur = tot_full = 0
    rows = []
    for q in QUERIES:
        with mock.patch.object(rtools, "_settings_or_error", pinned(settings)):
            cur = await rtools.knowledge_search(q, _source_artifact={})
        with mock.patch.object(rtools, "_settings_or_error", pinned(full)):
            base = await rtools.knowledge_search(q, _source_artifact={})
        ce, be = parse_entries(cur), parse_entries(base)
        cut, detail = 0, []
        for i, ctext in enumerate(ce):
            if i < len(be) and len(ctext) < len(be[i]):
                cut += 1
                detail.append((len(be[i]), len(ctext)))
        tot_entries += len(ce)
        tot_cut += cut
        tot_cur += len(cur)
        tot_full += len(base)
        rows.append((q, len(ce), cut, len(cur), detail))

    print("=== 逐查询明细 ===")
    print(f"{'查询':<32} {'条数':>5} {'被截':>5} {'输出字符':>8}")
    print("-" * 60)
    for q, n, cut, lc, detail in rows:
        tail = ("  ← " + str(detail)) if detail else ""
        print(f"{q[:30]:<32} {n:>5} {cut:>5} {lc:>8}{tail}")

    rate = 100.0 * tot_cut / max(1, tot_entries)
    print("-" * 60)
    print(f"合计：写入 {tot_entries} 块，被截 {tot_cut} 块，截断率 {rate:.1f}%")
    print(f"总字符：{tot_cur}（无限预算基线 {tot_full}，保留率 {100.0 * tot_cur / max(1, tot_full):.1f}%）")
    print(f"估算 token（0.6 字/token）：{int(tot_cur * 0.6)}")
    print()

    cfg = get_app_config().tool_output
    trigger = mw._effective_trigger("knowledge_search", cfg)
    worst = max(r[3] for r in rows)
    dropped = mw.budget_source_artifact("x" * worst, None, trigger, summary="") is not None
    print("=== 工具输出预算闸门（真实函数） ===")
    print(f"  externalize_min_chars = {cfg.externalize_min_chars}")
    print(f"  tool_overrides        = {cfg.tool_overrides}")
    print(f"  fallback_max_chars    = {cfg.fallback_max_chars}")
    print(f"  → 有效阈值 _effective_trigger(knowledge_search) = {trigger}")
    print(f"  实测最长输出 = {worst} 字符；超出阈值 -> {worst > trigger}；会被整条丢弃 -> {dropped}")
    print()

    ok = (not worst > trigger) and (not dropped) and rate <= MAX_RATE
    print("=== 结论 ===")
    print(f"  截断率 {rate:.1f}%（目标 ≤{MAX_RATE}%）: {'PASS' if rate <= MAX_RATE else 'FAIL'}")
    print(f"  输出不被外置/丢弃             : {'PASS' if not (worst > trigger or dropped) else 'FAIL'}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
