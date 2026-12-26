from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent_browser.config import (
    AB_SECONDARY_LEASE_TTL,
    BRIDGE_PORT,
    MAX_OWNED_TABS,
    SESSION_ID,
    STATE_DB_FILE,
    STATE_DIR,
)

SCHEMA_VERSION = 3
USER_CHROME_STATE_KIND = "agent-browser-user-chrome"
_MIGRATION_STATE_KIND = "tmwd"


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_load(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def connect() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    last_error: sqlite3.OperationalError | None = None
    for attempt in range(8):
        connection = sqlite3.connect(STATE_DB_FILE, timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=15000")
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA foreign_keys=ON")
            _ensure_schema(connection)
            return connection
        except sqlite3.OperationalError as exc:
            connection.close()
            last_error = exc
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            time.sleep(min(0.01 * (2**attempt), 0.5))
    raise last_error or sqlite3.OperationalError("unable to initialize state database")


@contextmanager
def read_connection() -> Iterator[sqlite3.Connection]:
    connection = connect()
    try:
        yield connection
    finally:
        connection.close()


def _ensure_schema(connection: sqlite3.Connection) -> None:
    # The version marker is written last. Normal reads, including the idle
    # context keeper, must not rewrite every index and lease in the database.
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        version = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if version and int(version[0]) >= SCHEMA_VERSION:
            return
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            source TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS session_state (
            session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            value_json TEXT NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (session_id, kind),
            FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS events (
            session_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY (session_id, seq),
            FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS context_leases (
            lease_id TEXT PRIMARY KEY,
            context_id TEXT UNIQUE,
            session_id TEXT NOT NULL REFERENCES sessions(session_id),
            port INTEGER NOT NULL,
            browser_id TEXT NOT NULL,
            updated_at REAL NOT NULL,
            ttl_sec REAL NOT NULL CHECK(ttl_sec > 0),
            error TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS context_owner_idx ON context_leases(session_id, port);
        CREATE TABLE IF NOT EXISTS leases (
            lease_id TEXT PRIMARY KEY,
            target_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            session_id TEXT NOT NULL,
            port INTEGER NOT NULL DEFAULT 0,
            context_id TEXT NOT NULL DEFAULT '',
            purpose TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'secondary',
            policy TEXT NOT NULL,
            url TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            owner_ppid INTEGER NOT NULL DEFAULT 0,
            owner_ppid_start INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            ttl_sec REAL NOT NULL DEFAULT 0,
            protected INTEGER NOT NULL DEFAULT 0,
            UNIQUE(target_id, purpose)
        );
        CREATE INDEX IF NOT EXISTS leases_owner_idx ON leases(owner, updated_at DESC);
        CREATE INDEX IF NOT EXISTS leases_target_idx ON leases(target_id);
        CREATE TABLE IF NOT EXISTS owned_tabs (
            target_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL DEFAULT '',
            position INTEGER NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS legacy_targets (
            target_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            discovered_at REAL NOT NULL,
            adopted_at REAL
        );
        """
    )
    owned_columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(owned_tabs)").fetchall()}
    if "session_id" not in owned_columns:
        try:
            connection.execute("ALTER TABLE owned_tabs ADD COLUMN session_id TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise
    lease_columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(leases)").fetchall()}
    if "port" not in lease_columns:
        try:
            connection.execute("ALTER TABLE leases ADD COLUMN port INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise
    if "context_id" not in lease_columns:
        try:
            connection.execute("ALTER TABLE leases ADD COLUMN context_id TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise
    connection.execute("UPDATE leases SET port=? WHERE port=0", (BRIDGE_PORT,))

    # V2 briefly allowed one lease per target/purpose. Collapse that state to
    # the newest lease before enforcing the intended one-owner-per-target rule.
    connection.execute(
        """DELETE FROM leases AS older
           WHERE EXISTS (
             SELECT 1 FROM leases AS newer
             WHERE newer.target_id=older.target_id
               AND (newer.updated_at > older.updated_at
                    OR (newer.updated_at=older.updated_at AND newer.rowid > older.rowid))
           )"""
    )
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS leases_target_unique_idx ON leases(target_id)")
    connection.execute(
        """UPDATE owned_tabs
           SET session_id=COALESCE(
             (SELECT leases.session_id FROM leases
              WHERE leases.target_id=owned_tabs.target_id LIMIT 1), ''
           )
           WHERE session_id=''"""
    )
    connection.execute("CREATE INDEX IF NOT EXISTS owned_tabs_session_idx ON owned_tabs(session_id, position)")
    connection.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(SCHEMA_VERSION),),
    )


@contextmanager
def transaction(*, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    connection = connect()
    try:
        connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        yield connection
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()


def register_session(session_id: str = SESSION_ID, source: str = "") -> None:
    now = time.time()
    with transaction() as connection:
        connection.execute(
            "INSERT INTO sessions(session_id, source, created_at, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET source=CASE WHEN excluded.source='' THEN source ELSE excluded.source END, updated_at=excluded.updated_at",
            (session_id, source, now, now),
        )


def get_meta(key: str) -> str | None:
    with read_connection() as connection:
        row = connection.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row else None


def set_meta(key: str, value: str) -> None:
    with transaction() as connection:
        connection.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def read_session_state(kind: str, default: Any) -> Any:
    register_session()
    with read_connection() as connection:
        row = connection.execute(
            "SELECT value_json FROM session_state WHERE session_id=? AND kind=?", (SESSION_ID, kind)
        ).fetchone()
    return _json_load(row[0], default) if row else default


def user_state(session_id: str = SESSION_ID) -> dict:
    """Inspect Agent Browser user Chrome leases without creating an observer."""
    if not STATE_DB_FILE.is_file():
        return {}
    with inspection() as connection:
        row = connection.execute(
            "SELECT value_json FROM session_state WHERE session_id=? AND kind=?", (session_id, USER_CHROME_STATE_KIND)
        ).fetchone()
        if row is None:
            row = connection.execute(
                "SELECT value_json FROM session_state WHERE session_id=? AND kind=?",
                (session_id, _MIGRATION_STATE_KIND),
            ).fetchone()
    return json.loads(row[0]) if row else {}


def write_session_state(kind: str, value: Any) -> None:
    now = time.time()
    with transaction() as connection:
        connection.execute(
            "INSERT INTO sessions(session_id, created_at, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at",
            (SESSION_ID, now, now),
        )
        connection.execute(
            "INSERT INTO session_state(session_id,kind,value_json,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(session_id,kind) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (SESSION_ID, kind, _json_dump(value), now),
        )


def append_event(kind: str, payload: dict[str, Any] | None = None) -> int:
    now = time.time()
    with transaction() as connection:
        connection.execute(
            "INSERT INTO sessions(session_id, created_at, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at",
            (SESSION_ID, now, now),
        )
        row = connection.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE session_id=?", (SESSION_ID,)
        ).fetchone()
        seq = int(row[0])
        connection.execute(
            "INSERT INTO events(session_id,seq,kind,payload_json,created_at) VALUES(?,?,?,?,?)",
            (SESSION_ID, seq, kind, _json_dump(payload or {}), now),
        )
        connection.execute(
            "DELETE FROM events WHERE session_id=? AND seq <= ?",
            (SESSION_ID, max(seq - 2000, 0)),
        )
    return seq


def read_events() -> dict[str, Any]:
    with read_connection() as connection:
        rows = connection.execute(
            "SELECT seq,kind,payload_json FROM events WHERE session_id=? ORDER BY seq", (SESSION_ID,)
        ).fetchall()
    events = [{"seq": int(row["seq"]), "kind": row["kind"], **_json_load(row["payload_json"], {})} for row in rows]
    return {"seq": events[-1]["seq"] if events else 0, "events": events}


def events_since(seq: int) -> list[dict[str, Any]]:
    with read_connection() as connection:
        rows = connection.execute(
            "SELECT seq,kind,payload_json FROM events WHERE session_id=? AND seq>? ORDER BY seq",
            (SESSION_ID, int(seq or 0)),
        ).fetchall()
    return [{"seq": int(row["seq"]), "kind": row["kind"], **_json_load(row["payload_json"], {})} for row in rows]


def read_owned_tabs(session_id: str = SESSION_ID) -> list[str]:
    with read_connection() as connection:
        rows = connection.execute(
            "SELECT target_id FROM owned_tabs WHERE session_id=? ORDER BY position, updated_at",
            (session_id,),
        ).fetchall()
    return [str(row[0]) for row in rows]


def write_owned_tabs(values: list[str], session_id: str = SESSION_ID) -> None:
    ordered = list(dict.fromkeys(str(value) for value in values if str(value)))
    now = time.time()
    with transaction() as connection:
        connection.execute(
            "INSERT INTO sessions(session_id, created_at, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at",
            (session_id, now, now),
        )
        connection.execute("DELETE FROM owned_tabs WHERE session_id=?", (session_id,))
        connection.executemany(
            "INSERT INTO owned_tabs(target_id,session_id,position,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(target_id) DO UPDATE SET position=excluded.position, updated_at=excluded.updated_at "
            "WHERE owned_tabs.session_id=excluded.session_id",
            [(target_id, session_id, index, now) for index, target_id in enumerate(ordered)],
        )


def add_owned_tabs(values: list[str], session_id: str = SESSION_ID) -> None:
    added = list(dict.fromkeys(str(value) for value in values if str(value)))
    if not added:
        return
    now = time.time()
    with transaction() as connection:
        connection.execute(
            "INSERT INTO sessions(session_id, created_at, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at",
            (session_id, now, now),
        )
        row = connection.execute(
            "SELECT COALESCE(MAX(position),-1) FROM owned_tabs WHERE session_id=?",
            (session_id,),
        ).fetchone()
        start = int(row[0]) + 1
        connection.executemany(
            "INSERT INTO owned_tabs(target_id,session_id,position,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(target_id) DO UPDATE SET updated_at=excluded.updated_at "
            "WHERE owned_tabs.session_id=excluded.session_id",
            [(target_id, session_id, start + index, now) for index, target_id in enumerate(added)],
        )


def _lease_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "leaseId": row["lease_id"],
        "targetId": row["target_id"],
        "owner": row["owner"],
        "sessionId": row["session_id"],
        "port": int(row["port"]),
        **({"contextId": row["context_id"]} if row["context_id"] else {}),
        "purpose": row["purpose"],
        "role": row["role"],
        "policy": row["policy"],
        "url": row["url"],
        "title": row["title"],
        "ownerPpid": int(row["owner_ppid"]),
        "ownerPpidStart": int(row["owner_ppid_start"]),
        "createdAt": float(row["created_at"]),
        "updatedAt": float(row["updated_at"]),
        "ttlSec": float(row["ttl_sec"]),
        "protected": bool(row["protected"]),
    }


def read_leases(*, owner: str | None = None, target_id: str | None = None, port: int | None = None) -> dict[str, Any]:
    filters = {"owner": owner, "target_id": target_id, "port": port}
    params = {key: value for key, value in filters.items() if value is not None}
    where = " WHERE " + " AND ".join(f"{key}=:{key}" for key in params) if params else ""
    with read_connection() as connection:
        rows = connection.execute("SELECT * FROM leases" + where + " ORDER BY created_at, lease_id", params).fetchall()
    return {"version": SCHEMA_VERSION, "leases": [_lease_from_row(row) for row in rows]}


def touch_lease(lease_id: str, owner: str) -> dict[str, Any] | None:
    now = time.time()
    with transaction() as connection:
        connection.execute(
            "UPDATE leases SET updated_at=? WHERE lease_id=? AND owner=?",
            (now, lease_id, owner),
        )
        row = connection.execute(
            "SELECT * FROM leases WHERE lease_id=? AND owner=?",
            (lease_id, owner),
        ).fetchone()
        if row:
            connection.execute(
                "UPDATE sessions SET updated_at=? WHERE session_id=?",
                (now, str(row["session_id"])),
            )
    return _lease_from_row(row) if row else None


def upsert_lease(lease: dict[str, Any]) -> dict[str, Any]:
    owner = str(lease.get("owner") or "")
    session_id = str(lease.get("sessionId") or owner.removeprefix("session-") or SESSION_ID)
    lease_id = str(lease.get("leaseId") or "")
    target_id = str(lease.get("targetId") or "")
    port = int(lease.get("port") or BRIDGE_PORT)
    context_id = str(lease.get("contextId") or "")
    if not lease_id or not target_id or not owner:
        raise ValueError("leaseId, targetId, and owner are required")
    with transaction() as connection:
        now = time.time()
        connection.execute(
            "INSERT INTO sessions(session_id, created_at, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at",
            (session_id, now, now),
        )
        existing = connection.execute(
            "SELECT lease_id,owner,port,context_id FROM leases WHERE target_id=?",
            (target_id,),
        ).fetchone()
        if existing and str(existing["owner"]) != owner:
            raise RuntimeError(f"target_owned_by_other_session:{existing['owner']}:{target_id}")
        if existing and existing["port"] != port:
            raise RuntimeError(f"target_port_conflict:{existing['port']}:{port}:{target_id}")
        if existing and existing["context_id"] != context_id:
            raise RuntimeError("target_context_mismatch")
        if (
            context_id
            and not connection.execute(
                "SELECT 1 FROM context_leases WHERE context_id=? AND session_id=? AND port=? AND error=''",
                (context_id, session_id, port),
            ).fetchone()
        ):
            raise RuntimeError("context_lease_mismatch")
        if connection.execute(
            "SELECT 1 FROM leases WHERE lease_id=? AND target_id<>?", (lease_id, target_id)
        ).fetchone():
            raise RuntimeError("target_lease_conflict")
        if existing is None:
            owner_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM leases WHERE session_id=?",
                    (session_id,),
                ).fetchone()[0]
            )
            if owner_count >= MAX_OWNED_TABS:
                raise RuntimeError(f"tab_capacity_exhausted:{MAX_OWNED_TABS}")
        if str(lease.get("role") or "secondary") == "primary":
            connection.execute(
                """UPDATE leases
                   SET role='secondary', policy='primary-demoted',
                       ttl_sec=CASE WHEN context_id='' THEN ? ELSE ttl_sec END, updated_at=?
                   WHERE session_id=? AND port=? AND context_id=? AND role='primary' AND target_id<>?""",
                (AB_SECONDARY_LEASE_TTL, now, session_id, port, context_id, target_id),
            )
        connection.execute(
            "DELETE FROM leases WHERE target_id=? AND lease_id<>?",
            (target_id, lease_id),
        )
        connection.execute(
            """INSERT INTO leases(
                lease_id,target_id,owner,session_id,port,context_id,purpose,role,policy,url,title,
                owner_ppid,owner_ppid_start,created_at,updated_at,ttl_sec,protected
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(lease_id) DO UPDATE SET
                target_id=excluded.target_id, owner=excluded.owner, session_id=excluded.session_id,
                port=excluded.port, purpose=excluded.purpose, role=excluded.role, policy=excluded.policy,
                url=excluded.url, title=excluded.title, owner_ppid=excluded.owner_ppid,
                owner_ppid_start=excluded.owner_ppid_start, updated_at=excluded.updated_at,
                ttl_sec=excluded.ttl_sec, protected=excluded.protected""",
            (
                lease_id,
                target_id,
                owner,
                session_id,
                port,
                context_id,
                str(lease.get("purpose") or "general"),
                str(lease.get("role") or "secondary"),
                str(lease.get("policy") or "reuse"),
                str(lease.get("url") or ""),
                str(lease.get("title") or ""),
                int(lease.get("ownerPpid") or 0),
                int(lease.get("ownerPpidStart") or 0),
                float(lease.get("createdAt") or time.time()),
                float(lease.get("updatedAt") or time.time()),
                float(lease.get("ttlSec") or 0),
                int(bool(lease.get("protected"))),
            ),
        )
        stored = connection.execute(
            "SELECT * FROM leases WHERE lease_id=?",
            (lease_id,),
        ).fetchone()
    return _lease_from_row(stored)


def clear_target_refs(connection: sqlite3.Connection, session: str, port: int, tid: str, context: str = "") -> None:
    # A disappearing private page must never cause an implicit action on a
    # signed-in shared page. Keep only the lost scope, never stale DOM refs.
    where = "WHERE session_id=? AND kind IN ('refs', ?) AND json_extract(value_json, '$.targetId')=?"
    key = (session, f"refs:{port}", tid)
    if context:
        connection.execute(
            "UPDATE session_state SET value_json=?, updated_at=? " + where,
            (_json_dump({"contextGone": context}), time.time(), *key),
        )
    else:
        connection.execute("DELETE FROM session_state " + where, key)


def remove_lease(
    *,
    lease_id: str | None = None,
    target_id: str | None = None,
    owner: str | None = None,
    purpose: str | None = None,
    port: int | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if lease_id:
        clauses.append("lease_id=?")
        params.append(lease_id)
    if target_id:
        clauses.append("target_id=?")
        params.append(target_id)
    if not clauses:
        return []
    where = "(" + " AND ".join(clauses) + ")"
    if owner is not None:
        where += " AND owner=?"
        params.append(owner)
    if purpose is not None:
        where += " AND purpose=?"
        params.append(purpose)
    if port is not None:
        where += " AND port=?"
        params.append(int(port))
    with transaction() as connection:
        rows = connection.execute(f"SELECT * FROM leases WHERE {where}", params).fetchall()
        connection.execute(f"DELETE FROM leases WHERE {where}", params)
        for row in rows:
            sid, tid = row["session_id"], row["target_id"]
            connection.execute("DELETE FROM owned_tabs WHERE session_id=? AND target_id=?", (sid, tid))
            clear_target_refs(connection, sid, row["port"], tid, row["context_id"])
    return [_lease_from_row(row) for row in rows]


def import_legacy_targets(targets: list[dict[str, Any]]) -> int:
    now = time.time()
    with transaction() as connection:
        connection.executemany(
            "INSERT OR IGNORE INTO legacy_targets(target_id,source,metadata_json,discovered_at) VALUES(?,?,?,?)",
            [
                (str(item["targetId"]), str(item.get("source") or "v1"), _json_dump(item), now)
                for item in targets
                if item.get("targetId")
            ],
        )
        row = connection.execute("SELECT COUNT(*) FROM legacy_targets").fetchone()
    return int(row[0])


def legacy_target(target_id: str) -> dict[str, Any] | None:
    with read_connection() as connection:
        row = connection.execute(
            "SELECT target_id,source,metadata_json,discovered_at,adopted_at FROM legacy_targets WHERE target_id=?",
            (target_id,),
        ).fetchone()
    if not row:
        return None
    return {
        "targetId": row["target_id"],
        "source": row["source"],
        "metadata": _json_load(row["metadata_json"], {}),
        "discoveredAt": float(row["discovered_at"]),
        "adoptedAt": float(row["adopted_at"]) if row["adopted_at"] is not None else None,
    }


def mark_legacy_target_adopted(target_id: str) -> None:
    with transaction() as connection:
        connection.execute("UPDATE legacy_targets SET adopted_at=? WHERE target_id=?", (time.time(), target_id))


def list_sessions() -> list[dict[str, Any]]:
    with read_connection() as connection:
        rows = connection.execute(
            """SELECT s.session_id,s.source,s.created_at,s.updated_at,
               COUNT(l.lease_id) AS leases
               FROM sessions s LEFT JOIN leases l ON l.session_id=s.session_id
               GROUP BY s.session_id ORDER BY s.updated_at DESC"""
        ).fetchall()
    return [dict(row) for row in rows]


def delete_session(session_id: str, *, if_empty: bool = False) -> bool:
    with transaction() as connection:
        user = connection.execute(
            "SELECT value_json FROM session_state WHERE session_id=? AND kind IN (?,?)",
            (session_id, USER_CHROME_STATE_KIND, _MIGRATION_STATE_KIND),
        ).fetchone()
        if user and any(json.loads(user[0]).get("profiles", {}).values()):
            return False
        if connection.execute("SELECT 1 FROM context_leases WHERE session_id=?", (session_id,)).fetchone():
            return False
        if if_empty and connection.execute("SELECT 1 FROM leases WHERE session_id=?", (session_id,)).fetchone():
            return False
        connection.execute("DELETE FROM owned_tabs WHERE session_id=?", (session_id,))
        if not if_empty:
            connection.execute("DELETE FROM leases WHERE session_id=?", (session_id,))
        return connection.execute("DELETE FROM sessions WHERE session_id=?", (session_id,)).rowcount == 1


@contextmanager
def inspection() -> Iterator[sqlite3.Connection]:
    """Read existing WAL state without bootstrap, migration or session registration."""
    suffix = "?mode=ro" if Path(str(STATE_DB_FILE) + "-wal").exists() else "?mode=ro&immutable=1"
    connection = sqlite3.connect(STATE_DB_FILE.resolve().as_uri() + suffix, uri=True, timeout=2)
    try:
        yield connection
    finally:
        connection.close()


def observed_tabs(port: int, tabs: list[dict]) -> int:
    if not STATE_DB_FILE.exists():
        return 0
    ids = {t.get("id") or t.get("targetId") for t in tabs if t.get("type") == "page"}
    with inspection() as conn:
        rows = conn.execute("SELECT DISTINCT target_id FROM leases WHERE session_id=? AND port=?", (SESSION_ID, port))
        return sum(row[0] in ids for row in rows)


def database_info(*, readonly: bool = False) -> dict[str, Any]:
    if readonly and not STATE_DB_FILE.exists():
        return {"path": str(STATE_DB_FILE), "initialized": False}
    with inspection() if readonly else read_connection() as connection:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        journal = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
        if readonly and journal == "delete":
            # immutable readers report their own mode. SQLite's file-format read/write
            # versions (offsets 18 and 19) identify a checkpointed WAL database.
            with STATE_DB_FILE.open("rb") as source:
                if source.read(20)[18:20] == b"\x02\x02":
                    journal = "wal"
        tables = {
            name: int(connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
            for name in ("sessions", "leases", "context_leases", "owned_tabs", "events", "legacy_targets")
        }
    return {
        "path": str(Path(STATE_DB_FILE)),
        "schemaVersion": SCHEMA_VERSION,
        "journalMode": journal,
        "integrity": integrity,
        "counts": tables,
    }
