import asyncio
import hashlib
import json
import logging
import os
import threading
from collections import OrderedDict

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

import deerflow.utils.llm_text as llm_text
from app.gateway.authz import _is_internal_caller, authorize_model_use, require_permission
from app.gateway.deps import get_config, get_current_user_from_request
from deerflow.config.app_config import AppConfig
from deerflow.config.suggestions_config import DEFAULT_MAX_SUGGESTIONS, MAX_SUGGESTIONS_LIMIT
from deerflow.utils.oneshot_llm import run_oneshot_llm
from deerflow.utils.thread_id import ThreadId

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["suggestions"])


class SuggestionMessage(BaseModel):
    role: str = Field(..., description="Message role: user|assistant")
    content: str = Field(..., description="Message content as plain text")


class SuggestionsRequest(BaseModel):
    messages: list[SuggestionMessage] = Field(..., description="Recent conversation messages")
    n: int = Field(default=DEFAULT_MAX_SUGGESTIONS, ge=1, le=MAX_SUGGESTIONS_LIMIT, description="Number of suggestions to generate")
    model_name: str | None = Field(default=None, description="Optional model override")


class SuggestionsResponse(BaseModel):
    suggestions: list[str] = Field(default_factory=list, description="Suggested follow-up questions")


class SuggestionsConfigResponse(BaseModel):
    enabled: bool = Field(..., description="Whether follow-up suggestions are enabled globally")
    max_suggestions: int = Field(..., ge=1, le=MAX_SUGGESTIONS_LIMIT, description="Maximum number of follow-up suggestions to generate")


_strip_markdown_code_fence = llm_text.strip_markdown_code_fence
_strip_think_blocks_outside_json_strings = llm_text.strip_think_blocks_outside_json_strings


def _parse_json_string_list(text: str) -> list[str] | None:
    candidate = _strip_think_blocks_outside_json_strings(text)
    candidate = _strip_markdown_code_fence(candidate)
    start = candidate.find("[")
    end = candidate.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return None
    candidate = candidate[start : end + 1]
    try:
        data = json.loads(candidate)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    out: list[str] = []
    for item in data:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if not s:
            continue
        out.append(s)
    return out


def _format_conversation(messages: list[SuggestionMessage]) -> str:
    parts: list[str] = []
    for m in messages:
        role = m.role.strip().lower()
        if role in ("user", "human"):
            parts.append(f"User: {m.content.strip()}")
        elif role in ("assistant", "ai"):
            parts.append(f"Assistant: {m.content.strip()}")
        else:
            parts.append(f"{m.role}: {m.content.strip()}")
    return "\n".join(parts).strip()


def _configured_max_suggestions(config: AppConfig) -> int:
    return getattr(config.suggestions, "max_suggestions", DEFAULT_MAX_SUGGESTIONS)


