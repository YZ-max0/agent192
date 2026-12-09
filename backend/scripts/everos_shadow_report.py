"""Observe what the EverOS shadow track received and made of it.

Companion to ``everos_shadow_middleware``: that middleware records *inputs*
(who said what, whether the write landed) but deliberately does not record
recall, because EverOS extracts asynchronously and a same-turn lookup would log
a guaranteed miss. This script closes the loop afterwards.

Two modes:

``recall`` (default)
    Replay every recorded turn's query against **both** backends and print what
    each would inject. This is the "does EverOS return something sane" view --
    and the only place a side-by-side comparison is possible, since at runtime
    only one backend is live.

``dump``
    Print the episodes / atomic facts EverOS actually extracted for a user,
    straight from ``/get``. This is the "is the input being understood" view:
    extraction quality (subject / summary / facts) is visible without guessing
    from a search score.

Usage::

    python -m scripts.everos_shadow_report --limit 10
    python -m scripts.everos_shadow_report --mode dump --user <user_id>
    python -m scripts.everos_shadow_report --sink /path/to/everos_shadow.jsonl --json

Read-only against both backends. Nothing here writes or injects.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HARNESS = _REPO_ROOT / "backend" / "packages" / "harness"
if str(_HARNESS) not in sys.path:
    sys.path.insert(0, str(_HARNESS))

DEFAULT_SINK = _REPO_ROOT / "logs" / "memory_shadow" / "everos_shadow.jsonl"


def _load_records(sink: Path, limit: int) -> list[dict[str, Any]]:
    if not sink.exists():
        raise SystemExit(f"sink not found: {sink}\n(has any run gone through the shadow middleware yet?)")
    lines = sink.read_text(encoding="utf-8").splitlines()
    records: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def _short(text: str, width: int = 68) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _boot(config_path: str | None):
    """Load config the way the Gateway does, then build both managers.

    ``get_app_config()`` must run first: ``get_memory_config()`` returns the
    module-level default while no AppConfig has been loaded, so the live manager
    would otherwise be built from defaults instead of the file.
    """
    import os

    if config_path:
        os.environ["DEER_FLOW_CONFIG_PATH"] = str(Path(config_path).resolve())
    from deerflow.config.app_config import get_app_config

    app = get_app_config()
    from deerflow.agents.memory import get_memory_manager

    live = get_memory_manager()
    from deerflow.agents.memory.backends.everos.everos_manager import EverOSMemoryManager

    shadow_cfg = _shadow_backend_config(app)
    shadow = EverOSMemoryManager(backend_config=shadow_cfg, mode="middleware")  # type: ignore[arg-type]
    return live, shadow


def _shadow_backend_config(app) -> dict[str, Any]:
    """Read the shadow middleware's ``backend_config`` from config.yaml.

    Single source of truth: whatever the middleware was launched with is what
    the report compares against. Falls back to the adapter defaults when the
    middleware is not configured.
    """
    for entry in getattr(app.extensions, "middlewares", None) or []:
        class_path = getattr(entry, "class_path", None) or (entry if isinstance(entry, str) else "")
        if "EverOSShadowMiddleware" not in str(class_path):
            continue
        kwargs = getattr(entry, "kwargs", None) or {}
        return dict(kwargs.get("backend_config") or {})
    return {}


def _mode_recall(records: list[dict[str, Any]], *, live, shadow, wait: float) -> int:
    if wait:
        print(f"等待 {wait:.0f}s 让 EverOS 完成提取…")
        time.sleep(wait)
    print(f"\n{'线程':<14} {'收到/发出':>9} {'EverOS命中':>10} {'live注入':>9}  EverOS 召回预览")
    print("-" * 108)
    with_content = 0
    for record in records:
        query = (record.get("input") or {}).get("user_preview") or ""
        user_id = record.get("user_id")
        agent_name = record.get("agent_name")
        if not query:
            continue
        arrived = (record.get("input") or {}).get("message_count", 0)
        sent = (record.get("payload") or {}).get("sent", "?")
        try:
            hits = shadow.search(query, top_k=5, user_id=user_id, agent_name=agent_name)
        except Exception as e:
            hits = []
            print(f"{_short(str(record.get('thread_id')), 14):<14} {arrived}/{sent:<6} {'ERR':>10} {'-':>9}  {type(e).__name__}: {e}")
            continue
        try:
            live_ctx = live.get_context(user_id, agent_name=agent_name, thread_id=record.get("thread_id"), query=query)
        except Exception:
            live_ctx = ""
        preview = _short(hits[0]["content"]) if hits else "(空)"
        if hits:
            with_content += 1
        print(f"{_short(str(record.get('thread_id')), 14):<14} {arrived}/{sent:<6} {len(hits):>10} {len(live_ctx or ''):>9}  {preview}")
    print("-" * 100)
    print(f"共 {len(records)} 条记录；EverOS 有召回 {with_content} 条，空 {len(records) - with_content} 条")
    if with_content == 0:
        print("提示：写入是异步提取（~1s LLM + 排队）。用 --wait 30 再看。")
    return 0


def _mode_dump(*, shadow, user_id: str, agent_name: str | None, limit: int) -> int:
    doc = shadow.get_memory(user_id=user_id, agent_name=agent_name)
    facts = doc.get("facts") or []
    print(f"\nEverOS 中 user={user_id} agent={agent_name or '(default)'} 的记忆条目：{len(facts)}")
    print("=" * 100)
    for index, fact in enumerate(facts[:limit], start=1):
        print(f"[{index}] {fact.get('createdAt')}  {fact.get('source')}  score={fact.get('confidence')}")
        print(f"    {_short(fact.get('content'), 400)}")
    print("=" * 100)
    if not facts:
        print("(空) —— 该 user 没有 episode。检查 user_id 是否与写入时一致，或提取是否完成。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EverOS shadow-track report (read-only)")
    parser.add_argument("--mode", choices=("recall", "dump"), default="recall")
    parser.add_argument("--sink", default=str(DEFAULT_SINK), help="middleware JSONL sink")
    parser.add_argument("--limit", type=int, default=10, help="how many recent records")
    parser.add_argument("--config", default=None, help="config.yaml path (default: project root)")
    parser.add_argument("--wait", type=float, default=0.0, help="seconds to wait before recall")
    parser.add_argument("--user", default=None, help="dump mode: user_id")
    parser.add_argument("--agent", default=None, help="dump mode: agent_name (app scope)")
    parser.add_argument("--json", action="store_true", help="emit the records as JSON")
    args = parser.parse_args(argv)

    try:
        if args.mode == "dump":
            if not args.user:
                raise SystemExit("dump 模式需要 --user")
            _, shadow = _boot(args.config)
            return _mode_dump(shadow=shadow, user_id=args.user, agent_name=args.agent, limit=args.limit)

        records = _load_records(Path(args.sink), args.limit)
        if args.json:
            print(json.dumps(records, ensure_ascii=False, indent=2))
            return 0
        live, shadow = _boot(args.config)
        return _mode_recall(records, live=live, shadow=shadow, wait=args.wait)
    except SystemExit:
        raise
    except Exception as e:  # keep the traceback: this is a debugging tool
        print(f"报告失败: {type(e).__name__}: {e}", file=sys.stderr)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
