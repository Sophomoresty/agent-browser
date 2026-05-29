"""Unix sysexits-style exit codes for agent-friendly error classification."""

from __future__ import annotations

EX_OK = 0
EX_USAGE = 64
EX_DATAERR = 65
EX_NOINPUT = 66
EX_UNAVAILABLE = 69
EX_TEMPFAIL = 75
EX_NOPERM = 77
EX_CONFIG = 78

_DESCRIPTIONS = {
    EX_OK: "success",
    EX_USAGE: "command usage error",
    EX_DATAERR: "input data error",
    EX_NOINPUT: "no input or empty result",
    EX_UNAVAILABLE: "service unavailable (bridge/chrome/jsh not reachable)",
    EX_TEMPFAIL: "temporary failure (timeout, network, rate limit)",
    EX_NOPERM: "authentication required (need cookie-sync or login)",
    EX_CONFIG: "configuration error",
}


def describe(code: int) -> str:
    return _DESCRIPTIONS.get(code, f"unknown exit code {code}")


def exit_for_http(status: int) -> int:
    if 200 <= status < 400:
        return EX_OK
    if status == 401 or status == 403:
        return EX_NOPERM
    if status == 429:
        return EX_TEMPFAIL
    if status == 404:
        return EX_NOINPUT
    if status >= 500:
        return EX_TEMPFAIL
    return EX_DATAERR


def exit_for_exception(exc: Exception) -> int:
    name = type(exc).__name__.lower()
    if "timeout" in name or "timedout" in name:
        return EX_TEMPFAIL
    if "connection" in name or "refused" in name:
        return EX_UNAVAILABLE
    if "permission" in name or "auth" in name:
        return EX_NOPERM
    return EX_TEMPFAIL
