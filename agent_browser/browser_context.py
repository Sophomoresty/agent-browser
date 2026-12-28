"""Browser-level CDP with exact context ownership and positive cleanup confirmation."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

from agent_browser import cdp
from agent_browser import context_store as store
from agent_browser.context_store import ContextError


def endpoint(port: int) -> str:
    return endpoint_path(port, cdp.version(port))


def endpoint_path(port: int, info: dict | None) -> str:
    value = info.get("webSocketDebuggerUrl") if isinstance(info, dict) else None
    try:
        url = urlsplit(value if isinstance(value, str) else "")
        valid = (
            url.scheme == "ws"
            and url.hostname in ("127.0.0.1", "localhost", "::1")
            and url.port == port
            and url.path.startswith("/devtools/browser/")
            and url.path.count("/") == 3
            and url.path.rsplit("/", 1)[1]
            and not (url.username or url.password or url.query or url.fragment)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ContextError("browser_endpoint_unavailable", port=port)
    return url.path


class Browser(cdp.Connection):
    """One connection per active lease permits Chrome to reap it on unexpected disconnect."""

    def ids(self) -> set[str]:
        ids = self.call("Target.getBrowserContexts").get("browserContextIds")
        if (
            not isinstance(ids, list)
            or not all(isinstance(cid, str) and cid for cid in ids)
            or len(ids) != len(set(ids))
        ):
            raise ContextError("context_list_unavailable")
        return set(ids)

    def targets(self) -> dict[str, dict]:
        rows = self.call("Target.getTargets").get("targetInfos")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict)
            or not isinstance(row.get("targetId"), str)
            or not row["targetId"]
            or not row.get("type")
            or (row["type"] == "page" and not row.get("browserContextId"))
            for row in rows
        ):
            raise ContextError("context_targets_unavailable")
        keyed = {row["targetId"]: row for row in rows}
        if len(keyed) != len(rows):
            raise ContextError("context_targets_unavailable")
        return keyed


@contextmanager
def browser(port: int):
    client = Browser(port, endpoint(port))
    try:
        yield client
    finally:
        client.close()


def pages(targets: dict, context_id: str) -> set[str]:
    return {
        tid for tid, info in targets.items() if info.get("browserContextId") == context_id and info["type"] == "page"
    }


def dispose(row: sqlite3.Row, *, reason: str = "explicit") -> dict:
    """Never infer success from a CDP acknowledgement or a missing HTTP endpoint."""
    port, cid = row["port"], row["context_id"]
    closed: set[str] = set()
    store.closing(row)
    if endpoint(port) != row["browser_id"]:
        reason = "browser_replaced"
    else:
        client = Browser(port, row["browser_id"])
        try:
            if cid in client.ids():
                closed = pages(client.targets(), cid)
                try:
                    client.call("Target.disposeBrowserContext", browserContextId=cid)
                except ContextError:
                    # Reconcile a lost acknowledgement using a fresh connection. Never replay here.
                    client.close()
                    client = Browser(port, row["browser_id"])
                if cid in client.ids():
                    raise ContextError("context_disposal_unconfirmed", contextId=cid)
            else:
                reason = "already_gone"
        finally:
            client.close()
    removed = store.forget(row)
    return {
        "contextId": cid,
        "disposed": True,
        "reason": reason,
        "closedTabs": sorted(closed),
        "leasesRemoved": len(removed),
    }


def check(row: sqlite3.Row, *, target_id: str = "") -> None:
    """Under session_guard: fence old ports, expired leases and changed target membership."""
    port, cid = row["port"], row["context_id"]
    if row["error"]:
        raise ContextError(row["error"], contextId=cid)
    if time.time() - row["updated_at"] >= row["ttl_sec"]:
        result = dispose(row, reason="idle")
        raise ContextError("context_expired", **result)
    if endpoint(port) != row["browser_id"]:
        store.forget(row)
        raise ContextError("context_browser_replaced", contextId=cid)
    client = Browser(port, row["browser_id"])
    try:
        if cid not in client.ids():
            store.forget(row)
            raise ContextError("context_gone", contextId=cid)
        if target_id and target_id not in pages(client.targets(), cid):
            raise ContextError("target_context_mismatch", targetId=target_id, contextId=cid)
    finally:
        client.close()


def new_page(port: int, context_id: str) -> dict:
    """Create a blank background target, prove membership before any real URL is sent."""
    row = store.require(context_id, port)
    client = Browser(port, row["browser_id"])
    try:
        target_id = client.call(
            "Target.createTarget", url="about:blank", background=True, focus=False, browserContextId=context_id
        ).get("targetId")
        if not isinstance(target_id, str) or target_id not in pages(client.targets(), context_id):
            raise ContextError("context_page_unconfirmed", contextId=context_id)
        return {"ok": True, "tab": {"id": target_id, "url": "about:blank", "title": "", "type": "page"}}
    finally:
        client.close()


def after_close(row: sqlite3.Row) -> dict:
    """An opener may be gone while its popup is still live."""
    client = Browser(row["port"], row["browser_id"])
    try:
        if pages(client.targets(), row["context_id"]):
            return {"contextId": row["context_id"], "disposed": False}
    finally:
        client.close()
    return dispose(row, reason="last_page")


def in_use(port: int) -> bool:
    """Protect live and in-flight creations, including those owned by a different session."""
    from agent_browser import state_db

    if not state_db.STATE_DB_FILE.is_file():
        return False
    with state_db.read_connection() as conn:
        rows = conn.execute("SELECT * FROM context_leases WHERE port=?", (port,)).fetchall()
    if not rows:
        return False
    if any(not r["context_id"] and time.time() - r["updated_at"] <= store.START_TIMEOUT for r in rows):
        return True
    try:
        with browser(port) as client:
            active = client.ids()
    except ContextError:
        return True
    return any(r["context_id"] in active for r in rows)


def reconcile_disconnected(port: int) -> None:
    """Drop abandoned leases after Chrome confirms that their contexts are gone."""
    from agent_browser import state_db

    with state_db.read_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM context_leases WHERE port=? AND context_id IS NOT NULL "
            "AND (error='context_closing' OR updated_at + ttl_sec <= ?)",
            (port, time.time()),
        ).fetchall()
    if not rows:
        return
    # disposeOnDetach closes the context when a keeper loses its connection.
    # A timeout, invalid inventory or a still-live ID cannot prove disposal.
    with browser(port) as client:
        active = client.ids()
    for row in rows:
        if row["context_id"] in active:
            continue
        with store.session_guard(row["session_id"], blocking=False):
            store.forget(row)


def inventory(port: int) -> tuple[dict[str, dict], set[str]]:
    with browser(port) as client:
        # Take target snapshot first, then classify the non-default contexts.
        return client.targets(), client.ids()
