"""Multi-instance Chrome lifecycle management."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from functools import wraps
from pathlib import Path
from typing import Any

from . import bridge, bridge_reaper, cdp, live
from .bridge_extension import _sync_extension_dir
from .config import HOME, IS_DARWIN, LIVE_PORT, STATE_DIR, WINDOWS_HOME
from .windows_ps import run_pwsh

INSTANCES_FILE = STATE_DIR / "instances.json"
INSTANCE_PORT_BASE = 19231
RESERVED_LABELS = {"managed", "son", "union"}


def load_instances() -> dict[str, Any]:
    if not INSTANCES_FILE.exists():
        return {}
    entries = json.loads(INSTANCES_FILE.read_text(encoding="utf-8"))
    if not isinstance(entries, dict) or any(not isinstance(item, dict) for item in entries.values()):
        raise ValueError("invalid instance registry")
    return entries


def save_instances(instances: dict[str, Any]) -> None:
    INSTANCES_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=INSTANCES_FILE.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(instances, ensure_ascii=False, separators=(",", ":")).encode())
            tmp.close()
            os.replace(tmp.name, INSTANCES_FILE)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _registry_write(fn):
    """Serialize port allocation and publication, leaving normal tab work concurrent."""

    @wraps(fn)
    def locked(*args, **kwargs):
        import fcntl

        INSTANCES_FILE.parent.mkdir(parents=True, exist_ok=True)
        directory = os.open(INSTANCES_FILE.parent, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            return fn(*args, **kwargs)
        finally:
            os.close(directory)

    return locked if os.name == "posix" else fn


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
    return port_i if _matches_instance(entry, port_i, cdp.version(port_i)) else None


def _matches_instance(entry: dict, port: int, info: dict | None) -> bool:
    """A recycled CDP port is not a named instance. Legacy records need an exact profile."""
    if not info or not IS_DARWIN:
        return bool(info)
    if entry.get("browser_id"):
        from .browser_context import ContextError, endpoint_path

        try:
            return entry["browser_id"] == endpoint_path(port, info)
        except ContextError:
            return False
    return _matches_profile(entry, port)


def _matches_profile(entry: dict, port: int) -> bool:
    if not entry.get("profile"):
        return False
    launch = bridge.chrome_launch_diagnostics(port)
    cmd = (launch.get("commandLine") or "") + " "
    return f"--user-data-dir={entry['profile']} " in cmd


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
    headless: bool = False,
) -> dict[str, Any]:
    from .browser_context import ContextError, endpoint_path
    from .darwin_chrome import set_profile_display_name

    profile = HOME / "Library/Application Support/agent-browser-cli/instances" / name
    profile.mkdir(parents=True, exist_ok=True)
    profile_result = set_profile_display_name(profile, name)
    if not profile_result["ok"]:
        return {"ok": False, "error": "profile_metadata_error", "detail": profile_result}

    chrome = bridge.find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "chrome binary not found"}

    ext_paths = [ext_path]
    args = bridge.posix_chrome_args(
        port=port,
        profile=profile,
        ext_paths=ext_paths,
        proxy=proxy,
        visible=visible,
        stealth=stealth,
    )
    if headless:
        args.append("--headless")
    bridge.posix_spawn_chrome(chrome, args)
    info = cdp.wait_version(port, timeout=12)
    if not info:
        killed = bridge._terminate_stale_chrome_posix(port)
        return {"ok": False, "error": f"chrome did not respond on port {port}", "killed": killed}
    try:
        browser_id = endpoint_path(port, info)
    except ContextError as exc:
        if _matches_profile({"profile": str(profile)}, port):
            bridge._terminate_stale_chrome_posix(port)
        return {"ok": False, "error": exc.code, "port": port}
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
        "browser_id": browser_id,
        "extension": ext_path,
        "label": name,
        # A windowed Mac launch starts normally. Hiding is a separate action.
        "visible": not headless,
        "headless": headless,
        "idle_shutdown_sec": bridge_reaper.idle_seconds(),
        "stealth": stealth,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    save_instances(instances)
    if not visible and not headless:
        try:
            hidden = bridge.set_chrome_visible(port, visible=False)
        except (OSError, subprocess.SubprocessError) as exc:
            hidden = {"ok": False, "error": type(exc).__name__}
        if not hidden.get("ok"):
            # instance_up already owns the registry. Do not re-enter instance_down
            # or close a page that appeared during the failed launch.
            try:
                with bridge_reaper.command_guard(port, exclusive=True):
                    stopped = _stop_registered(instances, name, only_if_idle=True)
            except BlockingIOError:
                stopped = {"ok": False, "error": "instance_busy"}
            return {
                "ok": False,
                "error": "visibility_failed",
                "name": name,
                "port": port,
                "running": not stopped["ok"],
                "visibility": hidden,
                "cleanup": stopped,
            }
        instances[name]["visible"] = False
        save_instances(instances)
    return {
        "ok": True,
        "name": name,
        "port": port,
        "proxy": proxy,
        "label": name,
        "profile": str(profile),
        "headless": headless,
        "loaded": loaded,
    }


@_registry_write
def instance_up(
    name: str,
    proxy: str | None = None,
    *,
    visible: bool = True,
    stealth: bool = False,
    headless: bool = False,
) -> dict[str, Any]:
    if headless and not IS_DARWIN:
        return {"ok": False, "error": "headless_requires_darwin"}
    if not name.strip() or name in {".", ".."} or name != Path(name).name:
        return {"ok": False, "error": "invalid_instance_name"}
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
        # The worker takes the same registry lock before checking for work. It
        # cannot retire between the successful start and publication below.
        try:
            bridge_reaper.schedule_instances()
            bridge_reaper.touch(port)
        except OSError:
            return {"ok": False, "error": "instance_reaper_unavailable", "running": False, "name": name}
        result = _instance_up_darwin(
            name=name,
            proxy=proxy,
            visible=visible,
            stealth=stealth,
            headless=headless,
            port=port,
            instances=instances,
            ext_dest=ext_dest,
            ext_path=ext_path,
        )
        if result.get("ok"):
            bridge_reaper.touch(port)
        return result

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
            ["--ignore-certificate-errors", "--ignore-certificate-errors-spki-list", "--allow-insecure-localhost"]
        )
    if stealth:
        args.extend(
            [
                "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter",
                "--disable-component-update",
                "--disable-background-networking",
            ]
        )
    if not visible:
        args.append("--window-position=-32000,-32000")
    else:
        args.append("--window-position=100,100")

    args.append(f"--load-extension={ext_path}")
    args.append("about:blank")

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


@_registry_write
def set_instance_visible(name: str, *, visible: bool) -> dict[str, Any]:
    """Serialize the window change and publication of any new blank target with shutdown."""
    entries = load_instances()
    entry = entries.get(name, {})
    port = entry.get("port")
    if not port:
        return {"ok": False, "error": "instance_not_running"}
    try:
        with bridge_reaper.command_guard(port, record=True, exclusive=True):
            if not _matches_instance(entry, port, cdp.version(port)):
                return {"ok": False, "error": "instance_not_running"}
            if entry.get("headless"):
                return {"ok": False, "error": "headless_instance"}
            if IS_DARWIN and entry.get("browser_id"):
                bridge_reaper.schedule_instances()

            def remember(target: str) -> None:
                entry["window_target_id"] = target
                save_instances(entries)

            result = bridge.set_chrome_visible(port, visible=visible, on_created=remember)
            if result.get("ok") and entry.get("visible", True) != visible:
                entry["visible"] = visible
                save_instances(entries)
            return result
    except BlockingIOError:
        return {"ok": False, "error": "instance_busy"}


def _window_empty(entries: dict, name: str) -> bool:
    """Only a blank belonging to this exact chrome-show may expire with the process."""
    entry = entries[name]
    rows = cdp.tab_snapshot(entry["port"])
    if rows is None:
        return False
    target = entry.get("window_target_id")
    if target:
        page = next((row for row in rows if row.get("id") == target), None)
        if page and page.get("type") == "page" and page.get("url") == "about:blank":
            rows = [row for row in rows if row is not page]
        else:
            # A navigated page has been taken over, even if it later goes back.
            del entry["window_target_id"]
            save_instances(entries)
    background = {"service_worker", "background_page", "shared_worker", "worker", "browser_ui"}
    return all(row.get("type") in background for row in rows)


@_registry_write
def instance_down(name: str) -> dict[str, Any]:
    instances = load_instances()
    if name not in instances:
        return {"ok": False, "error": f"instance '{name}' not registered"}
    if IS_DARWIN and (port := instances[name].get("port")):
        try:
            with bridge_reaper.command_guard(port, exclusive=True):
                return _stop_registered(instances, name)
        except BlockingIOError:
            return {"ok": False, "error": "instance_busy", "name": name, "port": port}
    return _stop_registered(instances, name)


def _stop_registered(instances: dict[str, Any], name: str, *, only_if_idle: bool = False) -> dict[str, Any]:
    """Stop a verified process while the registry is locked. Keep its profile directory."""
    entry = instances[name]
    port = entry.get("port")
    terminated = 0
    if port:
        info = cdp.version(port)
        if info and _has_context_lease(port):
            return {"ok": False, "error": "instance_has_context_leases", "name": name, "port": port}
        if info and IS_DARWIN:
            if not _matches_profile(entry, port) or (
                entry.get("browser_id") and not _matches_instance(entry, port, info)
            ):
                return {"ok": False, "error": "instance_profile_mismatch", "name": name}
            if only_if_idle and (bridge_reaper._has_leases(port, port) or not _window_empty(instances, name)):
                return {"ok": False, "error": "instance_busy", "name": name}
        if IS_DARWIN and not info:
            # A temporary CDP outage or a recycled port is not permission to signal a process.
            launch = bridge.chrome_launch_diagnostics(port)
            if launch.get("error") != "managed Chrome process not found":
                return {"ok": False, "error": "instance_identity_unconfirmed", "name": name, "port": port}
            result = {"ok": True}
        else:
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
        if IS_DARWIN:
            _forget_closed_pages(port)
    del instances[name]
    save_instances(instances)
    return {"ok": True, "name": name, "terminated": terminated}


def _forget_closed_pages(port: int) -> None:
    """A verified exit invalidates page IDs, even if the same port is reused."""
    from . import context_store, state_db

    if not state_db.STATE_DB_FILE.is_file():
        return
    context_store.reconcile_browser(port, current_id=None)
    for row in state_db.read_leases(port=port)["leases"]:
        if not row.get("contextId"):
            state_db.remove_lease(lease_id=row["leaseId"], target_id=row["targetId"], owner=row["owner"], port=port)


def instance_list() -> dict[str, Any]:
    instances = load_instances()
    activity = _lease_activity_by_port()
    entries = []
    now = time.time()
    for name, entry in instances.items():
        port = entry.get("port")
        alive = bool(port and _matches_instance(entry, port, cdp.version(port)))
        pid, cpu_pct = _port_process(port) if alive else (None, None)
        try:
            tab_count = sum(row.get("type") == "page" for row in cdp.tabs(int(port))) if alive else 0
        except Exception:
            tab_count = 0
        last_activity = activity.get(int(port)) if alive else None
        started = entry.get("started_at")
        try:
            started_ts = _parse_iso_utc(started) if started else None
        except Exception:
            started_ts = None
        idle_base = max(last_activity or 0, started_ts or 0)
        if IS_DARWIN and alive:
            try:
                idle_base = max(idle_base, bridge_reaper._marker(int(port)).stat().st_mtime)
            except FileNotFoundError:
                pass
        idle_sec = max(0, int(now - idle_base)) if idle_base else None
        entries.append(
            {
                "name": name,
                "port": port,
                "proxy": entry.get("proxy"),
                "label": entry.get("label", name),
                "alive": alive,
                "visible": entry.get("visible", True),
                "headless": bool(entry.get("headless")),
                **({"idleShutdownSec": entry["idle_shutdown_sec"]} if "idle_shutdown_sec" in entry else {}),
                "started_at": started,
                "pid": pid,
                "cpuPct": cpu_pct,
                "tabs": tab_count,
                "lastActivity": last_activity,
                "idleSec": idle_sec,
            }
        )
    entries.sort(key=lambda e: -(e["idleSec"] if e["idleSec"] is not None else 0))
    return {"ok": True, "instances": entries, "count": len(entries)}


def instance_gc(
    idle_minutes: float = 120.0, *, dry_run: bool = False, exclude: set[str] | None = None
) -> dict[str, Any]:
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
        if _has_context_lease(entry["port"]):
            kept.append({**entry, "reason": "context_leased"})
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


def _has_context_lease(port: int) -> bool:
    from agent_browser.browser_context import in_use

    return in_use(port)


def _lease_activity_by_port() -> dict[int, float]:
    """Max lease updated_at per CDP port from the shared state db. Empty on failure."""
    try:
        import sqlite3

        db = STATE_DIR / "state.sqlite3"
        if not db.exists():
            return {}
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute("SELECT port, MAX(updated_at) FROM leases WHERE port > 0 GROUP BY port").fetchall()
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
        out = subprocess.run(
            ["lsof", "-ti", f"tcp:{int(port)}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        pid = int(out.splitlines()[0]) if out else None
    except Exception:
        pid = None
    if pid is None:
        return None, None
    cpu = None
    try:
        out = subprocess.run(
            ["ps", "-o", "pcpu=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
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
        dt = dt.replace(tzinfo=datetime.UTC)
    return dt.timestamp()
