"""Multi-instance Chrome lifecycle management."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from . import bridge, cdp, live
from .config import LIVE_PORT, WINDOWS_HOME, STATE_DIR
from .windows_ps import run_pwsh

INSTANCES_FILE = STATE_DIR / "instances.json"
INSTANCE_PORT_BASE = 19231
RESERVED_LABELS = {"managed", "son", "union"}


def load_instances() -> dict[str, Any]:
    if not INSTANCES_FILE.exists():
        return {}
    try:
        return json.loads(INSTANCES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_instances(instances: dict[str, Any]) -> None:
    INSTANCES_FILE.parent.mkdir(parents=True, exist_ok=True)
    INSTANCES_FILE.write_text(
        json.dumps(instances, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def allocate_port(instances: dict[str, Any]) -> int:
    used = {entry.get("port") for entry in instances.values() if entry.get("port")}
    port = INSTANCE_PORT_BASE
    while port in used or cdp.version(port):
        port += 1
    return port


def prepare_instance_extension(name: str, live_port: int = LIVE_PORT) -> tuple[Path, str]:
    ext_dest = WINDOWS_HOME / "AppData/Local/agent-browser-cli" / f"{name}-ext"
    ext_dest.mkdir(parents=True, exist_ok=True)
    sync = bridge._sync_extension_dir(ext_dest, label=name)
    if not sync.get("ok"):
        raise RuntimeError(f"extension sync failed: {sync.get('error')}")
    win_path = bridge._wsl_to_windows_path(ext_dest)
    if not win_path:
        raise RuntimeError(f"cannot convert extension path to Windows: {ext_dest}")
    return ext_dest, win_path


def instance_up(
    name: str,
    proxy: str | None = None,
    *,
    visible: bool = True,
    stealth: bool = False,
) -> dict[str, Any]:
    if name in RESERVED_LABELS:
        return {"ok": False, "error": f"name '{name}' is reserved"}
    instances = load_instances()
    if name in instances:
        port = instances[name].get("port")
        if port and cdp.version(port):
            return {"ok": False, "error": f"instance '{name}' already running (port {port})"}
        del instances[name]

    from . import proxy as proxy_state

    if proxy is None:
        proxy = proxy_state.DEFAULT_PROXY
    elif proxy_state._is_forbidden_proxy(proxy):
        return {
            "ok": False,
            "error": "forbidden_proxy",
            "rejected": proxy,
            "proxy": proxy_state.DEFAULT_PROXY,
            "note": "18701 is not the AB default. Use http://127.0.0.1:7899.",
        }

    live.start_live_bridge(LIVE_PORT)
    port = allocate_port(instances)

    try:
        _ext_wsl, ext_win = prepare_instance_extension(name, LIVE_PORT)
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}

    profile_wsl = WINDOWS_HOME / f"AppData/Local/ab-chrome-{name}"
    profile_win = bridge._wsl_to_windows_path(profile_wsl)
    if not profile_win:
        return {"ok": False, "error": f"cannot resolve profile path: {profile_wsl}"}
    profile_wsl.mkdir(parents=True, exist_ok=True)

    chrome = bridge.find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "chrome binary not found"}
    chrome_win = bridge._wsl_to_windows_path(chrome)
    if not chrome_win:
        return {"ok": False, "error": "chrome binary path not Windows-loadable"}

    args = [
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_win}",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        "--window-size=1920,1080",
    ]
    if proxy:
        args.append(f"--proxy-server={proxy}")
        args.append("--proxy-bypass-list=127.0.0.1;localhost;*.local")
    # MITM / custom TLS middleboxes: AB_IGNORE_CERTS=1
    if os.environ.get("AB_IGNORE_CERTS", "").strip() in {"1", "true", "yes"}:
        args.extend(
            [
                "--ignore-certificate-errors",
                "--ignore-certificate-errors-spki-list",
                "--allow-insecure-localhost",
            ]
        )
    if stealth:
        args.extend([
            "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter",
            "--disable-component-update",
            "--disable-background-networking",
        ])
    if not visible:
        args.append("--window-position=-32000,-32000")
    else:
        args.append("--window-position=100,100")

    ext_paths = [ext_win]
    turnstile = bridge._turnstile_patch_windows_path()
    if turnstile and turnstile not in ext_paths:
        ext_paths.append(turnstile)
    args.append(f"--load-extension={','.join(ext_paths)}")
    import urllib.parse
    title_html = urllib.parse.quote(f"<title>[{name}]</title><h2 style='font-family:monospace;color:#333'>Instance: {name}</h2><p>proxy: {proxy or 'direct'}</p>")
    args.append(f"data:text/html,{title_html}")

    args_literal = ",".join(bridge._ps_quote(a) for a in args)
    window_style = "Normal" if visible else "Minimized"
    ps = f"Start-Process -FilePath {bridge._ps_quote(chrome_win)} -ArgumentList {args_literal} -WindowStyle {window_style}"
    proc = run_pwsh(ps, timeout=20)
    if not proc.get("ok") or proc.get("returncode", 0) not in (0, None):
        return {"ok": False, "error": "chrome launch failed", "details": proc}

    info = cdp.wait_version(port, timeout=12)
    if not info:
        return {"ok": False, "error": f"chrome did not respond on port {port}"}

    instances[name] = {
        "port": port,
        "proxy": proxy,
        "profile": profile_win,
        "extension": ext_win,
        "label": name,
        "visible": visible,
        "stealth": stealth,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    save_instances(instances)
    return {"ok": True, "name": name, "port": port, "proxy": proxy, "label": name}


def instance_down(name: str) -> dict[str, Any]:
    instances = load_instances()
    if name not in instances:
        return {"ok": False, "error": f"instance '{name}' not registered"}
    entry = instances[name]
    port = entry.get("port")
    terminated = 0
    if port:
        result = bridge._terminate_stale_managed_chrome(port)
        terminated = result.get("terminated", 0)
    del instances[name]
    save_instances(instances)
    return {"ok": True, "name": name, "terminated": terminated}


def instance_list() -> dict[str, Any]:
    instances = load_instances()
    entries = []
    for name, entry in instances.items():
        port = entry.get("port")
        alive = bool(port and cdp.version(port))
        entries.append({
            "name": name,
            "port": port,
            "proxy": entry.get("proxy"),
            "label": entry.get("label", name),
            "alive": alive,
            "visible": entry.get("visible", True),
            "started_at": entry.get("started_at"),
        })
    return {"ok": True, "instances": entries, "count": len(entries)}

