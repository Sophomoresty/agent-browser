"""Multi-instance Chrome lifecycle management."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from . import bridge, cdp, live
from .bridge_extension import _sync_extension_dir
from .config import HOME, IS_DARWIN, LIVE_PORT, STATE_DIR, WINDOWS_HOME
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


def running_port_for_label(label: str | None) -> int | None:
    """CDP port for a running named instance, or None for live-bridge labels."""
    if not label:
        return None
    entry = load_instances().get(label)
    if not entry:
        return None
    port = entry.get("port")
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        return None
    return port_i if cdp.version(port_i) else None


def prepare_instance_extension(name: str, live_port: int = LIVE_PORT) -> tuple[Path, str]:
    if IS_DARWIN:
        ext_dest = STATE_DIR / "instance-ext" / name
        ext_dest.mkdir(parents=True, exist_ok=True)
        sync = _sync_extension_dir(ext_dest, label=name)
        if not sync.get("ok"):
            raise RuntimeError(f"extension sync failed: {sync.get('error')}")
        return ext_dest, str(ext_dest)
    ext_dest = WINDOWS_HOME / "AppData/Local/agent-browser-cli" / f"{name}-ext"
    ext_dest.mkdir(parents=True, exist_ok=True)
    sync = _sync_extension_dir(ext_dest, label=name)
    if not sync.get("ok"):
        raise RuntimeError(f"extension sync failed: {sync.get('error')}")
    win_path = bridge._wsl_to_windows_path(ext_dest)
    if not win_path:
        raise RuntimeError(f"cannot convert extension path to Windows: {ext_dest}")
    return ext_dest, win_path


def _instance_up_darwin(
    *,
    name: str,
    proxy: str | None,
    visible: bool,
    stealth: bool,
    port: int,
    instances: dict[str, Any],
    ext_dest: Path,
    ext_path: str,
) -> dict[str, Any]:
    from urllib.parse import quote

    from .darwin_chrome import ensure_test_chrome_app, set_profile_display_name

    ensure_test_chrome_app()
    profile = HOME / "Library/Application Support/agent-browser-cli/instances" / name
    profile.mkdir(parents=True, exist_ok=True)
    set_profile_display_name(profile, name)

    chrome = bridge.find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "chrome binary not found"}

    ext_paths = [ext_path, *bridge.extra_extension_paths()]
    title_html = quote(
        f"<title>[{name}]</title><h2 style='font-family:monospace'>AB Test Chrome · {name}</h2>"
        f"<p>proxy: {proxy or 'direct'}</p>"
    )
    args = bridge.posix_chrome_args(
        port=port,
        profile=profile,
        ext_paths=ext_paths,
        proxy=proxy,
        visible=visible,
        stealth=stealth,
        start_url=f"data:text/html,{title_html}",
    )
    # Record focus before spawning so the new window never keeps it.
    from .darwin_chrome import frontmost_app, restore_frontmost

    prev_front = frontmost_app() if not visible else None
    bridge.posix_spawn_chrome(chrome, args)
    if not visible:
        # Wait for the CDP port, then hand focus back to whatever the user had
        # in front. The instance window stays visible, only focus is returned.
        restored = None
        for _ in range(40):
            time.sleep(0.05)
            pid = 0
            try:
                import subprocess as _sp

                out = _sp.check_output(
                    ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                    text=True,
                    timeout=1,
                    stderr=_sp.DEVNULL,
                )
                for tok in out.split():
                    if tok.isdigit():
                        pid = int(tok)
                        break
            except Exception:
                pid = 0
            if pid:
                time.sleep(0.4)  # let Chrome take focus first, then take it back
                restored = restore_frontmost(prev_front)
                break
        _ = restored  # focus restore is best-effort; failure must not fail instance-up
    info = cdp.wait_version(port, timeout=12)
    if not info:
        killed = bridge._terminate_stale_chrome_posix(port)
        return {"ok": False, "error": f"chrome did not respond on port {port}", "killed": killed}
    loaded = bridge._load_unpacked_via_cdp(port, ext_paths)
    if ext_paths and not any(item.get("ok") for item in loaded):
        killed = bridge._terminate_stale_chrome_posix(port)
        leftover = bool(killed.get("port_alive") or not killed.get("ok"))
        if leftover:
            bridge.set_extension_health(port, ok=False, error="extension_load_failed")
        return {
            "ok": False,
            "error": "extension_load_failed",
            "port": port,
            "loaded": loaded,
            "killed": killed,
            "leftover": leftover,
        }
    bridge.set_extension_health(port, ok=True)

    instances[name] = {
        "port": port,
        "proxy": proxy,
        "profile": str(profile),
        "extension": ext_path,
        "label": name,
        "visible": visible,
        "stealth": stealth,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    save_instances(instances)
    if not visible:
        from .darwin_chrome import set_app_foreground

        try:
            import subprocess as _sp

            out = _sp.check_output(
                ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                text=True,
                timeout=2,
                stderr=_sp.DEVNULL,
            )
            for tok in out.split():
                if tok.isdigit():
                    set_app_foreground(False, pid=int(tok))
                    break
        except Exception:
            pass
    return {
        "ok": True,
        "name": name,
        "port": port,
        "proxy": proxy,
        "label": name,
        "profile": str(profile),
        "loaded": loaded,
    }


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
    if proxy_state._is_forbidden_proxy(proxy):
        return {
            "ok": False,
            "error": "forbidden_proxy",
            "rejected": proxy,
            "proxy": proxy_state.DEFAULT_PROXY,
            "note": "18701 is not the AB default. Use http://127.0.0.1:7890.",
        }

    if not IS_DARWIN:
        live.start_live_bridge(LIVE_PORT)
    port = allocate_port(instances)

    try:
        ext_dest, ext_path = prepare_instance_extension(name, LIVE_PORT)
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}

    if IS_DARWIN:
        return _instance_up_darwin(
            name=name,
            proxy=proxy,
            visible=visible,
            stealth=stealth,
            port=port,
            instances=instances,
            ext_dest=ext_dest,
            ext_path=ext_path,
        )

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
        "--window-size=1920,1080"]
    if proxy:
        args.append(f"--proxy-server={proxy}")
        args.append("--proxy-bypass-list=127.0.0.1;localhost;*.local")
    # MITM / custom TLS middleboxes: AB_IGNORE_CERTS=1
    if os.environ.get("AB_IGNORE_CERTS", "").strip() in {"1", "true", "yes"}:
        args.extend(
            [
                "--ignore-certificate-errors",
                "--ignore-certificate-errors-spki-list",
                "--allow-insecure-localhost"]
        )
    if stealth:
        args.extend([
            "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter",
            "--disable-component-update",
            "--disable-background-networking"])
    if not visible:
        args.append("--window-position=-32000,-32000")
    else:
        args.append("--window-position=100,100")

    ext_paths = [ext_path]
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
        "extension": ext_path,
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
        if not result.get("ok") or result.get("port_alive") or cdp.version(port):
            return {
                "ok": False,
                "error": "instance_still_running",
                "name": name,
                "port": port,
                "terminated": terminated,
                "kill": result,
            }
    del instances[name]
    save_instances(instances)
    return {"ok": True, "name": name, "terminated": terminated}


def instance_list() -> dict[str, Any]:
    instances = load_instances()
    activity = _lease_activity_by_port()
    entries = []
    now = time.time()
    for name, entry in instances.items():
        port = entry.get("port")
        alive = bool(port and cdp.version(port))
        pid, cpu_pct = _port_process(port) if alive else (None, None)
        try:
            tab_count = len(cdp.tabs(int(port))) if alive else 0
        except Exception:
            tab_count = 0
        last_activity = activity.get(int(port)) if alive else None
        started = entry.get("started_at")
        try:
            started_ts = _parse_iso_utc(started) if started else None
        except Exception:
            started_ts = None
        idle_base = last_activity or started_ts
        idle_sec = max(0, int(now - idle_base)) if idle_base else None
        entries.append({
            "name": name,
            "port": port,
            "proxy": entry.get("proxy"),
            "label": entry.get("label", name),
            "alive": alive,
            "visible": entry.get("visible", True),
            "started_at": started,
            "pid": pid,
            "cpuPct": cpu_pct,
            "tabs": tab_count,
            "lastActivity": last_activity,
            "idleSec": idle_sec,
        })
    entries.sort(key=lambda e: -(e["idleSec"] if e["idleSec"] is not None else 0))
    return {"ok": True, "instances": entries, "count": len(entries)}


def instance_gc(idle_minutes: float = 120.0, *, dry_run: bool = False, exclude: set[str] | None = None) -> dict[str, Any]:
    """Terminate registered instances idle for longer than idle_minutes.

    Idle = no lease activity and not started within the window. Protected here
    means excluded by name; the always-on facade port is never touched.
    """
    exclude = {*(exclude or set())}
    result = instance_list()
    if not result.get("ok"):
        return result
    idle_sec_min = float(idle_minutes) * 60.0
    stopped, kept, errors = [], [], []
    for entry in result.get("instances", []):
        name = entry["name"]
        if not entry.get("alive"):
            continue
        if name in exclude:
            kept.append({**entry, "reason": "excluded"})
            continue
        idle = entry.get("idleSec")
        if idle is None or idle < idle_sec_min:
            kept.append({**entry, "reason": "active"})
            continue
        if dry_run:
            stopped.append({**entry, "reason": "would-stop"})
            continue
        down = instance_down(name)
        if down.get("ok"):
            stopped.append({**entry, "reason": "stopped", "detail": down})
        else:
            errors.append({"name": name, "error": down.get("error"), "detail": down})
    return {
        "ok": not errors,
        "idleMinutes": idle_minutes,
        "dryRun": dry_run,
        "stopped": stopped,
        "kept": kept,
        "errors": errors,
    }


def _lease_activity_by_port() -> dict[int, float]:
    """Max lease updated_at per CDP port from the shared state db. Empty on failure."""
    try:
        import sqlite3

        db = STATE_DIR / "state.sqlite3"
        if not db.exists():
            return {}
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute(
                "SELECT port, MAX(updated_at) FROM leases WHERE port > 0 GROUP BY port"
            ).fetchall()
        finally:
            conn.close()
        return {int(p): float(t) for p, t in rows if t}
    except Exception:
        return {}


def _port_process(port: int | None) -> tuple[int | None, float | None]:
    """(pid, cpuPct) of the Chrome process listening on this CDP port."""
    if not port:
        return None, None
    try:
        import subprocess

        out = subprocess.run(
            ["lsof", "-ti", f"tcp:{int(port)}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        pid = int(out.splitlines()[0]) if out else None
    except Exception:
        pid = None
    if pid is None:
        return None, None
    cpu = None
    try:
        import subprocess

        out = subprocess.run(
            ["ps", "-o", "pcpu=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        cpu = float(out) if out else None
    except Exception:
        pass
    return pid, cpu


def _parse_iso_utc(value: str) -> float | None:
    import datetime

    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()

