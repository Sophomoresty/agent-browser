"""Agent facade: go/look/do/eval/fetch/wait/hook/capture.

This module is a thin re-export aggregator; each command lives in its own
facade_*.py to stay within the single-file size budget. Import from here for the
stable public surface (and for tests that monkeypatch the command modules).
"""

from __future__ import annotations

from agent_browser.facade_common import _IDLE_PROBE_JS, _execute_wait, _network_idle, cmd_wait
from agent_browser.facade_do import _cmd_do_batch, _execute_do, cmd_do
from agent_browser.facade_eval import (
    _clarify_eval_error,
    _exc_text,
    _has_top_level_semicolon,
    _looks_like_statements,
    cmd_eval,
)
from agent_browser.facade_go import cmd_go
from agent_browser.facade_look import cmd_look
from agent_browser.facade_net import cmd_capture, cmd_fetch, cmd_hook

__all__ = [
    "cmd_go",
    "cmd_look",
    "cmd_do",
    "cmd_eval",
    "cmd_fetch",
    "cmd_wait",
    "cmd_hook",
    "cmd_capture",
    "_execute_do",
    "_cmd_do_batch",
    "_execute_wait",
    "_network_idle",
    "_IDLE_PROBE_JS",
    "_looks_like_statements",
    "_has_top_level_semicolon",
    "_exc_text",
    "_clarify_eval_error",
]
