"""L0 task-constraint layer: restate explicit user requirements on every turn.

See :mod:`deerflow.agents.task_constraint_state` for why the memory module cannot
serve this need. This middleware supplies the two missing halves:

``before_agent`` - capture
    Explicit requirements are detected in the user's *own* messages and
    checkpointed into ``state["task_constraints"]``. Because they live in a state
    channel rather than in the message history, summarizing or trimming the
    conversation cannot drop them.

``wrap_model_call`` - inject
    The accumulated requirements are rendered as one hidden
    ``<task_constraints>`` message appended to every model request. The message is
    transient (never returned as a state update) and rebuilt from state on each
    call, so injection is idempotent and cannot accumulate duplicates.

Deliberate properties
---------------------
* **Replay-neutral.** The injected message is ``hide_from_ui`` and
  provenance-stamped, and the record/replay harness excludes both from its input
  hash (``tests/replay_provider.py::_canonical_messages``). It adds no model
  call, so neither the graph shape nor the call count changes and no recorded
  scenario goes stale.
* **No extra model call and no LLM classifier.** Capture is deterministic. The
  discarded alternatives are why: a scene/requirement classifier is a *new*
  error source (a false negative silently drops the requirement; a false
  positive injects a requirement the user never made), whereas this rule can only
  ever restate words the user actually wrote.
* **Conservative on purpose.** A sentence is captured through one of two
  narrow paths: it names an artefact/format token *and* an action that shapes it,
  or it states an explicit rule directive ("用中文回答", "结论先行", "不要编造数据")
  without a deliberative/interrogative frame. Mentioning "Excel" while
  describing an attachment is not a requirement; wondering "需不需要用中文" is not
  one either.
* **No conflict resolution.** Every captured requirement is rendered, in order,
  under a policy line that tells the model the latest explicit statement wins.
  Inferring a precedence lattice is deliberately out of scope here.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from html import escape
from typing import Final, override

from deerflow_extension_api import ContentKind, provenance_kwargs, read_provenance
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import AnyMessage, HumanMessage
from langgraph.runtime import Runtime

from deerflow.agents.middlewares.message_utils import insert_after_leading_system_messages, is_genuine_user_message
from deerflow.agents.task_constraint_state import MAX_TASK_CONSTRAINT_CHARS, TaskConstraint, normalize_task_constraints
from deerflow.agents.thread_state import ThreadState
from deerflow.utils.messages import message_to_text
from deerflow.utils.time import now_iso

__all__ = [
    "TaskConstraintMiddleware",
    "build_task_constraint_message",
    "detect_task_constraints",
    "is_explicit_requirement",
    "is_task_constraint_message",
    "render_task_constraints_block",
]

#: Reserved marker + ID prefix. Recognition needs the marker, the prefix and this
#: producer's provenance together, so a user message can never be mistaken for -
#: or by - an injection of this middleware.
_TASK_CONSTRAINT_MARKER: Final[str] = "task_constraints_injection"
_TASK_CONSTRAINT_ID_PREFIX: Final[str] = "task-constraints-"
_TASK_CONSTRAINT_PRODUCER_KIND: Final[str] = "task_constraint"

_TASK_CONSTRAINT_OPEN: Final[str] = "<task_constraints>"
_TASK_CONSTRAINT_CLOSE: Final[str] = "</task_constraints>"

#: Rendered every turn, so it must stay short. Older entries are dropped first.
_TASK_CONSTRAINT_BLOCK_BUDGET: Final[int] = 2000

_TASK_CONSTRAINT_POLICY: Final[str] = "以下是用户在本次任务中明确提出、仍需遵守的要求（含输出格式/字段/命名及硬性规则）：每轮必须继续遵守，不得因对话变长、历史被总结或话题转移而丢失；若用户之后又指定新要求，以最新一次为准。"

_SENTENCE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[。！？!?\n;；]+")
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")

#: An explicit requirement action. Narrow on purpose: a bare "要"/"用" would match
#: incidental prose ("我有个 Excel 文件要看"), which is exactly the noise this
#: layer must not add. The data/ops verbs below only ever fire alongside an
#: artefact token (see :func:`is_explicit_requirement`), so they widen recall for
#: task-shaped requirements ("把这个 csv 导入数据库") without opening that hole.
_REQUIREMENT_ACTIONS: Final[tuple[str, ...]] = (
    # output shaping
    "生成",
    "输出",
    "导出",
    "做成",
    "整理成",
    "改成",
    "改为",
    "转成",
    "换成",
    "保存为",
    "存为",
    "另存",
    "格式",
    "命名",
    "文件名",
    "字段",
    "表头",
    "列名",
    # data / ops verbs (require an artefact token as well)
    "汇总",
    "统计",
    "计算",
    "合并",
    "拆分",
    "筛选",
    "排序",
    "去重",
    "分组",
    "归类",
    "归档",
    "提取",
    "转换",
    "转化",
    "导入",
    "清洗",
    "校验",
    "对比",
    "分析",
    "保留",
    "精简",
    "缩略",
    "补齐",
    "补全",
    "填充",
    "透视",
    "翻译",
    "统一",
    "列出",
    "呈现",
    # english
    "generate",
    "export",
    "output",
    "convert",
    "save as",
    "format",
    "filename",
    "header",
)

#: An artefact or output-format token. ASCII tokens are matched on alphanumeric
#: boundaries so "md"/"doc" do not fire inside ordinary words.
_ARTIFACT_TOKENS: Final[tuple[str, ...]] = (
    "xlsx",
    "xls",
    "excel",
    "csv",
    "tsv",
    "markdown",
    "md",
    "pdf",
    "docx",
    "word",
    "pptx",
    "ppt",
    "json",
    "yaml",
    "yml",
    "html",
    "txt",
    "xml",
    "sheet",
    "表格",
    "报表",
    "文档",
    "幻灯片",
    "演示文稿",
    "图表",
    "折线图",
    "柱状图",
    "条形图",
    "饼图",
    "散点图",
    "甘特图",
    "流程图",
    "思维导图",
    "透视表",
    "透视图",
    "清单",
    "列表",
    "台账",
    "报告",
    "纪要",
    "计划表",
    "时间表",
    "进度表",
    "单位",
)

#: An explicit rule the user imposed, stated without naming an artefact - e.g.
#: "用中文回答", "结论先行", "不要编造数据", "不超过 200 字". These are imperative
#: phrasings that only occur when a rule is being set, so accepting them adds
#: recall without re-opening the "passing mention" hole the artefact requirement
#: closes. Deliberative/interrogative sentences are rejected separately: a rule
#: is stated, not mused about ("需不需要用中文?" is not a requirement).
_DIRECTIVE_MARKERS: Final[tuple[str, ...]] = (
    "必须",
    "务必",
    "一定要",
    "不得",
    "禁止",
    "只能",
    "一律",
    "为准",
    "不要",
    "用中文",
    "用英文",
    "中文回答",
    "英文回答",
    "结论先行",
    "先给结论",
    "简明",
    "简洁",
    "精简",
    "不超过",
    "至少",
    "最多",
    "字数",
    "行数",
    "篇幅",
    "控制在",
    "只保留",
    "只取",
    "只列",
    "仅保留",
)

#: A sentence that asks or deliberates rather than states. Applied to the
#: directive path only, so an imperative rule never has to fight the phrasing of
#: a request ("帮我生成 Excel 好吗" still qualifies through the artefact path).
_INTERROGATIVE_MARKERS: Final[tuple[str, ...]] = (
    "?",
    "？",
    "要不要",
    "需不需要",
    "想不想要",
    "是不是",
    "能不能",
    "可不可以",
    "是否可以",
    "行不行",
    "好吗",
    "怎么样",
    "怎么办",
)


def _has_ascii_token(text: str, token: str) -> bool:
    """Return whether *token* appears in *text* on alphanumeric boundaries."""
    return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text) is not None


def is_explicit_requirement(sentence: str) -> bool:
    """Return whether *sentence* states a requirement rather than mentions one.

    Two acceptance paths, both quoted-not-inferred:

    * **artefact path** - names an output artefact/format *and* an action that
      shapes it ("生成一份 CSV", "把这个 csv 导入数据库"). This is the original,
      highest-precision rule.
    * **directive path** - states an explicit rule without naming an artefact
      ("用中文回答", "结论先行", "不要编造数据", "不超过 200 字"). Added to close the
      recall gap where a real requirement carried no artefact token. A
      deliberative or interrogative sentence is rejected here, because a rule is
      stated, not mused about.
    """
    lowered = sentence.casefold()
    has_artefact = any(_has_ascii_token(lowered, token) for token in _ARTIFACT_TOKENS)
    if has_artefact and any(action in lowered for action in _REQUIREMENT_ACTIONS):
        return True
    if any(marker in lowered for marker in _INTERROGATIVE_MARKERS):
        return False
    return any(marker in lowered for marker in _DIRECTIVE_MARKERS)


def detect_task_constraints(messages: Iterable[AnyMessage], *, existing: Sequence[TaskConstraint] = ()) -> list[TaskConstraint]:
    """Return requirements stated in *messages* that are absent from *existing*.

    Only genuine user messages are read: framework injections, summaries and
    hidden UI replies are excluded, so a requirement can never be attributed to
    text the user did not write.
    """
    seen = {entry["text"].casefold() for entry in existing}
    found: list[TaskConstraint] = []
    for message in messages:
        if not is_genuine_user_message(message):
            continue
        text = message_to_text(message)
        if not text:
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(text):
            if not is_explicit_requirement(sentence):
                continue
            normalized = _WHITESPACE_RE.sub(" ", sentence).strip()[:MAX_TASK_CONSTRAINT_CHARS]
            if not normalized:
                continue
            key = normalized.casefold()
            if key in seen:
                continue
            seen.add(key)
            found.append({"text": normalized, "created_at": now_iso()})
    return found


def _render_block(items: Sequence[TaskConstraint]) -> str:
    lines = [_TASK_CONSTRAINT_OPEN, _TASK_CONSTRAINT_POLICY]
    lines.extend(f"- {escape(entry['text'], quote=False)}" for entry in items)
    lines.append(_TASK_CONSTRAINT_CLOSE)
    return "\n".join(lines)


def render_task_constraints_block(items: Sequence[TaskConstraint]) -> str | None:
    """Render the hidden ``<task_constraints>`` block, or ``None`` when empty.

    Empty input returns ``None`` rather than an empty block, so a conversation
    with no stated requirement adds nothing to the request.
    """
    normalized = normalize_task_constraints(list(items))
    if not normalized:
        return None
    while len(normalized) > 1:
        block = _render_block(normalized)
        if len(block) <= _TASK_CONSTRAINT_BLOCK_BUDGET:
            return block
        normalized = normalized[1:]
    return _render_block(normalized)[:_TASK_CONSTRAINT_BLOCK_BUDGET]


def build_task_constraint_message(block: str) -> HumanMessage:
    """Build this middleware's transient, request-only constraints message.

    Marked ``hide_from_ui`` (UI/export scrubbers drop it, and the replay harness
    excludes it from its input hash) and stamped with the reserved marker plus
    this producer's provenance, so later assemblies recognize it as their own
    and re-assembling a decorated request stays idempotent.
    """
    return HumanMessage(
        content=block,
        id=f"{_TASK_CONSTRAINT_ID_PREFIX}{now_iso()}",
        additional_kwargs={
            "hide_from_ui": True,
            _TASK_CONSTRAINT_MARKER: True,
            **provenance_kwargs(ContentKind.MIDDLEWARE_INJECTION, _TASK_CONSTRAINT_PRODUCER_KIND),
        },
    )


def is_task_constraint_message(message: object) -> bool:
    """Return whether *message* is this middleware's own transient message."""
    if not isinstance(message, HumanMessage):
        return False
    kwargs = getattr(message, "additional_kwargs", None) or {}
    if not kwargs.get(_TASK_CONSTRAINT_MARKER):
        return False
    if not str(getattr(message, "id", "") or "").startswith(_TASK_CONSTRAINT_ID_PREFIX):
        return False
    provenance = read_provenance(message)
    return provenance is not None and provenance.producer_kind == _TASK_CONSTRAINT_PRODUCER_KIND


