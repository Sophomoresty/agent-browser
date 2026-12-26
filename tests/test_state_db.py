from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _run(code: str, state_dir: Path, session: str = "state-test") -> dict:
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=REPO,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": str(REPO),
            "AB_SESSION_ID": session,
            "AGENT_BROWSER_STATE_DIR": str(state_dir),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_sqlite_wal_and_integrity(tmp_path):
    out = _run(
        """
        import json
        from agent_browser.state import state_database_info
        print(json.dumps(state_database_info()))
        """,
        tmp_path,
    )
    assert out["journalMode"] == "wal"
    assert out["integrity"] == "ok"
    assert out["schemaVersion"] == 2


def test_concurrent_event_sequences_are_unique(tmp_path):
    out = _run(
        """
        import json
        from multiprocessing import get_context
        from agent_browser.state import append_event, read_events

        def worker(index):
            append_event("parallel", {"index": index})

        Process = get_context("fork").Process
        workers = [Process(target=worker, args=(i,)) for i in range(50)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        events = read_events()["events"]
        print(json.dumps({"count": len(events), "seq": [event["seq"] for event in events]}))
        """,
        tmp_path,
    )
    assert out["count"] == 50
    assert out["seq"] == list(range(1, 51))


def test_legacy_leases_become_unowned_inventory(tmp_path):
    (tmp_path / "target-leases.json").write_text(
        json.dumps({"leases": [{"leaseId": "old", "targetId": "TAB-OLD", "owner": "ppid-1"}]}),
        encoding="utf-8",
    )
    out = _run(
        """
        import json
        from agent_browser.state import migrate_legacy_state, read_leases, state_database_info
        migrate_legacy_state()
        print(json.dumps({"leases": read_leases()["leases"], "info": state_database_info()}))
        """,
        tmp_path,
    )
    assert out["leases"] == []
    assert out["info"]["counts"]["legacy_targets"] == 1


def test_one_lease_per_target_and_session_delete_is_scoped(tmp_path):
    out = _run(
        """
        import json
        from agent_browser import state_db

        def lease(lease_id, target_id, session_id, purpose):
            return {
                "leaseId": lease_id,
                "targetId": target_id,
                "owner": f"session-{session_id}",
                "sessionId": session_id,
                "purpose": purpose,
                "role": "secondary",
            }

        state_db.upsert_lease(lease("L1", "TA", "agent-a", "first"))
        state_db.upsert_lease(lease("L2", "TA", "agent-a", "second"))
        state_db.upsert_lease(lease("LB", "TB", "agent-b", "other"))
        state_db.add_owned_tabs(["TA"], "agent-a")
        state_db.add_owned_tabs(["TB"], "agent-b")
        before = state_db.read_leases()["leases"]
        state_db.delete_session("agent-a")
        print(json.dumps({
            "before": before,
            "after": state_db.read_leases()["leases"],
            "ownedA": state_db.read_owned_tabs("agent-a"),
            "ownedB": state_db.read_owned_tabs("agent-b"),
        }))
        """,
        tmp_path,
    )
    assert [item["leaseId"] for item in out["before"] if item["targetId"] == "TA"] == ["L2"]
    assert [item["targetId"] for item in out["after"]] == ["TB"]
    assert out["ownedA"] == []
    assert out["ownedB"] == ["TB"]


def test_concurrent_target_claim_has_exactly_one_owner(tmp_path):
    out = _run(
        """
        import json
        from multiprocessing import get_context
        from agent_browser import state_db

        def worker(index, results):
            try:
                state_db.upsert_lease({
                    "leaseId": f"L{index}",
                    "targetId": "SHARED-TARGET",
                    "owner": f"session-agent-{index}",
                    "sessionId": f"agent-{index}",
                    "purpose": "claim",
                    "role": "secondary",
                })
            except RuntimeError:
                results.put("conflict")
            else:
                results.put("claimed")

        ctx = get_context("fork")
        results = ctx.Queue()
        workers = [ctx.Process(target=worker, args=(index, results)) for index in range(12)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        outcomes = [results.get() for _ in workers]
        leases = state_db.read_leases()["leases"]
        print(json.dumps({"outcomes": outcomes, "leases": leases}))
        """,
        tmp_path,
    )
    assert out["outcomes"].count("claimed") == 1
    assert out["outcomes"].count("conflict") == 11
    assert len(out["leases"]) == 1
    assert out["leases"][0]["targetId"] == "SHARED-TARGET"


