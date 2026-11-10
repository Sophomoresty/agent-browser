from __future__ import annotations

import subprocess
import time
from typing import Any

from . import cdp
from . import proxy as proxy_state
from .bridge_chrome import (
    NODE_SHIM,
    _launch_chrome_posix,
    _load_unpacked_via_cdp,
    _terminate_stale_chrome_posix,
    _terminate_stale_managed_chrome,
    _turnstile_patch_windows_path,
    chrome_launch_diagnostics,
    extra_extension_paths,
    pid_alive,
    posix_chrome_args,
    posix_spawn_chrome,
    start_shim,
)
from .bridge_extension import (
    _windows_extension_dir,
    extension_port_unhealthy,
    set_extension_health,
)
from .bridge_paths import (
    IS_DARWIN,
    _chrome_arg_escape,
    _is_drive_path,
    _windows_loadable_pair,
    _wsl_access_path,
    _wsl_to_windows_path,
    find_chrome_binary,
    windows_to_wsl_path,
)
from .config import CHROME_BINARY_ROOT, CHROME_PORT, CHROME_PROFILE, MAX_OWNED_TABS, STATE_DIR
from .state import write_bridge_state
from .visibility import chrome_visibility_state
from .windows_ps import run_pwsh

def launch_chrome(
    port: int = CHROME_PORT, *, force_restart: bool = False, visible: bool = False, stealth: bool = False
) -> dict[str, Any]:
    chrome = find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "managed chrome binary not found", "searched": str(CHROME_BINARY_ROOT)}
    if IS_DARWIN:
        return _launch_chrome_posix(chrome, port, force_restart=force_restart, visible=visible, stealth=stealth)
    chrome_win = _wsl_to_windows_path(chrome)
    profile_win = _wsl_to_windows_path(CHROME_PROFILE)
    if not chrome_win or not profile_win:
        return {
            "ok": False,
            "error": "managed Chrome paths must be Windows-loadable /mnt/<drive> paths",
            "chrome_binary": str(chrome),
            "profile": str(CHROME_PROFILE),
        }
    profile_wsl = _wsl_access_path(CHROME_PROFILE)
    if not profile_wsl:
        return {
            "ok": False,
            "error": "managed Chrome profile path is not WSL-accessible",
            "profile": str(CHROME_PROFILE),
        }
    profile_wsl.mkdir(parents=True, exist_ok=True)
    extension = _windows_extension_dir()
    if not extension.get("ok"):
        return {
            "ok": False,
            "error": "managed extension is not Windows-loadable",
            "chrome_binary": chrome_win,
            "profile": profile_win,
            "extension": extension,
        }
    args = [
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_win}",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        "--window-size=1920,1080"]
    if stealth:
        args.extend(
            [
                "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter",
                "--disable-component-update",
                "--disable-background-networking"]
        )
    if not visible:
        args.append("--window-position=-32000,-32000")
    else:
        args.append("--window-position=100,100")
    configured_proxy = proxy_state.get_proxy()
    if configured_proxy:
        args.append(f"--proxy-server={configured_proxy}")
        args.append("--proxy-bypass-list=127.0.0.1;localhost;*.local")
    ext_paths = [extension["windows_path"]]
    turnstile_win = _turnstile_patch_windows_path()
    if turnstile_win and turnstile_win not in ext_paths:
        ext_paths.append(turnstile_win)
    args.append(f"--load-extension={','.join(ext_paths)}")
    if turnstile_win:
        extension = {**extension, "turnstile_patch": turnstile_win}

    args.append("about:blank")
    terminated = (
        _terminate_stale_managed_chrome(port) if force_restart else {"ok": True, "terminated": 0, "skipped": True}
    )
    args_literal = ",".join(_ps_quote(a) for a in args)
    window_style = "Normal" if visible else "Minimized"
    ps = f"Start-Process -FilePath {_ps_quote(chrome_win)} -ArgumentList {args_literal} -WindowStyle {window_style}"
    proc = run_pwsh(ps, timeout=20)
    if not proc.get("ok") or proc.get("returncode", 0) not in (0, None):
        return {
            "ok": False,
            "error": "failed to start Windows Chrome via win-tool pwsh",
            "details": proc,
            "chrome_binary": chrome_win,
            "profile": profile_win,
            "extension": extension,
            "terminated": terminated,
        }
    info = cdp.wait_version(port, timeout=12)
    return {
        "ok": bool(info),
        "chrome_binary": chrome_win,
        "profile": profile_win,
        "extension": extension,
        "port": port,
        "version": info,
        "launch_args": args,
        "stealth": {"requested": stealth, "engine": "chromium-launch-flags"},
        "terminated": terminated,
    }


