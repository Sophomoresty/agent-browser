"""Per-session state isolation tests.

Regression for: multiple concurrent agents sharing one global state dir, where
agent A's `go` overwrites the sticky tab/refs that agent B then reads, causing
B's `do` to operate on A's tab. SQLite keeps refs/events/bindings isolated per
``AB_SESSION_ID`` while tab ownership and leases remain globally coordinated.

Path resolution happens at config import time, so isolation is exercised via
subprocess with distinct env rather than monkeypatch (which can't re-trigger
module-level evaluation cleanly).
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _run(code: str, *, session: str | None, state_dir: Path) -> dict:
    env = {
        "PATH": "/usr/bin:/bin",
        "AGENT_BROWSER_STATE_DIR": str(state_dir),
    }
    if session is not None:
        env["AB_SESSION_ID"] = session
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


# --- path resolution -------------------------------------------------------


def test_session_identity_is_explicit_and_database_is_global(tmp_path):
    out = _run(
        """
        import json, agent_browser.config as c
        print(json.dumps({
            "database": str(c.STATE_DB_FILE),
            "session_id": c.SESSION_ID,
            "session_dir": str(c.SESSION_DIR),
        }))
        """,
        session="agent-a",
        state_dir=tmp_path,
    )
    assert out["session_id"] == "agent-a"
    assert "sessions/agent-a" in out["session_dir"]
    assert "sessions" not in out["database"]


def test_global_files_not_session_scoped(tmp_path):
    out = _run(
        """
        import json, agent_browser.config as c
        print(json.dumps({
            "leases": str(c.LEASES_FILE),
            "owned": str(c.OWNERSHIP_FILE),
            "bridge": str(c.BRIDGE_STATE_FILE),
            "database": str(c.STATE_DB_FILE),
        }))
        """,
        session="agent-a",
        state_dir=tmp_path,
    )
    for key in ("leases", "owned", "bridge", "database"):
        assert "sessions" not in out[key], (key, out[key])


def test_unset_session_is_derived_not_shared_default(tmp_path):
    out = _run(
        """
        import json, agent_browser.config as c
        print(json.dumps({"sid": c.SESSION_ID}))
        """,
        session=None,
        state_dir=tmp_path,
    )
    assert out["sid"].startswith("proc-")
    assert out["sid"] != "default"


# --- actual write isolation ------------------------------------------------


def test_refs_writes_do_not_clobber_across_sessions(tmp_path):
    code = """
        import json, agent_browser.config as c
        from agent_browser.state import write_refs, read_refs
        write_refs({"targetId": "TAB_" + c.SESSION_ID, "refs": [c.SESSION_ID]})
        print(json.dumps(read_refs()))
    """
    a = _run(code, session="agent-a", state_dir=tmp_path)
    b = _run(code, session="agent-b", state_dir=tmp_path)
    assert a["targetId"] == "TAB_agent-a"
    assert b["targetId"] == "TAB_agent-b"

    # Re-read A's refs after B wrote: must still be A's tab (no clobber).
    a_again = _run(
        """
        import json
        from agent_browser.state import read_refs
        print(json.dumps(read_refs()))
        """,
        session="agent-a",
        state_dir=tmp_path,
    )
    assert a_again["targetId"] == "TAB_agent-a"

    assert (tmp_path / "state.sqlite3").exists()
    assert not (tmp_path / "sessions" / "agent-a" / "observe-refs.json").exists()


def test_events_isolated_per_session(tmp_path):
    code = """
        import json
        from agent_browser.state import append_event, read_events
        append_event("test.event", {"who": "x"})
        print(json.dumps(read_events()))
    """
    _run(code, session="agent-a", state_dir=tmp_path)
    _run(code, session="agent-a", state_dir=tmp_path)
    b = _run(code, session="agent-b", state_dir=tmp_path)
    # agent-b's first event sees only its own log (seq 1), not agent-a's two.
    assert b["seq"] == 1
    assert len(b["events"]) == 1


def test_leases_shared_across_sessions(tmp_path):
    # Session A writes a lease; session B must see it (global protection).
    _run(
        """
        import json
        from agent_browser.state import upsert_lease
        upsert_lease({
            "leaseId": "L1",
            "targetId": "T1",
            "owner": "session-agent-a",
            "sessionId": "agent-a",
            "purpose": "general",
        })
        print(json.dumps({"done": True}))
        """,
        session="agent-a",
        state_dir=tmp_path,
    )
    b = _run(
        """
        import json
        from agent_browser.state import read_leases
        print(json.dumps(read_leases()))
        """,
        session="agent-b",
        state_dir=tmp_path,
    )
    ids = [item.get("targetId") for item in b.get("leases", [])]
    assert "T1" in ids


def test_owned_tabs_are_isolated_across_sessions(tmp_path):
    _run(
        """
        import json
        from agent_browser.state import write_owned_tabs
        write_owned_tabs(["T1", "T2"])
        print(json.dumps({"done": True}))
        """,
        session="agent-a",
        state_dir=tmp_path,
    )
    b = _run(
        """
        import json
        from agent_browser.state import read_owned_tabs
        print(json.dumps({"owned": read_owned_tabs()}))
        """,
        session="agent-b",
        state_dir=tmp_path,
    )
    assert b["owned"] == []

    a = _run(
        """
        import json
        from agent_browser.state import read_owned_tabs
        print(json.dumps({"owned": read_owned_tabs()}))
        """,
        session="agent-a",
        state_dir=tmp_path,
    )
    assert set(a["owned"]) == {"T1", "T2"}


# --- session id validation (in _entry) -------------------------------------


def _entry_rc(session: str) -> int:
    proc = subprocess.run(
        [sys.executable, str(REPO / "agent_browser" / "_entry.py"), "--help"],
        cwd=str(REPO),
        env={"PATH": "/usr/bin:/bin", "AB_SESSION_ID": session, "PYTHONPATH": str(REPO), "HOME": str(REPO)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    return proc.returncode


def test_valid_session_id_accepted():
    assert _entry_rc("agent-1_A") == 0


def test_path_traversal_session_id_rejected():
    assert _entry_rc("../evil") == 2


def test_slash_session_id_rejected():
    assert _entry_rc("a/b") == 2


def test_overlong_session_id_rejected():
    assert _entry_rc("x" * 65) == 2


# --- legacy migration ------------------------------------------------------


def test_migration_backs_up_legacy_files_without_deleting_them(tmp_path):
    # Seed legacy top-level files (pre-isolation layout).
    (tmp_path).mkdir(parents=True, exist_ok=True)
    for name in ("observe-refs.json", "events.json", "bindings.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    out = _run(
        """
        import json
        from agent_browser.state import migrate_legacy_state, write_refs, read_refs
        migrate_legacy_state()
        write_refs({"targetId": "T_AFTER"})
        print(json.dumps({"sticky": read_refs().get("targetId")}))
        """,
        session="default",
        state_dir=tmp_path,
    )
    assert (tmp_path / "observe-refs.json").exists()
    assert (tmp_path / "events.json").exists()
    assert (tmp_path / "bindings.json").exists()
    manifests = list((tmp_path / "migration-backups").glob("v1-*/manifest.json"))
    assert len(manifests) == 1
    assert out["sticky"] == "T_AFTER"
    assert (tmp_path / "state.sqlite3").exists()


def test_migration_is_idempotent(tmp_path):
    (tmp_path).mkdir(parents=True, exist_ok=True)
    (tmp_path / "observe-refs.json").write_text("{}", encoding="utf-8")
    _run(
        """
        from agent_browser.state import migrate_legacy_state
        migrate_legacy_state()
        print("{}")
        """,
        session="default",
        state_dir=tmp_path,
    )
    assert (tmp_path / "observe-refs.json").exists()
    assert len(list((tmp_path / "migration-backups").glob("v1-*/manifest.json"))) == 1


# --- security: config-boundary sanitization -------------------------------


def test_config_sanitizes_hostile_session_id_on_direct_import(tmp_path):
    # Bypass _entry entirely: a hostile AB_SESSION_ID must NOT escape STATE_DIR.
    out = _run(
        """
        import json, os
        import agent_browser.config as c
        from agent_browser.state import write_refs
        write_refs({"x": 1})
        print(json.dumps({
            "sid": c.SESSION_ID,
            "session_dir": str(c.SESSION_DIR),
            "escaped": os.path.exists("/tmp/ab_escape_test_marker"),
        }))
        """,
        session="../../../../tmp/ab_escape_test_marker",
        state_dir=tmp_path,
    )
    assert out["sid"].startswith("proc-")
    assert out["escaped"] is False
    assert str(tmp_path) in out["session_dir"]
    assert ".." not in out["session_dir"]


# --- concurrency: global owned-tabs must not lose updates ------------------


def test_owned_tabs_concurrent_registration_no_lost_update(tmp_path):
    # Many processes each register a distinct tab simultaneously; with locking,
    # every tab must survive the read-modify-write interleaving.
    out = _run(
        """
        import json, os
        from multiprocessing import get_context
        os.environ.setdefault("AB_SESSION_ID", "default")
        from agent_browser.state import add_owned_tabs, read_owned_tabs

        def worker(i):
            add_owned_tabs(["TAB_%03d" % i])

        # macOS spawn cannot pickle nested targets from `python -c`.
        ctx = get_context("fork")
        procs = [ctx.Process(target=worker, args=(i,)) for i in range(40)]
        for p in procs: p.start()
        for p in procs: p.join()
        owned = read_owned_tabs()
        print(json.dumps({"count": len(set(owned)), "owned": sorted(set(owned))}))
        """,
        session="default",
        state_dir=tmp_path,
    )
    assert out["count"] == 40, f"lost updates: only {out['count']}/40 survived"
    assert out["owned"][0] == "TAB_000"
    assert out["owned"][-1] == "TAB_039"


# --- daemon must not serve a foreign session -------------------------------


def test_daemon_rejects_foreign_session(tmp_path):
    # Daemon started under session "alpha" must refuse a request tagged "beta"
    # (its per-session paths are pinned at fork time). send_to_daemon returns
    # None on mismatch so the caller falls back to a direct run.
    out = _run(
        """
        import json, os, time
        os.environ["AB_SESSION_ID"] = "alpha"
        import agent_browser.daemon as d

        d.start_daemon()
        time.sleep(0.5)
        try:
            same = d.send_to_daemon(["schema"]) # session "alpha"
            # Simulate a different-session client by overriding the pinned id
            # only for the outgoing payload.
            d.SESSION_ID = "beta"
            foreign = d.send_to_daemon(["schema"])
        finally:
            d.SESSION_ID = "alpha"
            d.stop_daemon()
        print(json.dumps({
            "same_ok": isinstance(same, dict) and same.get("exit_code") == 0,
            "foreign_is_none": foreign is None,
        }))
        """,
        session="alpha",
        state_dir=tmp_path,
    )
    assert out["same_ok"] is True, "daemon should serve its own session"
    assert out["foreign_is_none"] is True, "daemon must reject a foreign session"
