"""Compact, citation-friendly formatting for RAGFlow retrieval results."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

from deerflow.knowledge import KnowledgeCapabilities, KnowledgeSource, RetrievalHit, RetrievalResult
from deerflow.knowledge.sources import truncate as _truncate

CAPABILITIES = KnowledgeCapabilities(operations=frozenset({"search", "sources", "catalog", "documents", "dataset_filter", "document_filter"}))

# ★ 本地补丁（2026-10-30 budget-fit，上游同步后需重新应用）
# 一条 source 至少要有这么多字符才值得产出。低于此值直接停止，而不是写入一个
# 占着 citation 编号却没有可用内容的「残渣 source」。原实现在 allowance >= 1 时
# 就继续，实测预算见底时会塞进 5 个字符（前 4 字 + 省略号）。
MIN_ALLOWANCE = 200


def normalize_retrieval_result(result: Mapping[str, Any], *, dataset_names_by_id: Mapping[str, str]) -> RetrievalResult:
    """Map public retrieval fields to attributable evidence, without locators."""
    aggregates = _document_aggregates(result.get("doc_aggs"))
    names = {str(item["doc_id"]): item["doc_name"] for item in aggregates if item.get("doc_id") and isinstance(item.get("doc_name"), str)}
    hits = []
    chunks = result.get("chunks")
    for chunk in chunks if isinstance(chunks, list) else []:
        if not isinstance(chunk, Mapping) or not isinstance(chunk.get("content"), str):
            continue
        content = chunk["content"].strip()
        if not content:
            continue
        title = chunk.get("document_keyword") or names.get(str(chunk.get("document_id")))
        source = None
        if isinstance(title, str) and title.strip():
            source = KnowledgeSource(provider="ragflow", title=title.strip()[:500], excerpt=content[:100_000], dataset_name=dataset_names_by_id.get(str(chunk.get("dataset_id"))))
        score = _score(chunk.get("similarity"))
        hits.append(RetrievalHit(content=content[:100_000], source=source, score=score if score is not None and math.isfinite(score) else None))
    return RetrievalResult(hits=hits)


def _document_aggregates(value: object) -> list[Mapping[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    if isinstance(value, Mapping):
        return [item for item in value.values() if isinstance(item, Mapping)]
    return []


def _score(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def format_retrieval_result(
    result: Mapping[str, Any],
    *,
    dataset_names_by_id: Mapping[str, str],
    max_chars_per_chunk: int = 800,
    max_total_chars: int = 8000,
) -> str:
    """Format one RAGFlow retrieval response into compact cited text.

    Verified against RAGFlow v0.26.4 and v0.27.0: the REST retrieval endpoint
    normalizes response chunk fields before returning them (for example,
    ``kb_id`` becomes ``dataset_id``). Only those public response field names
    are consumed, and dataset IDs are mapped back to the operator-configured
    names before anything reaches the model.
    """
    raw_chunks = result.get("chunks")
    if not isinstance(raw_chunks, list):
        raw_chunks = []
    chunks = [chunk for chunk in raw_chunks if isinstance(chunk, Mapping)]
    if not chunks:
        return "No relevant content found."

    aggregates = _document_aggregates(result.get("doc_aggs"))
    document_names_by_id = {str(item["doc_id"]): str(item["doc_name"]) for item in aggregates if item.get("doc_id") and item.get("doc_name")}

    entries: list[str] = []
    for index, chunk in enumerate(chunks, start=1):
        dataset_id = chunk.get("dataset_id")
        dataset_name = dataset_names_by_id.get(str(dataset_id), "Unknown dataset")

        document_id = chunk.get("document_id")
        document_name = chunk.get("document_keyword")
        if not document_name and document_id:
            document_name = document_names_by_id.get(str(document_id))
        document_name = str(document_name or "Unknown document")

        similarity = _score(chunk.get("similarity"))
        score_suffix = f"  (score {similarity:.2f})" if similarity is not None else ""
        content = str(chunk.get("content") or "").strip()
        content = _truncate(content, max_chars_per_chunk)
        entries.append(f"[{index}] {dataset_name} / {document_name}{score_suffix}\n{content}")

    if aggregates:
        summaries: list[str] = []
        for item in aggregates:
            name = item.get("doc_name")
            if not name:
                continue
            count = item.get("count")
            count_text = str(count) if isinstance(count, int) and not isinstance(count, bool) else "?"
            unit = "chunk" if count == 1 else "chunks"
            summaries.append(f"{name} ({count_text} {unit})")
        if summaries:
            entries.append(f"Matched documents: {', '.join(summaries)}")

    formatted = "\n\n".join(entries)
    truncation_marker = "… (response truncated)"
    if len(formatted) <= max_total_chars:
        return formatted
    if max_total_chars <= len(truncation_marker):
        return truncation_marker[:max_total_chars]
    prefix_length = max_total_chars - len(truncation_marker)
    return f"{formatted[:prefix_length].rstrip()}{truncation_marker}"


def format_retrieval_sources(
    result: Mapping[str, Any],
    *,
    dataset_names_by_id: Mapping[str, str],
    max_chars_per_chunk: int = 800,
    max_total_chars: int = 8000,
    redact: Callable[[object], str] = str,
) -> tuple[str, dict[str, Any] | None]:
    """Pair model-visible citations with bounded, immutable retrieval snapshots.

    Citation identifiers are independent of provider IDs and unique per call.
    Only entries actually included in the text receive a source record; the
    artifact retains the same excerpt the model saw, never an unbounded payload.
    """
    from uuid import uuid4

    chunks = result.get("chunks")
    if not isinstance(chunks, list):
        return "No relevant content found.", None
    call_id = uuid4().hex
    aggregates = _document_aggregates(result.get("doc_aggs"))
    names = {str(item["doc_id"]): str(item["doc_name"]) for item in aggregates if item.get("doc_id") and item.get("doc_name")}
    entries: list[str] = []
    sources: list[dict[str, Any]] = []
    remaining = max_total_chars
    # ★ 本地补丁（2026-10-30 budget-fit，上游同步后需重新应用）
    # 原实现 allowance = min(max_chars_per_chunk, remaining - header - sep) 有两个缺陷：
    #   1) 单块上限与总预算互相打架：召回条数少时（如仅 1 条）预算大量闲置却仍按上限
    #      硬截——实测 3035 字符的块只给 1500，同时 6392 字符的预算分文未用；
    #   2) 预算见底时仍以 allowance >= 1 塞入条目，产出 5 字符残渣（现由 MIN_ALLOWANCE 拦截）。
    # 现改为：可用预算不足 MIN_ALLOWANCE 直接停；条数少时把闲置预算让给单块
    # （仅当「可用预算 / 剩余条数」高于配置上限才放大），条数多时仍以配置上限为准，
    # 避免前几条把预算吃光导致后面的条目整条丢弃。
    window = chunks[:100]
    for index, chunk in enumerate(window):
        if not isinstance(chunk, Mapping):
            continue
        dataset_id = chunk.get("dataset_id")
        document_id = chunk.get("document_id")
        chunk_id = chunk.get("id")
        # Incomplete or out-of-scope locators must not become verified sources.
        if not all(isinstance(value, str) and value and len(value) <= 256 for value in (dataset_id, document_id, chunk_id)):
            continue
        if dataset_id not in dataset_names_by_id:
            continue
        source_id = f"{call_id}-{len(sources) + 1}"
        dataset_name = redact(dataset_names_by_id[dataset_id])[:512]
        document_name = redact(str(chunk.get("document_keyword") or names.get(document_id) or "Unknown document"))[:512]
        # Keep untrusted names outside the Markdown label to avoid link injection.
        header = f"[citation:{len(sources) + 1}](#knowledge-{source_id}) {dataset_name} / {document_name}\n"
        text = redact(str(chunk.get("content") or "").strip())
        # ★ 本地补丁（2026-10-30 budget-fit）：可用预算不足一条的最小可读长度就停，
        # 不产出残渣条目；条数少时把闲置预算让给当前块，条数多时维持配置上限。
        available = remaining - len(header) - (2 if entries else 0)
        # ★ 本地补丁（2026-10-30 二修）：MIN_ALLOWANCE 只用于「第二条起别再塞残渣」，
        # 不用于「首条也不给」。首条若被拦，sources 为空 ⇒ 本函数返回 artifact=None，
        # 调用方（ragflow/tools.py）只能退回第二套格式化器重算；一旦那套也拿不到来源，
        # 模型会看到一段**没有 [citation:N] 编号**的正文，来源面板却是空的 —— 零报错、
        # 零崩溃的静默降级，模型还可能自造 citation 编号。宁可给一条短摘录并标
        # truncated=True，也要保住「文本与来源成对」这条不变式。
        if available < 1 or (entries and available < MIN_ALLOWANCE):
            break
        pending = max(1, len(window) - index)
        allowance = min(max(max_chars_per_chunk, available // pending), available)
        excerpt = _truncate(text, allowance)
        entry = header + excerpt
        entries.append(entry)
        remaining -= len(entry) + (2 if len(entries) > 1 else 0)
        positions = chunk.get("positions")
        pages = (
            sorted({position[0] for position in positions[:100] if isinstance(position, (list, tuple)) and position and isinstance(position[0], int) and not isinstance(position[0], bool) and 1 <= position[0] <= 1_000_000})
            if isinstance(positions, list)
            else []
        )
        sources.append(
            {
                "id": source_id,
                "provider": "ragflow",
                "dataset_id": redact(dataset_id),
                "document_id": redact(document_id),
                "chunk_id": redact(chunk_id),
                "dataset_name": dataset_name,
                "document_name": document_name,
                "text": excerpt,
                "truncated": len(excerpt) < len(text),
                "pages": pages,
            }
        )
    if not sources:
        # Legacy/incomplete provider responses still yield useful readable text.
        return redact(format_retrieval_result(result, dataset_names_by_id=dataset_names_by_id, max_chars_per_chunk=max_chars_per_chunk, max_total_chars=max_total_chars)), None
    return "\n\n".join(entries), {"knowledge_sources": {"version": 1, "sources": sources}}
