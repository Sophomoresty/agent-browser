from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from . import cdp
from . import proxy as proxy_state
from .bridge_extension import _sync_extension_dir, set_extension_health
from .bridge_paths import (
    IS_DARWIN,
    _wsl_access_path,
    _wsl_to_windows_path,
)
from .config import CDP_HTTP_PID_FILE, CDP_HTTP_SCRIPT, CHROME_PORT, CHROME_PROFILE, STATE_DIR
from .windows_ps import run_pwsh

NODE_SHIM = r"""
const http = require('http');
const net = require('net');
const { URL } = require('url');
const listenPort = Number(process.env.CDP_HTTP_PORT || 19222);
const targetPort = Number(process.env.CDP_TARGET_PORT || 19221);
function proxyHttp(req, res) {
  const opts = {hostname:'127.0.0.1', port:targetPort, path:req.url, method:req.method, headers:req.headers};
  const pr = http.request(opts, (pres) => { res.writeHead(pres.statusCode || 502, pres.headers); pres.pipe(res); });
  pr.on('error', (e) => { res.writeHead(502, {'content-type':'application/json'}); res.end(JSON.stringify({ok:false,error:String(e)})); });
  req.pipe(pr);
}
const server = http.createServer(proxyHttp);
server.on('upgrade', (req, socket, head) => {
  const upstream = net.connect(targetPort, '127.0.0.1', () => {
    upstream.write(`${req.method} ${req.url} HTTP/${req.httpVersion}\r\n`);
    for (const [k,v] of Object.entries(req.headers)) upstream.write(`${k}: ${v}\r\n`);
    upstream.write('\r\n');
    if (head && head.length) upstream.write(head);
    upstream.pipe(socket); socket.pipe(upstream);
  });
  upstream.on('error', () => socket.destroy());
});
server.listen(listenPort, '127.0.0.1');
"""


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _parse_arg(command_line: str, name: str) -> str | None:
    match = re.search(rf"--{re.escape(name)}=(\"[^\"]+\"|\S+)", command_line)
    if not match:
        return None
    return match.group(1).strip('"')


def _is_windows_path(value: str | None) -> bool:
    return bool(value and re.match(r"^[A-Za-z]:\\", value) and not value.startswith("/"))


def _chrome_launch_diagnostics_posix(port: int) -> dict[str, Any]:
    needle = f"--remote-debugging-port={port}"
    proc = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=5)
    cmdline = None
    pid = None
    for line in (proc.stdout or "").splitlines():
        if needle not in line.split() or "--type=" in line:
            continue
        stripped = line.strip()
        pid_s, _, rest = stripped.partition(" ")
        if not pid_s.isdigit():
            continue
        pid = int(pid_s)
        cmdline = rest
        break
    if not cmdline:
        return {"ok": False, "error": "managed Chrome process not found", "port": port, "source": "posix-ps"}
    profile = _parse_arg(cmdline, "user-data-dir")
    extension = _parse_arg(cmdline, "load-extension")
    hidden_mode = "--window-position=-32000,-32000" in cmdline
    headless = "--headless" in cmdline.split()
    checks = [
        {"name": "profile_arg_present", "ok": bool(profile), "value": profile},
        {
            "name": "extension_debug_or_load_arg",
            "ok": "--enable-unsafe-extension-debugging" in cmdline or bool(extension),
            "value": extension,
        },
    ]
    agent_checks = [
        {
            "name": "automation_controlled_disabled_arg",
            "ok": "--disable-blink-features=AutomationControlled" in cmdline,
        },
        {"name": "window_size_arg", "ok": "--window-size=1920,1080" in cmdline},
    ]
    visibility_checks = [{"name": "offscreen_window_arg", "ok": hidden_mode, "required": False}]
    stealth_checks = [
        {
            "name": "stealth_disable_features_arg",
            "ok": "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter" in cmdline,
        },
        {"name": "disable_component_update_arg", "ok": "--disable-component-update" in cmdline},
        {"name": "disable_background_networking_arg", "ok": "--disable-background-networking" in cmdline},
    ]
    basic_ok = all(c["ok"] for c in checks)
    agent_ready = basic_ok and all(c["ok"] for c in agent_checks)
    stealth_ready = agent_ready and all(c["ok"] for c in stealth_checks)
    return {
        "ok": basic_ok,
        "agentReady": agent_ready,
        "stealthReady": stealth_ready,
        "missingAgentFlags": [c["name"] for c in agent_checks if not c["ok"]],
        "missingStealthFlags": [c["name"] for c in stealth_checks if not c["ok"]],
        "visibleMode": not (hidden_mode or headless),
        "headless": headless,
        "port": port,
        "processId": pid,
        "profileArg": profile,
        "extensionArg": extension,
        "checks": [*checks, *agent_checks, *visibility_checks, *stealth_checks],
        "commandLine": cmdline,
        "source": "posix-ps",
    }


