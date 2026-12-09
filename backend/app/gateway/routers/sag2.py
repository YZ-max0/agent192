"""SAG2 本地语料库的只读信息面。

前端「知识库」入口需要知道 SAG 下有哪些库、每个库有多少文件。语料目录的权威来源是
extensions_config.json 里 sag2 MCP server 的 SAG2_CORPUS（与 MCP server 同一份配置），
这里只读它，不另立一处路径常量，避免两边漂移。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends

from app.gateway.deps import get_current_user_from_request

router = APIRouter(prefix="/api/sag2", tags=["sag2"])

TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".mdx"}
DEFAULT_LIBRARY = "default"


def _sag2_corpus() -> tuple[Path | None, str]:
    """返回 (语料目录, 错误说明)；目录不可用时第一个元素为 None。"""
    from deerflow.config.extensions_config import ExtensionsConfig

    try:
        config = ExtensionsConfig.from_file()
    except Exception as exc:  # noqa: BLE001
        return None, f"extensions_config 读取失败：{type(exc).__name__}"
    server = config.mcp_servers.get("sag2")
    if server is None:
        return None, "未配置 sag2 MCP server"
    corpus = ((server.env or {}).get("SAG2_CORPUS") or "").strip()
    if not corpus:
        return None, "sag2 未设置 SAG2_CORPUS"
    path = Path(corpus)
    if not path.is_dir():
        return None, f"语料目录不存在：{corpus}"
    return path, ""


@router.get("/libraries")
async def list_libraries(_user=Depends(get_current_user_from_request)) -> dict:
    """列出 SAG 语料库下的知识库（子目录）及文件数。

    根目录下的散装文件归入 default 库；空库不返回，以免界面出现点开没内容的条目。
    """
    corpus, error = _sag2_corpus()
    if corpus is None:
        return {"libraries": [], "library_count": 0, "total_files": 0, "error": error}

    counts: dict[str, int] = {}
    for path in corpus.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        relative = path.relative_to(corpus).as_posix()
        library = relative.split("/", 1)[0] if "/" in relative else DEFAULT_LIBRARY
        counts[library] = counts.get(library, 0) + 1

    libraries = [
        {"name": name, "files": files}
        for name, files in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return {
        "corpus": str(corpus),
        "libraries": libraries,
        "library_count": len(libraries),
        "total_files": sum(counts.values()),
        "default_library": DEFAULT_LIBRARY,
    }
