"""Per-user private knowledge base tools.

每个使用者拥有一个独立的 RAGFlow dataset（命名 `u-<user_id>`），
用于把对话中上传的材料沉淀为该用户私有的可检索知识。
"""

from .tools import knowledge_upload_tool

__all__ = ["knowledge_upload_tool"]