# ── 复用判据：同一段对话不重复烧模型 ────────────────────────────────────────
# ★ 本地补丁（suggestions-reuse-cache，上游同步后需重新应用；见 docs/local-patches.json）
# 前端每次打开 / 刷新一个会话都会调本端点，而它只带最近 6 条消息。后端此前对这个
# 会话尾巴没有任何判据（只有 enabled 与 messages 非空两个前置），于是「对话一个字
# 都没变」也照样烧一次模型调用——这是台账 #41 家族里唯一没有守卫的旁路 LLM 调用
# （另外两处 input_polish / projects/summaries 分别是用户主动点击、未启用的功能）。
#
# 为什么用内容指纹而不是「时间核对」：时间戳只能证明「什么时候算过」，证明不了
# 「内容没变」。同一秒内追加一条消息，时间核对会误判为可复用（返回过期建议）；
# 反过来内容没变却隔了很久，时间核对又会白重算一次。内容指纹两个方向都不会错，
# 且天然覆盖「对话被编辑」「历史被截断」这种情况。
#
# 为什么不设 TTL：建议是由这段对话推导出来的，对话没变就没有「过期」这回事。
# 体积靠有界 LRU 控住（只留最近用过的 N 个会话尾巴），不靠时间淘汰。
_SUGGESTIONS_CACHE_ENABLED = os.environ.get("DEER_FLOW_SUGGESTIONS_CACHE", "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)
_SUGGESTIONS_CACHE_MAX = 512
_suggestions_cache: OrderedDict[tuple[str, str], tuple[str, ...]] = OrderedDict()
_suggestions_cache_lock = threading.Lock()


def _conversation_fingerprint(
    messages: list[SuggestionMessage],
    n: int,
    model_name: str | None,
) -> str:
    """规格指纹：同样的对话 + 同样的条数要求 / 模型 ⇒ 输出可复用。

    只看 ``role`` 与 ``content``（都 strip + 小写化 role），不含消息 id / 时间戳，
    这样前端重建消息对象也不会误判成「对话变了」。
    """
    digest = hashlib.sha256()
    digest.update(f"n={n}\0model={model_name or ''}\0".encode())
    for message in messages:
        digest.update(f"{message.role.strip().lower()}\0{message.content.strip()}\0".encode())
    return digest.hexdigest()


def _cache_lookup(thread_id: str, fingerprint: str) -> tuple[str, ...] | None:
    """命中返回上次的建议；未命中返回 None。顺带把它提到 LRU 队首。"""
    if not _SUGGESTIONS_CACHE_ENABLED:
        return None
    key = (thread_id, fingerprint)
    with _suggestions_cache_lock:
        hit = _suggestions_cache.get(key)
        if hit is not None:
            _suggestions_cache.move_to_end(key)
        return hit


def _cache_store(thread_id: str, fingerprint: str, items: tuple[str, ...]) -> None:
    """只在**拿到非空结果**时写入：解析失败 / 模型报错返回的空列表不缓存，
    否则一次偶发失败会让这个会话尾巴永久返回空建议。"""
    if not _SUGGESTIONS_CACHE_ENABLED or not items:
        return
    key = (thread_id, fingerprint)
    with _suggestions_cache_lock:
        _suggestions_cache[key] = items
        _suggestions_cache.move_to_end(key)
        while len(_suggestions_cache) > _SUGGESTIONS_CACHE_MAX:
            _suggestions_cache.popitem(last=False)


def _reset_suggestions_cache() -> None:
    """清空复用缓存（测试用；进程内没有别的调用方需要它）。"""
    with _suggestions_cache_lock:
        _suggestions_cache.clear()


@router.get(
    "/suggestions/config",
    response_model=SuggestionsConfigResponse,
    summary="Get Suggestions Configuration",
    description="Returns the global configuration for follow-up suggestions.",
)
async def get_suggestions_config(
    config: AppConfig = Depends(get_config),
) -> SuggestionsConfigResponse:
    return SuggestionsConfigResponse(enabled=config.suggestions.enabled, max_suggestions=_configured_max_suggestions(config))


@router.post(
    "/threads/{thread_id}/suggestions",
    response_model=SuggestionsResponse,
    summary="Generate Follow-up Questions",
    description="Generate short follow-up questions a user might ask next, based on recent conversation context.",
)
@require_permission("threads", "read", owner_check=True)
async def generate_suggestions(
    thread_id: ThreadId,
    body: SuggestionsRequest,
    request: Request,
    config: AppConfig = Depends(get_config),
) -> SuggestionsResponse:
    if not config.suggestions.enabled:
        return SuggestionsResponse(suggestions=[])
    if not body.messages:
        return SuggestionsResponse(suggestions=[])

    n = min(body.n, _configured_max_suggestions(config))
    conversation = _format_conversation(body.messages)
    if not conversation:
        return SuggestionsResponse(suggestions=[])

    # Check the same effective model the factory will use, including its
    # default when the caller omits model_name. Keep permission failures out
    # of the best-effort LLM error handler below so a denial remains a 403.
    user = await get_current_user_from_request(request)
    await asyncio.to_thread(authorize_model_use, user, body.model_name, is_internal=_is_internal_caller(request, user), app_config=config)

    # 权限检查放在缓存命中之前：返回复用结果也不该绕过模型准入。
    fingerprint = _conversation_fingerprint(body.messages, n, body.model_name)
    cache_key_thread = str(thread_id)
    cached = _cache_lookup(cache_key_thread, fingerprint)
    if cached is not None:
        # INFO 而非 DEBUG：这一行就是「省下多少次模型调用」的计数来源。
        # 统计口径（实测 app 的 INFO 落文件，不进 journald）：
        #   grep -c "Suggestions reused from cache" logs/gateway.log
        # DEBUG 只到文件里翻半天还看不见，等于没有计量。
        logger.info(
            "Suggestions reused from cache (model call skipped): thread_id=%s n=%d items=%d",
            thread_id,
            n,
            len(cached),
        )
        return SuggestionsResponse(suggestions=list(cached))

    system_instruction = (
        "You are generating follow-up questions to help the user continue the conversation.\n"
        f"Based on the conversation below, produce EXACTLY {n} short questions the user might ask next.\n"
        "Requirements:\n"
        "- Questions must be relevant to the preceding conversation.\n"
        "- Questions must be written in the same language as the user.\n"
        "- Keep each question concise (ideally <= 20 words / <= 40 Chinese characters).\n"
        "- Do NOT include numbering, markdown, or any extra text.\n"
        "- Output MUST be a JSON array of strings only.\n"
    )
    user_content = f"Conversation Context:\n{conversation}\n\nGenerate {n} follow-up questions"

    try:
        raw = await run_oneshot_llm(
            system_instruction=system_instruction,
            user_content=user_content,
            run_name="suggest_agent",
            app_config=config,
            model_name=body.model_name,
            thread_id=thread_id,
        )
        suggestions = _parse_json_string_list(raw) or []
        cleaned = [s.replace("\n", " ").strip() for s in suggestions if s.strip()]
        cleaned = cleaned[:n]
        _cache_store(cache_key_thread, fingerprint, tuple(cleaned))
        return SuggestionsResponse(suggestions=cleaned)
    except Exception as exc:
        logger.exception("Failed to generate suggestions: thread_id=%s err=%s", thread_id, exc)
        return SuggestionsResponse(suggestions=[])
