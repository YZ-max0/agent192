#!/usr/bin/env python3
"""把 TrackCompass 的 SQLite 快照导出成个人工作台可直读的 insights.json。

为什么是「快照」而不是直连 API：
  TrackCompass 需要常驻 :8020（该端口当前被另一个网关占用），
  而工作台只做「看」，不需要它的交互能力。导出静态 JSON 后工作台零依赖。

用法：
  python3 scripts/export_assistant_insights.py                  # 默认路径
  python3 scripts/export_assistant_insights.py --db /path/x.db --out /path/y.json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone, timedelta

DEFAULT_DB = "/mnt/d/01code/business/trackcompass/backend/trackcompass.db"
DEFAULT_OUT = "/home/pc/deer-flow/clients/assistant/data/insights.json"
CST = timezone(timedelta(hours=8))

LEVEL_ORDER = {"high": 0, "medium": 1, "low": 2, "": 3}

#: 产品的规范级别是 critical/warning/info，但库里三套写法混存
#: （含历史 high/medium/low）。工作台只区分「高危/中危/低危」三档，
#: 这里统一归一到 high/medium/low —— 否则 critical 会落到 LEVEL_ORDER 的
#: 默认值 3，被排到列表最后且在前端显示成「低危」。
_LEVEL_MAP = {
    "critical": "high", "high": "high", "severe": "high",
    "warning": "medium", "medium": "medium", "warn": "medium",
    "info": "low", "low": "low", "notice": "low",
}


def norm_level(raw) -> str:
    return _LEVEL_MAP.get(str(raw or "").strip().lower(), "low")


def utc_to_cst(s) -> str:
    """把库里 naive UTC 的时间串转成东八区。

    `alerts.created_at` 由 `datetime.utcnow` 落库（naive UTC），而
    `signals.published_at` 是各数据源给出的本地时间 —— 两者在卡片上相邻展示，
    不换算就会整整差 8 小时（实测预警显示 03:43、信号显示 11:17）。
    """
    if not s:
        return ""
    try:
        dt = datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(s)[:19]
    return (dt + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")


def rows(cur, sql, args=()):
    cur.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def clip(s, n):
    s = (s or "").strip().replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def parse_iso(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(s)[:26], fmt).replace(tzinfo=CST)
        except ValueError:
            continue
    return None


def open_ro(db_path: str):
    """打开源库，返回 `(连接, 清理函数)`。只读优先，跨文件系统时退回复制副本。

    为什么需要退路：库在 `/mnt/d`（Windows 盘），WSL 经 DrvFs 访问，而 sqlite
    处于 WAL 模式。跨 DrvFs 直接 open 会抛 `disk I/O error`（实测复现）。

    ⚠️ 退路**不能**用 `?immutable=1`：immutable 会忽略 `-wal`，只能看到已
    checkpoint 的旧数据（实测：immutable 读到 68 条旧信号、最新 09-16；
    带 -wal 一起拷再打开读到 184 条、最新 11-25）。所以必须把
    `db + -wal + -shm` 三个文件一起拷到本地临时目录，以**普通模式**打开，
    让 sqlite 自己把 WAL 回放上来。
    """
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        con.execute("select count(*) from sqlite_master").fetchone()   # 触发真正的打开
        return con, lambda: None
    except sqlite3.OperationalError:
        pass

    tmpdir = tempfile.mkdtemp(prefix="tc_export_")
    local = os.path.join(tmpdir, "snapshot.db")
    try:
        shutil.copyfile(db_path, local)
        for ext in ("-wal", "-shm"):
            src = db_path + ext
            if os.path.exists(src):
                shutil.copyfile(src, local + ext)
        con = sqlite3.connect(local, timeout=10)
        con.execute("select count(*) from sqlite_master").fetchone()
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    return con, lambda: shutil.rmtree(tmpdir, ignore_errors=True)


def build(db_path: str) -> dict:
    con, cleanup = open_ro(db_path)
    cur = con.cursor()

    trends = rows(cur, """
        select name, description, industry, direction, score, confidence, factors, evidence, updated_at
        from trends order by score desc
    """)
    out_trends = []
    for t in trends:
        fac = {}
        try:
            fac = json.loads(t.get("factors") or "{}")
        except Exception:
            pass
        ev = 0
        try:
            e = json.loads(t.get("evidence") or "[]")
            ev = len(e) if isinstance(e, list) else 0
        except Exception:
            pass
        out_trends.append({
            "name": t["name"],
            "desc": clip(t["description"], 220),
            "industry": t.get("industry") or "—",
            "direction": t.get("direction") or "neutral",
            "score": round(float(t.get("score") or 0), 4),
            "confidence": round(float(t.get("confidence") or 0), 3),
            "tags": list((fac or {}).get("_tags") or [])[:4],
            "evidence": ev,
        })

    alerts = rows(cur, """
        select rule_name, level, title, summary, status, created_at
        from alerts order by created_at desc
    """)
    # 先按时间倒序，再按级别稳定排序 ⇒ 「级别优先、同级别内最新在前」。
    # 若直接对 (级别, 时间) 升序排，同级别会把 9 月的旧消息排在最前，
    # 今天的预警反而被压到下面 —— 卡片看起来就像没更新。
    alerts.sort(key=lambda a: str(a.get("created_at") or ""), reverse=True)
    alerts.sort(key=lambda a: LEVEL_ORDER.get(norm_level(a.get("level")), 3))
    out_alerts = [{
        "rule": a.get("rule_name") or "signal",
        "level": norm_level(a.get("level")),
        "title": a["title"],
        "summary": clip(a.get("summary"), 200),
        "status": a.get("status") or "open",
        "at": utc_to_cst(a.get("created_at")),
    } for a in alerts]

    signals = rows(cur, """
        select source, signal_type, title, url, published_at, industry, sentiment, keywords
        from signals order by published_at desc
    """)
    out_signals = []
    for s in signals:
        kw = []
        try:
            k = json.loads(s.get("keywords") or "[]")
            kw = [str(x) for x in (k if isinstance(k, list) else [])][:4]
        except Exception:
            pass
        out_signals.append({
            "source": s.get("source") or "unknown",
            "type": s.get("signal_type") or "news",
            "title": clip(s.get("title"), 160),
            "url": s.get("url") or "",
            "at": (s.get("published_at") or "")[:19],
            "industry": s.get("industry") or "",
            "sentiment": s.get("sentiment"),
            "keywords": kw,
        })

    sources = {}
    for s in out_signals:
        sources[s["source"]] = sources.get(s["source"], 0) + 1

    latest_signal = max((s["at"] for s in out_signals), default="")
    latest_alert = max((a["at"] for a in out_alerts), default="")
    # 趋势的「截至」用 updated_at：趋势是重扫时整体重算的，created_at 会一直停在首次入库时间。
    # updated_at 同样落的是 naive UTC，按东八区换算后再取日期。
    latest_trend = max((utc_to_cst(t.get("updated_at")) for t in trends), default="")
    con.close()
    cleanup()

    return {
        "meta": {
            "generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
            "source_db": db_path,
            "db_mtime": datetime.fromtimestamp(os.path.getmtime(db_path), CST).strftime("%Y-%m-%d %H:%M:%S"),
            "counts": {"trends": len(out_trends), "alerts": len(out_alerts), "signals": len(out_signals)},
            "sources": sources,
            "latest_signal_at": latest_signal,
            "latest_alert_at": latest_alert,
            "latest_trend_at": latest_trend,
            "note": "TrackCompass(赛道罗盘) 只读快照；分三线：news 新闻 / policy 政策 / paper 论文",
        },
        "trends": out_trends,
        "alerts": out_alerts,
        "signals": out_signals,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("TRACKCOMPASS_DB", DEFAULT_DB))
    ap.add_argument("--out", default=DEFAULT_OUT)
    a = ap.parse_args()

    if not os.path.exists(a.db):
        sys.exit(f"找不到数据库: {a.db}")
    data = build(a.db)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    tmp = a.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, a.out)

    m = data["meta"]
    print(f"写出 {a.out}  ({os.path.getsize(a.out)/1024:.1f} KB)")
    print(f"  趋势 {m['counts']['trends']} / 消息 {m['counts']['alerts']} / 信号 {m['counts']['signals']}")
    print(f"  最新信号 {m['latest_signal_at']} | 最新告警 {m['latest_alert_at']}")
    print(f"  来源 {m['sources']}")


if __name__ == "__main__":
    main()
