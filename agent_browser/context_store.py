"""Durable BrowserContext leases. SQLite is the authority, never a guessed Chrome tab."""

from __future__ import annotations

import os
import sqlite3
import time
import uuid
import zlib
from contextlib import contextmanager, suppress

from agent_browser import state_db as db
from agent_browser.config import SESSION_ID

DEFAULT_TTL = 1800
START_TIMEOUT = 12


class ContextError(RuntimeError):
    def __init__(self, code: str, **data):
        super().__init__(code)
        self.code = code
        self.data = data


@contextmanager
def session_guard(session: str = SESSION_ID, *, blocking: bool = True):
    """One in-flight operation per session, including expiry. The OS releases a crashed caller."""
    if os.name != "posix":
        if not blocking:
            raise ContextError("context_keeper_requires_posix")
        yield
        return
    import fcntl

    # One byte range per session. A collision only serializes two sessions.
    pos = zlib.crc32(session.encode())
    with (db.STATE_DIR / "session.lock").open("a+b") as lock:
        fcntl.lockf(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB), 1, pos)
        yield


def owned(port: int | None = None, *, session: str = SESSION_ID) -> list[sqlite3.Row]:
    with db.read_connection() as conn:
        return conn.execute(
            "SELECT * FROM context_leases WHERE session_id=? AND context_id IS NOT NULL AND (? IS NULL OR port=?)",
            (session, port, port),
        ).fetchall()


def require(context_id: str, port: int, *, session: str = SESSION_ID) -> sqlite3.Row:
    with db.read_connection() as conn:
        row = conn.execute(
            "SELECT * FROM context_leases WHERE context_id=? AND session_id=? AND port=?",
            (context_id, session, port),
        ).fetchone()
    if not row:
        raise ContextError("context_lease_mismatch", contextId=context_id, port=port)
    return row


def notify_keeper() -> None:
    """Signal only committed changes. The periodic page check also covers a missed event."""
    with suppress(OSError):
        os.utime(db.STATE_DIR / "context-keeper.lock", follow_symlinks=False)


def pending(port: int, browser_id: str, ttl: int) -> str:
    lease = uuid.uuid4().hex
    with db.transaction() as conn:
        now = time.time()
        conn.execute(
            "INSERT OR IGNORE INTO sessions(session_id,created_at,updated_at) VALUES(?,?,?)", (SESSION_ID, now, now)
        )
        conn.execute(
            "DELETE FROM context_leases WHERE context_id IS NULL AND updated_at<?", (time.time() - START_TIMEOUT,)
        )
        conn.execute(
            "INSERT INTO context_leases(lease_id, session_id, port, browser_id, updated_at, ttl_sec) VALUES(?,?,?,?,?,?)",
            (lease, SESSION_ID, port, browser_id, time.time(), ttl),
        )
    return lease


def cancel(lease: str) -> None:
    with db.transaction() as conn:
        conn.execute("DELETE FROM context_leases WHERE lease_id=? AND context_id IS NULL", (lease,))


def publish(lease: str, *, context_id: str | None = None, error: str = "") -> bool:
    with db.transaction() as conn:
        return (
            conn.execute(
                "UPDATE context_leases SET context_id=?,error=?,updated_at=? "
                "WHERE lease_id=? AND context_id IS NULL AND error=''",
                (context_id, error, time.time(), lease),
            ).rowcount
            == 1
        )


def refresh(row: sqlite3.Row) -> None:
    with db.transaction() as conn:
        conn.execute(
            "UPDATE context_leases SET updated_at=? WHERE lease_id=? AND context_id=? AND error=''",
            (time.time(), row["lease_id"], row["context_id"]),
        )


def closing(row: sqlite3.Row) -> None:
    with db.transaction() as conn:
        changed = conn.execute(
            "UPDATE context_leases SET error='context_closing' WHERE lease_id=? AND session_id=? AND port=? AND context_id=?",
            (row["lease_id"], row["session_id"], row["port"], row["context_id"]),
        )
        if not changed.rowcount:
            raise ContextError("context_lease_changed")


def reconcile_pages(row: sqlite3.Row, live: set[str]) -> None:
    """Under session_guard, release only disappeared children of this exact group."""
    with db.read_connection() as conn:
        leases = conn.execute(
            "SELECT lease_id, target_id, owner FROM leases WHERE session_id=? AND port=? AND context_id=?",
            (row["session_id"], row["port"], row["context_id"]),
        ).fetchall()
    for lease in leases:
        if lease["target_id"] not in live:
            db.remove_lease(
                lease_id=lease["lease_id"], target_id=lease["target_id"], owner=lease["owner"], port=row["port"]
            )


def forget(row: sqlite3.Row) -> list[str]:
    """Called only after proving disappearance or browser replacement. One atomic purge."""
    scope = (row["session_id"], row["port"], row["context_id"])
    with db.transaction() as conn:
        if not conn.execute(
            "DELETE FROM context_leases WHERE session_id=? AND port=? AND context_id=? AND lease_id=?",
            (*scope, row["lease_id"]),
        ).rowcount:
            raise ContextError("context_lease_changed")
        targets = conn.execute(
            "DELETE FROM leases WHERE session_id=? AND port=? AND context_id=? RETURNING target_id", scope
        ).fetchall()
        for (tid,) in targets:
            conn.execute("DELETE FROM owned_tabs WHERE session_id=? AND target_id=?", (row["session_id"], tid))
            db.clear_target_refs(conn, row["session_id"], row["port"], tid, row["context_id"])
    notify_keeper()
    return [r[0] for r in targets]


def reconcile_browser(port: int, *, current_id: str | None) -> None:
    """Under the exclusive port guard, pass None only after proving the browser exited."""
    with db.read_connection() as conn:
        rows = conn.execute("SELECT * FROM context_leases WHERE port=?", (port,)).fetchall()
    for row in rows:
        if row["browser_id"] == current_id:
            # The keeper owns published contexts. Only an abandoned creation
            # may expire here, using the same deadline as pending() and the keeper.
            if row["context_id"] or time.time() - row["updated_at"] <= START_TIMEOUT:
                continue
        if not row["context_id"]:
            cancel(row["lease_id"])
            continue
        try:
            forget(row)
        except ContextError as exc:
            # The keeper can independently confirm replacement and win the delete.
            if exc.code != "context_lease_changed":
                raise