class TaskConstraintMiddleware(AgentMiddleware[ThreadState]):
    """Capture explicit user requirements once and restate them every turn.

    The capture side writes a state channel; the injection side only ever
    decorates a request it is given, so the two hooks stay independent and each
    is testable on its own.
    """

    state_schema = ThreadState

    def _capture(self, state: ThreadState) -> dict | None:
        """Return a state update with newly detected requirements, or ``None``.

        Returning ``None`` when nothing is new keeps the channel untouched and
        avoids a checkpoint write on turns that stated no requirement.
        """
        messages = list(state.get("messages") or [])
        existing = state.get("task_constraints") or []
        found = detect_task_constraints(messages, existing=existing)
        if not found:
            return None
        return {"task_constraints": found}

    def _decorate(self, request: ModelRequest) -> ModelRequest:
        """Return *request* with exactly one constraints message, if any apply."""
        original = list(request.messages)
        stripped = [message for message in original if not is_task_constraint_message(message)]
        state = request.state
        items = state.get("task_constraints") if isinstance(state, Mapping) else None
        block = render_task_constraints_block(items or [])
        if block is None:
            if len(stripped) == len(original):
                return request
            return request.override(messages=stripped)
        messages = insert_after_leading_system_messages(stripped, [build_task_constraint_message(block)])
        return request.override(messages=messages)

    @override
    def before_agent(self, state: ThreadState, runtime: Runtime) -> dict | None:
        return self._capture(state)

    @override
    async def abefore_agent(self, state: ThreadState, runtime: Runtime) -> dict | None:
        return self._capture(state)

    @override
    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelCallResult:
        return handler(self._decorate(request))

    @override
    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelCallResult:
        return await handler(self._decorate(request))
