"""Stop the tool-owned Chrome after its last lease has gone idle."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import state_db
from .config import CHROME_PORT, STATE_DIR

POLL = 1.0
DEFAULT_IDLE_SECONDS = 60.0
START_TIMEOUT = 15.0


def idle_seconds() -> float:
    raw = os.environ.get("AB_MANAGED_IDLE_SHUTDOWN", str(DEFAULT_IDLE_SECONDS))
    try:
        value = float(raw)
    except ValueError:
        value = DEFAULT_IDLE_SECONDS
    return max(0.0, value) if math.isfinite(value) else DEFAULT_IDLE_SECONDS


def _marker(instance_port: int | None = None) -> Path:
    if instance_port is None:
        return STATE_DIR / "managed-chrome-activity"
    return STATE_DIR / f"instance-{int(instance_port)}-activity"


def touch(instance_port: int | None = None) -> None:
    """Record a command boundary without writing browser or user state."""
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    _marker(instance_port).touch(mode=0o600, exist_ok=True)


@contextmanager
def command_guard(instance_port: int | None = None, *, record: bool = False, exclusive: bool = False):
    """Allow concurrent page commands, but exclude shutdown until leases are published."""
    if os.name != "posix":
        yield
        return
    import fcntl

    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(_marker(instance_port), os.O_CREAT | os.O_RDWR, 0o600), "r+b") as activity:
        fcntl.flock(activity, fcntl.LOCK_EX | fcntl.LOCK_NB if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            if record:
                os.utime(activity.fileno(), None)


def _start(chrome_port: int, bridge_port: int, *, named: bool = False) -> None:
    if os.name != "posix":
        return
    import fcntl

    lock_path = STATE_DIR / ("instance-reaper.lock" if named else "managed-chrome-reaper.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock_path.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not named:
                touch()
            return
        root = str(Path(__file__).resolve().parents[1])
        bootstrap = "import sys; sys.path.insert(0, sys.argv[1]); "
        if named:
            bootstrap += "from agent_browser.instance_reaper import run; run(int(sys.argv[2]))"
            args = [str(lock.fileno())]
        else:
            bootstrap += "from agent_browser.bridge_reaper import run; run(int(sys.argv[2]), int(sys.argv[3]))"
            args = [str(chrome_port), str(bridge_port)]
        env = {
            "AGENT_BROWSER_STATE_DIR": str(STATE_DIR.resolve()),
            "AB_SESSION_ID": "instance-reaper" if named else "managed-chrome-reaper",
            "PATH": os.defpath,
            "NO_PROXY": "127.0.0.1,localhost",
        }
        for key in (
            "HOME",
            "AB_MANAGED_IDLE_SHUTDOWN",
            "AGENT_BROWSER_CHROME_PORT",
            "AB_PRIMARY_LEASE_TTL",
            "AB_SECONDARY_LEASE_TTL",
        ):
            if key in os.environ:
                env[key] = os.environ[key]
        subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", bootstrap, root, *args],
            cwd=STATE_DIR,
            env=env,
            start_new_session=True,
            pass_fds=(lock.fileno(),),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def schedule(chrome_port: int = CHROME_PORT, bridge_port: int | None = None) -> None:
    """Start one on-demand watcher. It exits as soon as Chrome is stopped."""
    touch()
    _start(chrome_port, bridge_port or chrome_port)


def schedule_instances() -> None:
    """One on-demand worker for the whole named-instance registry."""
    _start(0, 0, named=True)


def _has_leases(chrome_port: int, bridge_port: int) -> bool:
    # Direct CDP and the HTTP bridge address one browser. Check both routes
    # and both kinds of ownership in a single SQLite snapshot.
    try:
        with state_db.read_connection() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM leases WHERE port IN (?, ?) UNION ALL "
                    "SELECT 1 FROM context_leases WHERE port IN (?, ?) LIMIT 1",
                    (chrome_port, bridge_port, chrome_port, bridge_port),
                ).fetchone()
                is not None
            )
    except Exception:
        # A locked or damaged state DB is a stop condition. Never kill Chrome
        # while ownership cannot be established.
        return True


def _reap_expired(port: int) -> bool:
    try:
        from .browser_context import reconcile_disconnected
        from .target_lifecycle import gc_orphan_leases

        reconcile_disconnected(port)
        return bool(gc_orphan_leases(port, owner=None)["ok"])
    except Exception:
        # The next normal CLI observation can retry cleanup. Ownership errors
        # must never turn into an unconditional process kill.
        return False


def _stop_if_idle(chrome_port: int, bridge_port: int, stamp: float) -> bool:
    import fcntl

    from .bridge_chrome import _terminate_stale_managed_chrome, stop_shim

    # A command may have started or finished since the initial lease check.
    # Recheck both ownership and activity while excluding new acquisitions.
    with _marker().open("r+b") as activity:
        try:
            fcntl.flock(activity, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        if os.fstat(activity.fileno()).st_mtime > stamp or _has_leases(chrome_port, bridge_port):
            return False
        _terminate_stale_managed_chrome(chrome_port)
        stop_shim(bridge_port)
        return True


def run(chrome_port: int, bridge_port: int) -> None:
    """Watch the dedicated managed port and terminate it after idle ownership."""
    marker = _marker()
    if not marker.parent.exists():
        return
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if not marker.parent.exists():
            return
        try:
            if state_db.STATE_DB_FILE.exists() or marker.exists():
                break
        except OSError:
            pass
        time.sleep(POLL)
    ports = tuple(dict.fromkeys((chrome_port, bridge_port)))
    idle_since: float | None = 0.0
    while True:
        if not marker.parent.exists():
            return
        try:
            with command_guard(exclusive=True):
                for port in ports:
                    _reap_expired(port)
        except BlockingIOError:
            time.sleep(POLL)
            continue
        if _has_leases(chrome_port, bridge_port):
            idle_since = None
            time.sleep(POLL)
            continue
        # Expiry and session/context cleanup can remove the last lease
        # without explicitly touching the managed browser activity marker.
        if idle_since is None:
            idle_since = time.time()
        try:
            stamp = max(idle_since, marker.stat().st_mtime)
        except OSError:
            stamp = time.time()
        remaining = idle_seconds() - max(0.0, time.time() - stamp)
        if remaining > 0:
            time.sleep(min(POLL, remaining))
            continue
        try:
            if _stop_if_idle(chrome_port, bridge_port, stamp):
                return
        except FileNotFoundError:
            return
        time.sleep(POLL)
