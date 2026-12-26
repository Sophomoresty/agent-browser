"""One on-demand keeper per state database. No network listener, cron job or persistent installation."""

from __future__ import annotations

import os
import select
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

from agent_browser import context_store as store
from agent_browser import state_db as db
from agent_browser.browser_context import Browser, dispose, endpoint, pages
from agent_browser.context_store import START_TIMEOUT, ContextError

POLL = 0.2
CHECK_PAGES = 3.0


def _start() -> None:
    if os.name != "posix":
        raise ContextError("context_keeper_requires_posix")
    import fcntl

    # Inherit the open file description so simultaneous creators start at most
    # one worker. Closing the launching process does not release the worker lock.
    with (db.STATE_DIR / "context-keeper.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            store.notify_keeper()
            return
        root = str(Path(__file__).resolve().parents[1])
        bootstrap = "import sys; sys.path.insert(0, sys.argv[1]); from agent_browser.context_keeper import run; run(int(sys.argv[2]))"
        env = {
            "AGENT_BROWSER_STATE_DIR": str(db.STATE_DIR.resolve()),
            "AB_SESSION_ID": "context-keeper",
            "PATH": os.defpath,
            "NO_PROXY": "127.0.0.1,localhost",
        }
        subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", bootstrap, root, str(lock.fileno())],
            cwd=db.STATE_DIR,
            env=env,
            start_new_session=True,
            pass_fds=(lock.fileno(),),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def create(port: int, ttl: int = store.DEFAULT_TTL) -> sqlite3.Row:
    lease = store.pending(port, endpoint(port), ttl)
    deadline = time.monotonic() + START_TIMEOUT
    try:
        with db.read_connection() as conn:
            next_start = 0.0
            while time.monotonic() < deadline:
                row = conn.execute("SELECT * FROM context_leases WHERE lease_id=?", (lease,)).fetchone()
                if not row or row["error"]:
                    raise ContextError(row["error"] if row else "context_request_lost")
                if row["context_id"]:
                    return row
                # A previous keeper can be exiting just as the request is inserted.
                if time.monotonic() >= next_start:
                    _start()
                    next_start = time.monotonic() + 0.5
                time.sleep(0.02)
        raise ContextError("context_create_timeout")
    finally:
        store.cancel(lease)


def _open(row: sqlite3.Row) -> Browser | None:
    """Publish only to the still-pending request. On any other path detach and let Chrome dispose."""
    lease, port = row["lease_id"], row["port"]
    client = None
    try:
        if endpoint(port) != row["browser_id"]:
            raise ContextError("context_browser_replaced")
        client = Browser(port, row["browser_id"])
        cid = client.call("Target.createBrowserContext", disposeOnDetach=True).get("browserContextId")
        if not isinstance(cid, str) or not cid or cid not in client.ids():
            raise ContextError("context_create_unconfirmed")
        if store.publish(lease, context_id=cid):
            published, client = client, None
            return published
    except ContextError as exc:
        store.publish(lease, error=exc.code)
    except sqlite3.IntegrityError:
        store.publish(lease, error="context_conflict")
    finally:
        if client:
            client.close()
    return None


def _sweep(conn: sqlite3.Connection, lease: str, client: Browser) -> bool:
    row = conn.execute("SELECT * FROM context_leases WHERE lease_id=?", (lease,)).fetchone()
    if not row:
        return False
    try:
        with store.session_guard(row["session_id"], blocking=False):
            # Read again after the lock. A just-finished operation may have renewed it.
            row = conn.execute("SELECT * FROM context_leases WHERE lease_id=?", (lease,)).fetchone()
            if not row:
                return False
            expired = time.time() - row["updated_at"] >= row["ttl_sec"]
            if not expired and not row["error"]:
                try:
                    live = pages(client.targets(), row["context_id"])
                except ContextError as exc:
                    from websockets.exceptions import ConnectionClosed

                    # Timeouts or incomplete inventory must not tear down a
                    # working group. Chrome reaps it only on a real disconnect.
                    if not isinstance(exc.__cause__, ConnectionClosed):
                        return True
                    raise
                if live:
                    store.reconcile_pages(row, live)
                    return True
            dispose(row, reason="idle" if expired else "empty")
            return False
    except BlockingIOError:
        return True
    except ContextError:
        # A dead socket is the cleanup boundary. Retain the durable record until
        # a new observation proves disposal or browser replacement.
        try:
            with store.session_guard(row["session_id"], blocking=False):
                fresh = conn.execute("SELECT * FROM context_leases WHERE lease_id=?", (lease,)).fetchone()
                if not fresh:
                    return False
                try:
                    different = endpoint(fresh["port"]) != fresh["browser_id"]
                except ContextError:
                    different = False
                if different:
                    store.forget(fresh)
                else:
                    store.closing(fresh)
        except BlockingIOError:
            return True
        return False


@contextmanager
def _wakeups(lock_fd: int):
    """On Darwin, a timestamp change wakes the owner without a socket or PID signalling."""
    if not hasattr(select, "kqueue"):
        yield lambda seconds: time.sleep(min(POLL, seconds))
        return
    with closing(select.kqueue()) as events:
        note = select.kevent(
            lock_fd,
            filter=select.KQ_FILTER_VNODE,
            flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
            fflags=select.KQ_NOTE_ATTRIB,
        )
        events.control([note], 0, 0)
        yield lambda seconds: events.control(None, 1, seconds)


def run(lock_fd: int) -> None:
    live: dict[str, Browser] = {}
    next_check: dict[str, float] = {}
    try:
        with db.read_connection() as conn, _wakeups(lock_fd) as wait:
            while True:
                rows = {r["lease_id"]: r for r in conn.execute("SELECT * FROM context_leases")}
                for lease, row in rows.items():
                    if row["context_id"]:
                        continue
                    if time.time() - row["updated_at"] > START_TIMEOUT:
                        store.cancel(lease)
                    elif not row["error"]:
                        client = _open(row)
                        if client:
                            live[lease] = client
                            next_check[lease] = time.monotonic() + CHECK_PAGES
                for lease, client in list(live.items()):
                    row = rows.get(lease)
                    if row and not row["context_id"]:
                        continue
                    if (
                        row
                        and not row["error"]
                        and time.monotonic() < next_check[lease]
                        and (time.time() - row["updated_at"] < row["ttl_sec"])
                    ):
                        continue
                    if row and _sweep(conn, lease, client):
                        next_check[lease] = time.monotonic() + CHECK_PAGES
                    else:
                        live.pop(lease).close()
                        next_check.pop(lease, None)
                if not live:
                    return
                # Wake on new requests and explicit disposal. Otherwise only
                # check the nearest expiry or inspect externally closed pages.
                now, wall = time.monotonic(), time.time()
                deadline = min(
                    min(next_check[key] - now, rows[key]["updated_at"] + rows[key]["ttl_sec"] - wall) for key in live
                )
                wait(max(POLL, deadline))
    finally:
        for client in live.values():
            client.close()
