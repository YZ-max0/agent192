"""把用户上传的材料写入该用户自己的私有 RAGFlow 知识库。

设计约束（2026-10-28 与用户确认）：
- 隔离强度 A：单 RAGFlow 账号 + 每用户一个 dataset（`u-<user_id>`），靠 dataset 边界隔离。
- 触发方式 B：仅在用户明确要求「记住 / 存起来」时调用，不自动入库。

凭据来源复用 `knowledge_search` 工具配置（base_url / api_key），
不额外维护第二份 RAGFlow 凭据；user_id 由 runtime 上下文解析，
不依赖 sandbox 环境变量（`*KEY*` 会被 env-policy 清洗）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from deerflow.community.provider_credentials import resolve_api_key
from deerflow.config import get_app_config
from deerflow.config.paths import get_paths
from deerflow.runtime.user_context import resolve_runtime_user_id
from deerflow.sandbox.tools import resolve_and_validate_user_data_path
from deerflow.tools.types import Runtime

logger = logging.getLogger(__name__)

_KB_CONFIG_PARTS = ("integrations", "knowledge.json")
_HTTP_TIMEOUT = 180
_MAX_UPLOAD_BYTES = 100 * 1024 * 1024
_DEFAULT_CHUNK_METHOD = "naive"


class PrivateKBError(RuntimeError):
    """可直接展示给用户的失败原因。"""


def _ragflow_settings() -> tuple[str, str]:
    """复用 knowledge_search 的 base_url / api_key，避免维护第二套凭据。"""
    config = get_app_config()
    tool_config = config.get_tool_config("knowledge_search")
    if tool_config is None:
        raise PrivateKBError("私有知识库未启用：部署配置里没有 knowledge_search 工具。")

    base_url = getattr(tool_config, "base_url", None)
    # SecretStr 解包与空白归一化只有 provider_credentials 一个所有者；
    # 本模块不再复述该规则（见 tests/test_provider_credentials_single_owner.py）。
    api_key = resolve_api_key(getattr(tool_config, "api_key", None))
    if not base_url or not api_key:
        raise PrivateKBError("私有知识库缺少 RAGFlow 连接配置（base_url / api_key 为空）。")
    return str(base_url).rstrip("/"), str(api_key)


def _dataset_name_for(user_id: str) -> str:
    """dataset 命名规则：u-<user_id>，非安全字符折叠为短横线。"""
    safe = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in user_id)
    safe = safe.strip("-") or "unknown"
    return f"u-{safe}"


def _kb_state_path(user_id: str) -> Path:
    return Path(get_paths().user_dir(user_id)).joinpath(*_KB_CONFIG_PARTS)


def _read_dataset_id(user_id: str, dataset_name: str) -> str | None:
    path = _kb_state_path(user_id)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("私有知识库状态文件损坏，将重新解析: %s", path)
        return None
    if payload.get("dataset_name") != dataset_name:
        return None
    dataset_id = payload.get("dataset_id")
    return dataset_id if isinstance(dataset_id, str) and dataset_id else None


def _write_dataset_id(user_id: str, dataset_name: str, dataset_id: str) -> None:
    path = _kb_state_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"dataset_name": dataset_name, "dataset_id": dataset_id}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _request(
    base_url: str,
    api_key: str,
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    multipart: tuple[str, bytes, str] | None = None,
) -> dict[str, Any]:
    """同步 HTTP 调用，失败时抛 PrivateKBError（内容对用户可读）。"""
    url = f"{base_url}/api/v1{path}"
    headers = {"Authorization": f"Bearer {api_key}"}
    data: bytes | None = None

    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif multipart is not None:
        filename, content, content_type = multipart
        boundary = f"----deerflow{uuid.uuid4().hex}"
        data = b"".join(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(),
                f"Content-Type: {content_type}\r\n\r\n".encode(),
                content,
                f"\r\n--{boundary}--\r\n".encode(),
            ]
        )
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise PrivateKBError(f"知识库服务返回 HTTP {exc.code}：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PrivateKBError(f"连接知识库服务失败：{exc}") from exc

    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise PrivateKBError(f"知识库返回了无法解析的内容：{raw[:200]}") from exc

    if payload.get("code") not in (0, None):
        raise PrivateKBError(f"知识库操作失败：{payload.get('message') or payload}")
    return payload


def _ensure_dataset(base_url: str, api_key: str, user_id: str) -> tuple[str, bool]:
    """确保该用户的私有库存在，返回 (dataset_id, 是否新建)。"""
    dataset_name = _dataset_name_for(user_id)

    cached = _read_dataset_id(user_id, dataset_name)
    if cached:
        return cached, False

    listing = _request(base_url, api_key, "GET", "/datasets?page=1&page_size=200")
    for dataset in listing.get("data") or []:
        if dataset.get("name") == dataset_name:
            dataset_id = str(dataset["id"])
            _write_dataset_id(user_id, dataset_name, dataset_id)
            return dataset_id, False

    created = _request(
        base_url,
        api_key,
        "POST",
        "/datasets",
        json_body={"name": dataset_name, "chunk_method": _DEFAULT_CHUNK_METHOD},
    )
    dataset_id = str((created.get("data") or {})["id"])
    _write_dataset_id(user_id, dataset_name, dataset_id)
    return dataset_id, True


def _delete_same_name_documents(base_url: str, api_key: str, dataset_id: str, filename: str) -> int:
    """删掉同名旧文档，保证重复上传同一份材料不会产生重复条目。"""
    listing = _request(
        base_url, api_key, "GET", f"/datasets/{dataset_id}/documents?page=1&page_size=200"
    )
    docs = (listing.get("data") or {}).get("docs") or []
    stale = [str(doc["id"]) for doc in docs if doc.get("name") == filename]
    if not stale:
        return 0
    _request(
        base_url,
        api_key,
        "DELETE",
        f"/datasets/{dataset_id}/documents",
        json_body={"ids": stale},
    )
    return len(stale)


def _upload_sync(file_path: str, user_id: str, thread_data: Any) -> str:
    base_url, api_key = _ragflow_settings()

    resolved = resolve_and_validate_user_data_path(file_path, thread_data)
    path = Path(resolved)
    if not path.is_file():
        raise PrivateKBError(f"找不到要记住的文件：{file_path}")

    size = path.stat().st_size
    if size == 0:
        raise PrivateKBError(f"文件是空的，无法入知识库：{path.name}")
    if size > _MAX_UPLOAD_BYTES:
        raise PrivateKBError(
            f"文件 {path.name} 有 {size // (1024 * 1024)} MB，超过 {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB 上限。"
        )

    dataset_id, created = _ensure_dataset(base_url, api_key, user_id)
    replaced = _delete_same_name_documents(base_url, api_key, dataset_id, path.name)

    content = path.read_bytes()
    uploaded = _request(
        base_url,
        api_key,
        "POST",
        f"/datasets/{dataset_id}/documents",
        multipart=(path.name, content, "application/octet-stream"),
    )
    documents = uploaded.get("data") or []
    if not documents:
        raise PrivateKBError("知识库未返回新增文档信息，入库失败。")
    document_id = str(documents[0]["id"])

    _request(
        base_url,
        api_key,
        "POST",
        f"/datasets/{dataset_id}/chunks",
        json_body={"document_ids": [document_id]},
    )

    notes = [f"已把「{path.name}」写入你的私有知识库"]
    if created:
        notes.append("（本次首次创建了你的专属库）")
    if replaced:
        notes.append(f"（覆盖了 {replaced} 份同名旧版本）")
    notes.append("，正在后台做索引，稍后我就能检索到它。")
    logger.info(
        "private_kb upload ok user=%s dataset=%s doc=%s bytes=%s", user_id, dataset_id, document_id, size
    )
    return "".join(notes)


async def _knowledge_upload_entrypoint(file_path: str, runtime: Runtime) -> str:
    """Save one file the user uploaded into that user's own private knowledge base.

    Use this only after the user explicitly asks to remember / keep / store the
    material. Accepts a sandbox path such as /mnt/user-data/uploads/xxx.pdf.
    The file lands in a per-user dataset and becomes searchable by
    knowledge_search afterwards.

    Args:
        file_path: Sandbox path of the uploaded file, e.g. /mnt/user-data/uploads/report.pdf
    """
    user_id = resolve_runtime_user_id(runtime)
    thread_data = None
    try:
        thread_data = runtime.state.get("thread_data") if runtime.state else None
    except Exception:  # noqa: BLE001 - state 结构异常时回落到下面的显式报错
        thread_data = None

    if thread_data is None:
        raise PrivateKBError("当前会话缺少用户数据目录上下文，无法定位上传文件。")

    return await asyncio.to_thread(_upload_sync, file_path, user_id, thread_data)


knowledge_upload_tool = StructuredTool.from_function(
    coroutine=_knowledge_upload_entrypoint,
    name="knowledge_upload",
    description=(
        "Save one uploaded file into the current user's OWN private knowledge base so it can be "
        "retrieved later by knowledge_search. Call this only when the user explicitly asks to "
        "remember / keep / store the material (记住、存起来、归档). Never call it unprompted. "
        "Pass the sandbox path the user's upload is mounted at, e.g. /mnt/user-data/uploads/report.pdf. "
        "This writes to a per-user dataset; it never touches other users' knowledge. "
        "Pass the file the user actually uploaded: do NOT unpack it, convert it to Markdown, or "
        "extract its text first. Word/PDF/Excel are parsed natively and keep their original "
        "filename. If an upload is rejected as an unsupported type, check the extension first — a "
        "file with no extension (e.g. '.bin') is the usual cause, not an unsupported format."
    ),
    parse_docstring=True,
)
