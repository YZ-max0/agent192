"""测试辅助：没有 DeerFlow 时注入 deerflow_extension_api 的最小契约实现。

有真实 API 时什么都不做，因此同一套测试既能在仓库里跑，也能在 DeerFlow venv 里跑。
"""
from __future__ import annotations

import sys
import types


def ensure_api() -> None:
    try:
        import deerflow_extension_api  # noqa: F401

        return
    except ModuleNotFoundError:
        pass

    from dataclasses import dataclass, field
    from typing import Any, Callable

    stub = types.ModuleType("deerflow_extension_api")

    @dataclass(frozen=True)
    class BrowserModule:
        module: str
        code: str
        public_fields: tuple = ()

    @dataclass(frozen=True)
    class BackendAction:
        name: str
        handler: Any

    @dataclass(frozen=True)
    class ActionContext:
        principal: Any = None
        settings: Any = field(default_factory=dict)

    @dataclass(frozen=True)
    class PluginContribution:
        namespace: str
        title: str
        description: str = ""
        enabled: bool = False
        fields: tuple = ()
        frontend: Any = None
        backend: tuple = ()
        api_version: int = 1
        tools: tuple = ()

    def extension(*, api: str, name: str | None = None) -> Callable:
        def decorate(func: Callable) -> Callable:
            return func

        return decorate

    stub.BrowserModule = BrowserModule
    stub.BackendAction = BackendAction
    stub.ActionContext = ActionContext
    stub.PluginContribution = PluginContribution
    stub.extension = extension
    stub.ExtensionRegistry = type("ExtensionRegistry", (), {})
    stub.ExtensionInstall = Callable[..., None]
    sys.modules["deerflow_extension_api"] = stub
