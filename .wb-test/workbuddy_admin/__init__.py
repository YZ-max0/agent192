"""在 DeerFlow 界面里维护 WorkBuddy 反代的 API Key。

安装：pip install -e . 并在 config.yaml 的 plugins: 里加一条
    - name: workbuddy-admin
      use: workbuddy_admin:install
      config:
        configPath: /home/pc/deer-flow/workbuddy-proxy/conf/config.json
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from deerflow_extension_api import ExtensionInstall, ExtensionRegistry, extension

from workbuddy_admin.plugin import build_contribution

__all__ = ["install"]


@extension(api="0.2.0", name="workbuddy-admin")
def install(registry: ExtensionRegistry, config: Mapping[str, Any]) -> None:
    registry.plugin(build_contribution(config))


_entry_point: ExtensionInstall = install
