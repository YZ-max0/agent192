"""agent-browser tools — browser automation through vercel-labs/agent-browser.

Unlike the bundled ``browser_automation`` group (a long-lived Playwright session
living inside the gateway), this wraps the external ``agent-browser`` CLI: a
native Rust binary talking direct CDP, with refs produced by ``snapshot -i`` and
compact text output that stays cheap in context.

Design notes
------------
* Binary path comes from ``$AGENT_BROWSER_BIN`` so the gateway can point it at any
  install; the default is the global npm prefix used by the ``pc`` account that
  runs the service.
* Sessions are namespaced per ``thread_id``: two conversations never share a
  browser, and ``close`` only tears down its own session.
* No SSRF screening on purpose — the operator opted in to public *and* private
  targets (DeerFlow's bash tool already reaches the same hosts). Do not copy this
  relaxed policy into a multi-tenant deployment without re-adding a URL guard.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from langchain.tools import InjectedToolCallId, tool
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from deerflow.tools.types import Runtime

logger = logging.getLogger(__name__)

_AB_BIN = os.environ.get("AGENT_BROWSER_BIN", "/home/pc/.local/node22/bin/agent-browser")
_WORKDIR = os.environ.get("AGENT_BROWSER_WORKDIR", "/home/pc/deer-flow")
_SHOTS_DIR = Path(os.environ.get("AGENT_BROWSER_SHOTS_DIR", "/home/pc/deer-flow/.agent-browser-shots"))
_DEFAULT_TIMEOUT = 90
_MAX_OUTPUT_CHARS = 8000

# Actions that need a browser session already open (they act on current page).
_NEEDS_SESSION = {"snapshot", "click", "fill", "press", "get_text", "screenshot", "eval"}


def _tool_message(content: str, tool_call_id: str) -> Command:
    return Command(update={"messages": [ToolMessage(content, tool_call_id=tool_call_id)]})


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… [truncated {len(text) - limit} chars]"


def _session_name(runtime: Runtime) -> str:
    """One browser session per conversation thread."""
    thread_id = None
    if runtime.context:
        thread_id = runtime.context.get("thread_id")
    if not thread_id:
        return "deerflow-default"
    return f"df{str(thread_id)[:16]}".replace("-", "").replace("_", "")


def _norm_ref(ref: str | None) -> str | None:
    if not ref:
        return None
    cleaned = ref.strip().lstrip("@")
    return f"@{cleaned}" if cleaned else None


def _run_cli(args: list[str], timeout: int = _DEFAULT_TIMEOUT) -> tuple[int, str]:
    """Run the agent-browser CLI synchronously. Returns (exit_code, combined_output)."""
    env = dict(os.environ)
    bin_dir = str(Path(_AB_BIN).parent)
    env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.setdefault("HOME", "/home/pc")
    try:
        proc = subprocess.run(
            [_AB_BIN, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            cwd=_WORKDIR,
        )
    except subprocess.TimeoutExpired:
        return 124, f"Error: agent-browser '{args[0]}' timed out after {timeout}s"
    except FileNotFoundError:
        return 127, f"Error: agent-browser binary not found at {_AB_BIN}"
    except Exception as exc:  # noqa: BLE001 - surface any spawn failure to the model
        return 1, f"Error: failed to run agent-browser: {exc}"
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode, output


def _screenshot_path(session: str, action: str) -> Path:
    _SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    return _SHOTS_DIR / f"{session}-{action}-{stamp}.png"


def _build_command(
    action: str,
    *,
    url: str | None,
    ref: str | None,
    text: str | None,
    key: str | None,
    script: str | None,
    session: str,
) -> tuple[list[str] | None, str | None, int]:
    """Map an action to CLI argv. Returns (argv, error_message, timeout)."""
    if action == "open":
        if not url:
            return None, "Error: action 'open' requires the `url` argument.", _DEFAULT_TIMEOUT
        return ["open", url], None, 120

    if action == "snapshot":
        return ["snapshot", "-i"], None, _DEFAULT_TIMEOUT

    if action == "click":
        target = _norm_ref(ref) or (text or "").strip() or None
        if not target:
            return None, "Error: action 'click' requires `ref` (e.g. e3 from the snapshot).", _DEFAULT_TIMEOUT
        return ["click", target], None, _DEFAULT_TIMEOUT

    if action == "fill":
        target = _norm_ref(ref)
        if not target or text is None:
            return None, "Error: action 'fill' requires both `ref` and `text`.", _DEFAULT_TIMEOUT
        return ["fill", target, text], None, _DEFAULT_TIMEOUT

    if action == "press":
        if not key:
            return None, "Error: action 'press' requires `key` (e.g. Enter, Tab, Control+a).", _DEFAULT_TIMEOUT
        return ["press", key], None, _DEFAULT_TIMEOUT

    if action == "get_text":
        target = _norm_ref(ref)
        if not target:
            return None, "Error: action 'get_text' requires `ref`.", _DEFAULT_TIMEOUT
        return ["get", "text", target], None, _DEFAULT_TIMEOUT

    if action == "eval":
        if not script:
            return None, "Error: action 'eval' requires `script`.", _DEFAULT_TIMEOUT
        return ["eval", script], None, _DEFAULT_TIMEOUT

    if action == "read":
        if not url:
            return None, "Error: action 'read' requires `url`.", _DEFAULT_TIMEOUT
        return ["read", url], None, 120

    if action == "close":
        return ["close"], None, 30

    return None, (
        f"Error: unknown action '{action}'. Supported: open, snapshot, click, fill, "
        "press, get_text, screenshot, read, eval, close."
    ), _DEFAULT_TIMEOUT


@tool("agent_browser", parse_docstring=True)
async def agent_browser_tool(
    runtime: Runtime,
    action: str,
    tool_call_id: Annotated[str, InjectedToolCallId],
    url: str | None = None,
    ref: str | None = None,
    text: str | None = None,
    key: str | None = None,
    script: str | None = None,
) -> Command:
    """Drive a real headless browser through the agent-browser CLI.

    The loop is open → snapshot → act: call ``open`` with a URL, read the
    interactive elements from the result, then ``click``/``fill``/``press`` using
    the returned refs (``e1``, ``e2`` … — the leading ``@`` is optional). Take a
    fresh ``snapshot`` whenever the page changes on its own. The browser session
    is per-conversation and stays alive between calls until you ``close`` it.

    Prefer this over plain fetching when the page needs JavaScript, a multi-step
    flow, form input, or a login. It reaches public and private hosts alike.

    Args:
        action: One of open, snapshot, click, fill, press, get_text, screenshot,
            read, eval, close.
        url: Target URL for ``open`` / ``read``. Scheme is optional (https assumed).
        ref: Element ref from the latest snapshot, e.g. ``e3`` or ``@e3``.
            Required for click, fill, get_text.
        text: Text to type for ``fill``.
        key: Key or combo for ``press``, e.g. ``Enter`` or ``Control+a``.
        script: JavaScript expression for ``eval``.
    """
    session = _session_name(runtime)
    action = (action or "").strip().lower()

    if action == "screenshot":
        out_path = _screenshot_path(session, "shot")
        code, output = await asyncio.to_thread(
            _run_cli, ["--session", session, "screenshot", str(out_path)]
        )
        if code == 0:
            body = f"Screenshot saved: {out_path}\n{output}".strip()
        else:
            body = output or f"Error: screenshot failed (exit {code})"
        return _tool_message(_truncate(body), tool_call_id)

    argv, error, timeout = _build_command(
        action, url=url, ref=ref, text=text, key=key, script=script, session=session
    )
    if error:
        return _tool_message(error, tool_call_id)
    assert argv is not None

    code, output = await asyncio.to_thread(_run_cli, ["--session", session, *argv], timeout)

    if code == 0:
        header = f"agent-browser {action} ok (session {session})"
        body = f"{header}\n{output}".strip() if output else header
        if action == "open":
            body += (
                "\n\nNext: call agent_browser with action=snapshot to list interactive "
                "elements, then click/fill using those refs."
            )
        return _tool_message(_truncate(body), tool_call_id)

    detail = output or f"(no output, exit {code})"
    return _tool_message(
        _truncate(f"agent-browser {action} failed (exit {code}):\n{detail}"), tool_call_id
    )
