"""知识沉淀（kgov）DeerFlow 扩展：在 DeerFlow 侧边栏嵌入「知识沉淀」控制台页面。

安装（DeerFlow 主机）：把本目录所在目录加入 DeerFlow venv 的 .pth，
并在 config.yaml 的 plugins: 里加一条：
    - name: kgov-console
      use: kgov_console:install
      config:
        apiBase: http://192.168.0.26:8780
        apiToken: <KGO_API_TOKEN>
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from deerflow_extension_api import ExtensionInstall, ExtensionRegistry, extension

from kgov_console.plugin import build_contribution

__all__ = ["install"]


@extension(api="0.2.0", name="kgov-console")
def install(registry: ExtensionRegistry, config: Mapping[str, Any]) -> None:
    registry.plugin(build_contribution(config))


_entry_point: ExtensionInstall = install