def chrome_launch_diagnostics(port: int = CHROME_PORT) -> dict[str, Any]:
    if IS_DARWIN:
        return _chrome_launch_diagnostics_posix(port)
    pattern = f"*remote-debugging-port={port}*"
    ps = (
        "$item = Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -eq 'chrome.exe' -and "
        f"$_.CommandLine -like {_ps_quote(pattern)} -and "
        "$_.CommandLine -like '*chrome-for-testing*' -and "
        "$_.CommandLine -notlike '*--type=*' } | "
        "Select-Object -First 1 ProcessId,CommandLine; "
        "if ($null -eq $item) { [Console]::Out.Write('{}') } "
        "else { $item | ConvertTo-Json -Compress }"
    )
    result = run_pwsh(ps, timeout=12)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or result.get("stderr") or "windows process query failed"}
    try:
        item = json.loads(str(result.get("stdout") or "{}"))
    except Exception as exc:
        return {"ok": False, "error": f"process query returned non-json: {exc}", "stdout": result.get("stdout")}
    if not item:
        return {"ok": False, "error": "managed Chrome process not found", "port": port}
    cmdline = item.get("CommandLine") or ""
    profile = _parse_arg(cmdline, "user-data-dir")
    extension = _parse_arg(cmdline, "load-extension")
    linux_paths = [p for p in ("/home/", "/mnt/") if p in cmdline]
    doubled_drive_slash = bool(re.search(r"[A-Za-z]:\\\\", cmdline))
    checks = [
        {"name": "profile_arg_windows_path", "ok": _is_windows_path(profile), "value": profile},
        {"name": "extension_arg_windows_path", "ok": _is_windows_path(extension), "value": extension},
        {"name": "no_linux_path_in_launch_args", "ok": not linux_paths, "hits": linux_paths},
        {"name": "no_double_escaped_drive_slash", "ok": not doubled_drive_slash},
    ]
    agent_checks = [
        {
            "name": "automation_controlled_disabled_arg",
            "ok": "--disable-blink-features=AutomationControlled" in cmdline,
        },
        {"name": "window_size_arg", "ok": "--window-size=1920,1080" in cmdline},
    ]
    hidden_mode = "--window-position=-32000,-32000" in cmdline
    visibility_checks = [{"name": "offscreen_window_arg", "ok": hidden_mode, "required": False}]
    stealth_checks = [
        {
            "name": "stealth_disable_features_arg",
            "ok": "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter" in cmdline,
        },
        {"name": "disable_component_update_arg", "ok": "--disable-component-update" in cmdline},
        {"name": "disable_background_networking_arg", "ok": "--disable-background-networking" in cmdline},
    ]
    basic_ok = all(c["ok"] for c in checks)
    agent_ready = basic_ok and all(c["ok"] for c in agent_checks)
    stealth_ready = agent_ready and all(c["ok"] for c in stealth_checks)
    return {
        "ok": basic_ok,
        "agentReady": agent_ready,
        "stealthReady": stealth_ready,
        "missingAgentFlags": [c["name"] for c in agent_checks if not c["ok"]],
        "missingStealthFlags": [c["name"] for c in stealth_checks if not c["ok"]],
        "visibleMode": not hidden_mode,
        "port": port,
        "processId": item.get("ProcessId"),
        "profileArg": profile,
        "extensionArg": extension,
        "checks": [*checks, *agent_checks, *visibility_checks, *stealth_checks],
        "commandLine": cmdline,
    }


