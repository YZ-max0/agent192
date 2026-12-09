#!/usr/bin/env python3
"""knowledge_search 预算组合矩阵：给定若干 (max_chars_per_chunk, max_total_chars)
候选，用**真实检索结果**逐个实测截断率与上下文成本。

做法：每查询只抓一次「无限预算基线」（100000/1000000），再对每组候选各调一次
knowledge_search（mock 掉 settings），逐条 citation 与基线对齐比对。

用途：确定「再加预算还换不换得到收益」。2026-10-30 的结论是拐点在 3000/16000——
再往上只加深那一条 17k 超长块的摘录，被截块数恒为 1，等于纯烧上下文。

用法：
    cd backend && uv run python ../scripts/retrieval_budget_matrix.py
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

from deerflow.community.ragflow import tools as rtools  # noqa: E402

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

CONFIGS = [
    (1500, 8000),
    (3000, 16000),
    (3000, 20000),
    (4000, 20000),
    (4000, 24000),
    (3000, 28000),
]

ENTRY_RE = re.compile(r"\[citation:(\d+)\]\(#knowledge-[^)]+\)")


def parse_entries(text: str) -> list[str]:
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
        print("!! settings:", err)
        return 1

    full = settings.model_copy(update={"max_chars_per_chunk": 100_000, "max_total_chars": 1_000_000})

    def pinned(s):
        return lambda app_config=None: (s, None)

    baseline: dict[str, list[str]] = {}
    for q in QUERIES:
        with mock.patch.object(rtools, "_settings_or_error", pinned(full)):
            txt = await rtools.knowledge_search(q, _source_artifact={})
        baseline[q] = parse_entries(txt)
    print(f"基线抓取完成：{sum(len(v) for v in baseline.values())} 块原文\n")

    print(f"{'配置':<13} {'写入块':<7} {'被截':<5} {'截断率':<8} {'总字符':<9} {'≈token':<9} 最长输出")
    print("-" * 74)
    summary = []
    for mcc, mtc in CONFIGS:
        cand = settings.model_copy(update={"max_chars_per_chunk": mcc, "max_total_chars": mtc})
        n = cut = chars = longest = 0
        worst = []
        for q in QUERIES:
            with mock.patch.object(rtools, "_settings_or_error", pinned(cand)):
                txt = await rtools.knowledge_search(q, _source_artifact={})
            ce, be = parse_entries(txt), baseline[q]
            c, det = 0, []
            for i, ct in enumerate(ce):
                if i < len(be) and len(ct) < len(be[i]):
                    c += 1
                    det.append((len(be[i]), len(ct)))
            n += len(ce)
            cut += c
            chars += len(txt)
            longest = max(longest, len(txt))
            if det:
                worst.append((q, det))
        rate = 100.0 * cut / max(1, n)
        summary.append((mcc, mtc, cut, rate, chars, worst))
        print(f"{f'{mcc}/{mtc}':<13} {n:<7} {cut:<5} {rate:<7.1f}% {chars:<9} {int(chars * 0.6):<9} {longest}")

    print("\n残余截断明细：")
    for mcc, mtc, cut, rate, chars, worst in summary:
        if not worst:
            print(f"  [{mcc}/{mtc}] 0 块被截")
        else:
            print(f"  [{mcc}/{mtc}] {cut} 块：")
            for q, d in worst:
                print(f"      {q!r:34} {d}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