def test_concurrent_session_claims_stop_at_per_session_cap(tmp_path):
    out = _run(
        """
        import json
        from multiprocessing import get_context
        from agent_browser import state_db

        def worker(index, results):
            try:
                state_db.upsert_lease({
                    "leaseId": f"L{index}",
                    "targetId": f"TARGET-{index}",
                    "owner": "session-shared-agent",
                    "sessionId": "shared-agent",
                    "purpose": "claim",
                    "role": "secondary",
                })
            except RuntimeError as exc:
                results.put(str(exc).split(":", 1)[0])
            else:
                results.put("claimed")

        ctx = get_context("fork")
        results = ctx.Queue()
        workers = [ctx.Process(target=worker, args=(index, results)) for index in range(12)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        outcomes = [results.get() for _ in workers]
        leases = [
            item for item in state_db.read_leases()["leases"]
            if item["sessionId"] == "shared-agent"
        ]
        print(json.dumps({"outcomes": outcomes, "count": len(leases)}))
        """,
        tmp_path,
    )
    assert out["outcomes"].count("claimed") == 8
    assert out["outcomes"].count("tab_capacity_exhausted") == 4
    assert out["count"] == 8


def test_release_selector_requires_matching_lease_target_and_port(tmp_path):
    out = _run(
        """
        import json
        from agent_browser import state_db
        from agent_browser.config import BRIDGE_PORT

        for lease_id, target_id in (("L1", "T1"), ("L2", "T2")):
            state_db.upsert_lease({
                "leaseId": lease_id,
                "targetId": target_id,
                "owner": "session-state-test",
                "sessionId": "state-test",
                "port": BRIDGE_PORT,
                "purpose": "test",
                "role": "secondary",
            })
        mismatched = state_db.remove_lease(
            lease_id="L1", target_id="T2", owner="session-state-test", port=BRIDGE_PORT
        )
        wrong_port = state_db.remove_lease(
            lease_id="L1", target_id="T1", owner="session-state-test", port=BRIDGE_PORT + 1
        )
        print(json.dumps({
            "mismatched": mismatched,
            "wrongPort": wrong_port,
            "remaining": state_db.read_leases()["leases"],
        }))
        """,
        tmp_path,
    )
    assert out["mismatched"] == []
    assert out["wrongPort"] == []
    assert {item["targetId"] for item in out["remaining"]} == {"T1", "T2"}


def test_target_ownership_rejects_wrong_port(monkeypatch):
    from agent_browser import target_lifecycle

    monkeypatch.setattr(
        target_lifecycle,
        "read_leases",
        lambda **filters: {
            "leases": [
                {
                    "leaseId": "L1",
                    "targetId": "T1",
                    "owner": "session-state-test",
                    "sessionId": "state-test",
                    "port": 1001,
                }
            ]
        },
    )

    result = target_lifecycle.target_ownership("T1", "session-state-test", 1002)

    assert result["ok"] is False
    assert result["error"] == "target_port_mismatch"


def test_concurrent_primary_claims_leave_exactly_one_primary(tmp_path):
    out = _run(
        """
        import json
        from multiprocessing import get_context
        from agent_browser import state_db

        def worker(index):
            state_db.upsert_lease({
                "leaseId": f"L{index}",
                "targetId": f"T{index}",
                "owner": "session-primary-race",
                "sessionId": "primary-race",
                "purpose": "go-primary",
                "role": "primary",
            })

        Process = get_context("fork").Process
        workers = [Process(target=worker, args=(index,)) for index in range(8)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        leases = [
            item for item in state_db.read_leases()["leases"]
            if item["sessionId"] == "primary-race"
        ]
        print(json.dumps({
            "count": len(leases),
            "primary": [item["targetId"] for item in leases if item["role"] == "primary"],
            "secondary": [item["targetId"] for item in leases if item["role"] == "secondary"],
        }))
        """,
        tmp_path,
    )
    assert out["count"] == 8
    assert len(out["primary"]) == 1
    assert len(out["secondary"]) == 7