def _terminate_stale_chrome_posix(port: int) -> dict[str, Any]:
    # BSD pgrep treats a pattern starting with '-' as an option. Pass `--` and
    # match the port token without a leading dash.
    pattern = f"remote-debugging-port={int(port)}"
    terminated = 0

    def identity(pid: int) -> str:
        line = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart=,command="], capture_output=True, text=True, timeout=3
        ).stdout.strip()
        # The original command is gone for a zombie. Include the process start
        # time in the comparison so a reused PID never gets a follow-up signal.
        fields = line.split(None, 5)
        if len(fields) != 6 or f"--{pattern}" not in fields[5].split() or "--type=" in fields[5]:
            return ""
        if IS_DARWIN:
            from .darwin_chrome import DST_APP, LEGACY_APP

            apps = tuple(str(app / "Contents/MacOS/Google Chrome") + " " for app in (DST_APP, LEGACY_APP))
            if not fields[5].startswith(apps):
                return ""
        return line

    try:
        proc = subprocess.run(["pgrep", "-f", "--", pattern], capture_output=True, text=True, timeout=5)
        candidates = [int(x) for x in proc.stdout.split() if x.isdigit() and int(x) > 1]
        targets = {pid: stamp for pid in candidates if (stamp := identity(pid))}
        for sig, timeout in ((signal.SIGTERM, 8), (signal.SIGKILL, 3)):
            for pid, stamp in list(targets.items()):
                if identity(pid) != stamp:
                    del targets[pid]
                    continue
                try:
                    os.kill(pid, sig)
                    if sig == signal.SIGTERM:
                        terminated += 1
                except OSError:
                    del targets[pid]
            deadline = time.monotonic() + timeout
            while targets and time.monotonic() < deadline:
                time.sleep(0.1)
                targets = {pid: stamp for pid, stamp in targets.items() if identity(pid) == stamp}
            if not targets:
                break
    except (OSError, subprocess.SubprocessError):
        pass
    still = False
    try:
        still = bool(cdp.version(port))
    except Exception:
        still = False
    if not still:
        set_extension_health(port, ok=True)
    return {"ok": not still, "terminated": terminated, "port_alive": still}


