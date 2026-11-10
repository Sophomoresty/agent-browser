from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .cdp_session_node import CDP_SESSION_NODE
from .config import BRIDGE_PORT, CDP_SESSION_PID_FILE, CDP_SESSION_PORT, CDP_SESSION_SCRIPT, STATE_DIR
from .node_runtime import node_env


def _http_json(
    port: int, path: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 4.0
) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method, headers={"content-type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw) if raw else {}
    return parsed if isinstance(parsed, dict) else {"ok": False, "value": parsed}


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def status(port: int = CDP_SESSION_PORT) -> dict[str, Any]:
    try:
        return _http_json(port, "/status")
    except Exception as exc:
        return {"ok": False, "error": str(exc), "port": port}


def _terminate_pid(pid: int, *, timeout: float = 2.0) -> bool:
    if not pid or not pid_alive(pid):
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        return not pid_alive(pid)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return not pid_alive(pid)
        except Exception:
            pass
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except Exception:
        pass
    deadline = time.time() + 1.0
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return not pid_alive(pid)
        except Exception:
            pass
        time.sleep(0.05)
    return not pid_alive(pid)


def _wait_status_down(port: int, *, previous_pid: int = 0, timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = status(port)
        if not current.get("ok"):
            return True
        if previous_pid and int(current.get("pid") or 0) != previous_pid:
            return True
        time.sleep(0.05)
    return not status(port).get("ok")


def ensure_session(
    *, port: int = CDP_SESSION_PORT, target_port: int = BRIDGE_PORT, force_restart: bool = False
) -> dict[str, Any]:
    current = status(port)
    current_target = int(current.get("targetPort") or current.get("target_port") or 0) if current.get("ok") else 0
    if current.get("ok") and not force_restart and current_target == int(target_port):
        current["already_running"] = True
        from .reverse_context import update_browser_session
        update_browser_session(ok=True, session_port=port, target_port=target_port, pid=None)
        return current
    if current.get("ok") and current_target and current_target != int(target_port):
        force_restart = True
    old_status_pid = int(current.get("pid") or 0) if current.get("ok") else 0
    if current.get("ok") and force_restart:
        _terminate_pid(old_status_pid)
    if CDP_SESSION_PID_FILE.exists():
        try:
            old = int(CDP_SESSION_PID_FILE.read_text().strip())
            _terminate_pid(old)
        except Exception:
            pass
    if force_restart and not _wait_status_down(port, previous_pid=old_status_pid):
        still = status(port)
        return {
            "ok": False,
            "error": "cdp_session_port_still_bound",
            "port": port,
            "targetPort": still.get("targetPort"),
            "pid": still.get("pid"),
            "expectedTargetPort": target_port,
        }
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    CDP_SESSION_SCRIPT.write_text(CDP_SESSION_NODE, encoding="utf-8")
    env = node_env(
        {
            "AGENT_BROWSER_CDP_SESSION_PORT": str(port),
            "AGENT_BROWSER_CDP_TARGET_PORT": str(target_port),
        }
    )
    proc = subprocess.Popen(
        ["node", str(CDP_SESSION_SCRIPT)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    CDP_SESSION_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    deadline = time.time() + 5.0
    last: dict[str, Any] = {"ok": False}
    while time.time() < deadline:
        last = status(port)
        if (
            last.get("ok")
            and int(last.get("targetPort") or 0) == int(target_port)
            and int(last.get("pid") or proc.pid) == proc.pid
        ):
            break
        if proc.poll() is not None:
            last = {
                "ok": False,
                "error": "cdp_session_process_exited",
                "returncode": proc.returncode,
                "port": port,
                "expectedTargetPort": target_port,
            }
            break
        time.sleep(0.2)
    ok = (
        bool(last.get("ok"))
        and int(last.get("targetPort") or 0) == int(target_port)
        and int(last.get("pid") or proc.pid) == proc.pid
    )
    if not ok:
        last.setdefault("error", "cdp_session_start_verification_failed")
        last["expectedTargetPort"] = target_port
        last["processPid"] = proc.pid
    last.update({"ok": ok, "pid": int(last.get("pid") or proc.pid), "port": port})
    from .reverse_context import update_browser_session
    update_browser_session(ok=ok, session_port=port, target_port=target_port, pid=proc.pid)
    return last


def stop_session(*, pid_file: Any = CDP_SESSION_PID_FILE) -> dict[str, Any]:
    try:
        path = Path(pid_file)
        old = int(path.read_text().strip())
        if pid_alive(old):
            os.kill(old, signal.SIGTERM)
            time.sleep(0.1)
        path.unlink(missing_ok=True)
        return {"ok": True, "pid": old}
    except FileNotFoundError:
        return {"ok": True, "skipped": True, "reason": "pid_file_missing"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def attach(
    target_id: str = "",
    *,
    domains: list[str] | None = None,
    filter_text: str = "",
    port: int = CDP_SESSION_PORT,
    target_port: int = BRIDGE_PORT,
) -> dict[str, Any]:
    ensure_session(port=port, target_port=target_port)
    return _http_json(
        port,
        "/attach",
        method="POST",
        payload={"targetId": target_id, "domains": domains or ["Network"], "filter": filter_text},
    )


def detach(target_id: str, *, port: int = CDP_SESSION_PORT) -> dict[str, Any]:
    return _http_json(port, "/detach", method="POST", payload={"targetId": target_id})


def events(
    *, target_id: str = "", since: int = 0, domain: str = "", limit: int = 200, port: int = CDP_SESSION_PORT
) -> dict[str, Any]:
    query = urllib.parse.urlencode({"targetId": target_id, "since": since, "domain": domain, "limit": limit})
    return _http_json(port, f"/events?{query}")


def command(
    target_id: str, method: str, params: dict[str, Any] | None = None, *, port: int = CDP_SESSION_PORT
) -> dict[str, Any]:
    return _http_json(
        port, "/command", method="POST", payload={"targetId": target_id, "method": method, "params": params or {}}
    )


def intercept(
    target_id: str, *, enabled: bool, patterns: list[dict[str, Any]] | None = None, port: int = CDP_SESSION_PORT
) -> dict[str, Any]:
    return _http_json(
        port,
        "/intercept",
        method="POST",
        payload={"targetId": target_id, "enabled": enabled, "patterns": patterns or []},
    )


def pending(*, target_id: str = "", port: int = CDP_SESSION_PORT) -> dict[str, Any]:
    query = urllib.parse.urlencode({"targetId": target_id})
    return _http_json(port, f"/pending?{query}")