def ensure_bridge(
    port: int,
    chrome_port: int = CHROME_PORT,
    *,
    force_restart: bool = False,
    visible: bool = False,
    stealth: bool = False,
) -> dict[str, Any]:
    from .state import read_bridge_state as _read_state
    stored_visible = _read_state().get("user_visible")
    # Explicit visible=True (chrome-show / --visible) wins. Otherwise Darwin
    # stays in the background unless the user previously opted in.
    if visible:
        pass
    elif stored_visible is True:
        visible = True
    else:
        visible = False
    info = cdp.version(port)
    chrome_info = cdp.version(chrome_port)
    extension = _windows_extension_dir()

    def state_payload(*, launched: Any = None, shim: Any = None, tab: Any = None) -> dict[str, Any]:
        browser_url = f"http://127.0.0.1:{port}"
        ws_endpoint = (info or {}).get("webSocketDebuggerUrl")
        chrome_payload = launched or {"ok": bool(chrome_info), "port": chrome_port, "version": chrome_info}
        chrome_nested = (
            dict(chrome_payload)
            if isinstance(chrome_payload, dict)
            else {"ok": bool(chrome_info), "value": chrome_payload}
        )
        chrome_nested["cdp_http"] = {
            "ok": bool(info),
            "port": port,
            "browser_url": browser_url,
            "ws_endpoint": ws_endpoint,
            "target_port": chrome_port,
        }
        chrome_nested["devtools"] = {
            "ok": bool(chrome_info),
            "port": chrome_port,
            "browser_url": f"http://127.0.0.1:{chrome_port}",
            "ws_endpoint": (chrome_info or {}).get("webSocketDebuggerUrl"),
        }
        state = {
            "ok": bool(info),
            "browser_url": browser_url,
            "ws_endpoint": ws_endpoint,
            "launched": bool(launched),
            "chrome": chrome_nested,
            "extension": extension,
            "stealth": {
                "requested": stealth,
                "active": bool(stealth and ((launched or {}).get("ok") or chrome_info)),
                "engine": "chromium-launch-flags",
            },
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if shim is not None:
            state["cdp_http"] = shim
        if tab is not None and tab.get("ok"):
            state["bootstrap_tab"] = tab
        return state

    launch_now = chrome_launch_diagnostics(chrome_port) if (info and chrome_info) else {}
    cmdline = str(launch_now.get("commandLine") or "")
    wanted_proxy = proxy_state.get_proxy()
    stale_proxy = bool(cmdline) and (
        "18701" in cmdline or (wanted_proxy and f"--proxy-server={wanted_proxy}" not in cmdline)
    )
    if stale_proxy:
        force_restart = True
    if extension_port_unhealthy(chrome_port):
        force_restart = True
    if info and not force_restart:
        state = state_payload()
        if visible:
            if not launch_now.get("visibleMode", True):
                state["show"] = set_chrome_visible(chrome_port, visible=True)
            state["hide"] = {"ok": True, "skipped": True, "reason": "visible requested"}
        else:
            state["hide"] = hide_managed_chrome_if_needed(chrome_port)
        write_bridge_state(state)
        _persist_user_visible(visible)
        return state
    launched = None
    if force_restart or not chrome_info:
        launched = launch_chrome(chrome_port, force_restart=force_restart, visible=visible, stealth=stealth)
        if not launched.get("ok"):
            return launched
        chrome_info = cdp.version(chrome_port)
    shim = start_shim(port, chrome_port)
    info = cdp.version(port)
    tabs_now = cdp.tabs(port)
    _prune_startup_tabs(port, tabs_now)
    tab = cdp.new_tab(port, "about:blank") if info and not tabs_now else {"ok": False}
    state = state_payload(launched=launched, shim=shim, tab=tab)
    state["hide"] = (
        {"ok": True, "skipped": True, "reason": "visible requested"}
        if visible
        else hide_managed_chrome_if_needed(chrome_port)
    )
    write_bridge_state(state)
    _persist_user_visible(visible)
    return state


def _persist_user_visible(visible: bool) -> None:
    from .state import read_bridge_state, write_bridge_state as _write_visible

    persisted = read_bridge_state()
    persisted["user_visible"] = bool(visible)
    _write_visible(persisted)


def _prune_startup_tabs(port: int, tabs_now: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from .target_lifecycle import prune_owned_tabs

    result = prune_owned_tabs(port, max_owned=MAX_OWNED_TABS)
    tabs = tabs_now if tabs_now is not None else cdp.tabs(port)
    blanks = [
        tab
        for tab in tabs
        if tab.get("type") == "page" and str(tab.get("url") or "") in {"about:blank", "chrome://newtab/"}
    ]
    result["unownedBlankCount"] = len(blanks)
    result["closedUnownedBlank"] = []
    return result


def chrome_should_stay_hidden(port: int = CHROME_PORT) -> bool:
    from .state import read_bridge_state
    state = read_bridge_state()
    if state.get("user_visible", False):
        return False
    if IS_DARWIN:
        return True
    launch = chrome_launch_diagnostics(port)
    return bool(launch.get("ok") and not launch.get("visibleMode"))


def hide_managed_chrome_if_needed(port: int = CHROME_PORT) -> dict[str, Any]:
    if not chrome_should_stay_hidden(port):
        return {"ok": True, "skipped": True, "reason": "visible mode or chrome unavailable"}
    return set_chrome_visible(port, visible=False)

def set_chrome_visible(port: int = CHROME_PORT, *, visible: bool) -> dict[str, Any]:
    return chrome_visibility_state(port=port, visible=visible)


def chrome_is_user_visible() -> bool:
    from .state import read_bridge_state

    return bool(read_bridge_state().get("user_visible"))