def _terminate_stale_managed_chrome(port: int) -> dict[str, Any]:
    if IS_DARWIN:
        return _terminate_stale_chrome_posix(port)
    pattern = f"*remote-debugging-port={port}*"
    ps = (
        "$items = Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -like {_ps_quote(pattern)} -and $_.CommandLine -like '*chrome-for-testing*' }}; "
        "$count = 0; "
        "foreach ($p in $items) { try { Invoke-CimMethod -InputObject $p -MethodName Terminate | Out-Null; $count++ } catch {} }; "
        "[Console]::Out.Write($count)"
    )
    result = run_pwsh(ps, timeout=15)
    try:
        count = int(str(result.get("stdout", "")).strip())
    except Exception:
        count = 0
    return {"ok": bool(result.get("ok")), "terminated": count}


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def start_shim(listen_port: int, target_port: int = CHROME_PORT) -> dict[str, Any]:
    info = cdp.version(listen_port)
    if info:
        return {"ok": True, "already_running": True, "port": listen_port}
    if CDP_HTTP_PID_FILE.exists():
        try:
            old = int(CDP_HTTP_PID_FILE.read_text().strip())
            if pid_alive(old):
                os.kill(old, signal.SIGTERM)
        except Exception:
            pass
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    CDP_HTTP_SCRIPT.write_text(NODE_SHIM, encoding="utf-8")
    from .node_runtime import node_env

    env = node_env({"CDP_HTTP_PORT": str(listen_port), "CDP_TARGET_PORT": str(target_port)})
    proc = subprocess.Popen(
        ["node", str(CDP_HTTP_SCRIPT)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    CDP_HTTP_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    info = cdp.wait_version(listen_port, timeout=5)
    return {"ok": bool(info), "pid": proc.pid, "port": listen_port, "target_port": target_port}


def stop_shim(listen_port: int) -> dict[str, Any]:
    """Stop only the shim recorded by this state directory."""
    pid = None
    try:
        pid = int(CDP_HTTP_PID_FILE.read_text().strip())
    except (OSError, ValueError):
        return {"ok": True, "stopped": False, "port": listen_port}
    try:
        if pid_alive(pid):
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 3
            while pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            if pid_alive(pid):
                os.kill(pid, signal.SIGKILL)
            return {"ok": not pid_alive(pid), "stopped": True, "pid": pid, "port": listen_port}
    except OSError as exc:
        return {"ok": False, "stopped": False, "pid": pid, "port": listen_port, "error": type(exc).__name__}
    return {"ok": True, "stopped": False, "pid": pid, "port": listen_port}


def _turnstile_patch_windows_path() -> str | None:
    """Always co-load turnstilePatch (MAIN-world screenX/Y) with managed-extension.

    Cloudflare Turnstile detects CDP clicks where screenX==clientX (chromium #40280325).
    Without this extension, managed challenges on grok.com stick.
    """
    env = os.environ.get("AGENT_BROWSER_TURNSTILE_PATCH")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    try:
        from .config import WINDOWS_HOME

        candidates.append(WINDOWS_HOME / "AppData/Local/agent-browser-cli/turnstilePatch")
    except Exception:
        pass
    user = os.environ.get("USER", "Sophomores")
    candidates.append(Path("/mnt/c/Users") / user / "AppData/Local/agent-browser-cli/turnstilePatch")
    candidates.append(Path.home() / ".codex/skills/turnstile-bypass/assets/turnstilePatch")
    for cand in candidates:
        wsl = cand
        try:
            accessed = _wsl_access_path(cand)
            if accessed is not None:
                wsl = accessed
        except Exception:
            pass
        try:
            if wsl.is_dir() and (wsl / "manifest.json").is_file():
                win = _wsl_to_windows_path(wsl)
                if win:
                    return win
        except Exception:
            continue
    return None


def _load_unpacked_via_cdp(port: int, ext_paths: list[str]) -> list[dict[str, Any]]:
    """Chrome 142+ branded builds ignore --load-extension. Load via CDP instead."""
    info = cdp.version(port) or {}
    ws_url = info.get("webSocketDebuggerUrl")
    if not ws_url:
        return [{"ok": False, "error": "no browser websocket", "path": p} for p in ext_paths]
    out: list[dict[str, Any]] = []
    for path in ext_paths:
        resp = cdp.node_cdp_call(ws_url, "Extensions.loadUnpacked", {"path": str(path)}, timeout=15.0)
        result = (resp.get("response") or {}).get("result") or {}
        error = (resp.get("response") or {}).get("error") or resp.get("error")
        out.append(
            {
                "ok": bool(resp.get("ok")) and not error,
                "path": str(path),
                "id": result.get("id"),
                "error": error,
            }
        )
    return out


def extra_extension_paths() -> list[str]:
    turnstile = Path.home() / ".codex/skills/turnstile-bypass/assets/turnstilePatch"
    if turnstile.is_dir() and (turnstile / "manifest.json").is_file():
        return [str(turnstile)]
    return []


def posix_chrome_args(
    *,
    port: int,
    profile: Path,
    ext_paths: list[str],
    proxy: str | None,
    visible: bool,
    stealth: bool,
    start_url: str | None = None,
) -> list[str]:
    args = [
        f"--remote-debugging-port={port}",
        f"--user-data-dir={str(profile)}",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        "--window-size=1920,1080",
        "--disable-features=DisableLoadExtensionCommandLineSwitch",
        "--enable-unsafe-extension-debugging",
    ]
    if stealth:
        args.extend(
            [
                "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter,DisableLoadExtensionCommandLineSwitch",
                "--disable-component-update",
                "--disable-background-networking",
            ]
        )
    if IS_DARWIN:
        # Off-screen -32000 is ignored on macOS and later leaks on-screen.
        # Hidden Darwin windows are placed normally, then JXA-hidden by pid.
        args.append("--window-position=200,100")
        # Each new profile re-asks for the shared "Chrome Safe Storage" keychain
        # item; the mock keychain keeps Chrome off the system keychain entirely.
        args.append("--use-mock-keychain")
    else:
        args.append("--window-position=100,100" if visible else "--window-position=-32000,-32000")
    if proxy:
        args.append(f"--proxy-server={proxy}")
        args.append("--proxy-bypass-list=127.0.0.1;localhost;*.local")
    if ext_paths:
        args.append(f"--load-extension={','.join(ext_paths)}")
    if start_url:
        args.append(start_url)
    elif IS_DARWIN:
        # Open the first real page via background CDP, not a launch-time URL.
        args.append("--no-startup-window")
    else:
        args.append("about:blank")
    return args


def posix_spawn_chrome(chrome: Path, args: list[str]) -> None:
    from .darwin_chrome import test_chrome_app

    app = test_chrome_app()
    if IS_DARWIN and not app.is_dir():
        raise FileNotFoundError(f"managed app missing: {app}")
    # In headless mode no LaunchServices application or visible window is needed.
    if app.is_dir() and "--headless" not in args:
        subprocess.Popen(
            ["open", "-g", "-na", str(app), "--args", *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return
    subprocess.Popen(
        [str(chrome), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _launch_chrome_posix(
    chrome: Path, port: int, *, force_restart: bool, visible: bool, stealth: bool
) -> dict[str, Any]:
    profile = Path(CHROME_PROFILE)
    profile.mkdir(parents=True, exist_ok=True)
    ext_dest = STATE_DIR / "managed-extension"
    sync = _sync_extension_dir(ext_dest)
    if not sync.get("ok"):
        return {"ok": False, "error": "extension sync failed", "synced": sync}
    terminated = (
        _terminate_stale_chrome_posix(port) if force_restart else {"ok": True, "terminated": 0, "skipped": True}
    )
    ext_paths = [str(ext_dest), *extra_extension_paths()]
    configured_proxy = proxy_state.get_proxy()
    args = posix_chrome_args(
        port=port,
        profile=profile,
        ext_paths=ext_paths,
        proxy=configured_proxy,
        visible=visible,
        stealth=stealth,
    )
    from .darwin_chrome import set_profile_display_name

    profile_result = set_profile_display_name()
    if not profile_result["ok"]:
        return {"ok": False, "error": "profile_metadata_error", "detail": profile_result}
    posix_spawn_chrome(chrome, args)
    info = cdp.wait_version(port, timeout=12)
    loaded = _load_unpacked_via_cdp(port, ext_paths) if info else []
    if info and ext_paths and not any(item.get("ok") for item in loaded):
        killed = _terminate_stale_chrome_posix(port)
        leftover = bool(killed.get("port_alive") or not killed.get("ok"))
        if leftover:
            set_extension_health(port, ok=False, error="extension_load_failed")
        else:
            set_extension_health(port, ok=True)
        return {
            "ok": False,
            "error": "extension_load_failed",
            "chrome_binary": str(chrome),
            "profile": str(profile),
            "extension": {"ok": False, "path": str(ext_dest), "synced": sync, "loaded": loaded},
            "port": port,
            "version": info,
            "launch_args": args,
            "terminated": terminated,
            "killed": killed,
            "leftover": leftover,
        }
    if info:
        set_extension_health(port, ok=True)
    return {
        "ok": bool(info),
        "chrome_binary": str(chrome),
        "profile": str(profile),
        "extension": {"ok": True, "path": str(ext_dest), "synced": sync, "loaded": loaded},
        "port": port,
        "version": info,
        "launch_args": args,
        "stealth": {"requested": stealth, "engine": "chromium-launch-flags"},
        "terminated": terminated,
    }
