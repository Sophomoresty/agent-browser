from __future__ import annotations

import json
from argparse import Namespace

from agent_browser.commands import schema


def run_usage_audit(capsys, tmp_path, text: str, *, strict: bool = True):
    session = tmp_path / "session.jsonl"
    session.write_text(text, encoding="utf-8")
    code = schema.cmd_usage_audit(Namespace(session=[str(session)], strict=strict, compact=True))
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_usage_audit_strict_blocks_repeated_observe_without_high_level(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        """
        agent-browser-cli observe --mode refs --compact
        agent-browser-cli page-fetch /api/me --url https://target.example --compact
        """,
        strict=True,
    )

    assert code == 1
    assert payload["ok"] is False
    assert payload["failure"]["error_class"] == "usage_audit_blocking_findings"
    assert payload["data"]["blockingFindings"][0]["code"] == "observe_page_fetch_without_high_level"


def test_usage_audit_accepts_high_level_extract_and_jsh_handoff(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        """
        agent-browser-cli task extract https://target.example --mode links --compact
        agent-browser-cli page-fetch /api/me --url https://target.example --compact
        jsh cdp capture-current --filter api --compact
        """,
        strict=True,
    )

    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["blockingFindings"] == []
    assert payload["data"]["summary"]["commandCounts"]["task extract"] == 1


def test_usage_audit_non_strict_reports_but_does_not_fail(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        "agent-browser-cli observe --compact\nagent-browser-cli page-fetch /x --compact\n",
        strict=False,
    )

    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["findings"]


def test_usage_audit_does_not_treat_artifact_path_as_download_task(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        "agent-browser-cli task extract https://target.example --mode links --out-dir /tmp/codex-cli-artifacts/agent-browser/x --compact\n",
        strict=True,
    )

    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["blockingFindings"] == []


def test_usage_audit_strict_fails_missing_explicit_session(capsys, tmp_path):
    missing = tmp_path / "missing.jsonl"
    code = schema.cmd_usage_audit(Namespace(session=[str(missing)], strict=True, compact=True))
    payload = json.loads(capsys.readouterr().out)

    assert code == 1
    assert payload["failure"]["error_class"] == "session_input_missing"
    assert payload["data"]["summary"]["missingInputs"] == [str(missing)]


def test_usage_audit_strict_fails_empty_explicit_session_dir(capsys, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    code = schema.cmd_usage_audit(Namespace(session=[str(empty)], strict=True, compact=True))
    payload = json.loads(capsys.readouterr().out)

    assert code == 1
    assert payload["failure"]["error_class"] == "session_input_missing"


def test_usage_audit_accepts_top_level_download_alias(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        "agent-browser-cli download https://target.example/a.pdf -o /tmp/a.pdf --compact\n",
        strict=True,
    )

    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["blockingFindings"] == []


def test_usage_audit_accepts_jshook_handoff_word(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        """
        agent-browser-cli page-fetch /api/a --compact
        agent-browser-cli page-fetch /api/b --compact
        switch to jshook for replay
        """,
        strict=True,
    )

    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["blockingFindings"] == []


def test_usage_audit_blocks_download_intent_without_task_download(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        "need download browser-backed file\nagent-browser-cli observe --compact\n",
        strict=True,
    )

    assert code == 1
    assert payload["data"]["blockingFindings"][0]["code"] == "download_without_task_download"


def test_usage_audit_reports_cookie_sync_dry_run_without_execute_as_p4(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        "agent-browser-cli cookie-sync --domain example.com --dry-run --compact\n",
        strict=True,
    )

    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["findings"][0]["code"] == "cookie_sync_dry_run_without_execute"
    assert payload["data"]["blockingFindings"] == []


def test_usage_audit_blocks_reverse_page_fetch_without_jsh(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        """
        token replay required
        agent-browser-cli task extract https://target.example --mode links --compact
        agent-browser-cli page-fetch /api/a --compact
        agent-browser-cli page-fetch /api/b --compact
        """,
        strict=True,
    )

    assert code == 1
    codes = [item["code"] for item in payload["data"]["blockingFindings"]]
    assert "reverse_like_page_fetch_without_jsh" in codes


def test_usage_audit_blocks_repeated_observe_only_without_high_level(capsys, tmp_path):
    code, payload = run_usage_audit(
        capsys,
        tmp_path,
        "agent-browser-cli observe --mode refs --compact\nagent-browser-cli observe --mode all --compact\n",
        strict=True,
    )

    assert code == 1
    assert payload["data"]["blockingFindings"][0]["code"] == "observe_page_fetch_without_high_level"


def test_audit_fails_when_usage_session_has_p3(monkeypatch, capsys, tmp_path):
    session = tmp_path / "bad.jsonl"
    session.write_text(
        "agent-browser-cli observe --compact\nagent-browser-cli page-fetch /x --compact\n", encoding="utf-8"
    )

    monkeypatch.setattr(schema.bridge, "_windows_extension_dir", lambda: {"ok": True})
    monkeypatch.setattr(schema.cdp, "version", lambda port: None)
    monkeypatch.setattr(schema, "read_owned_tabs", lambda: [])
    monkeypatch.setattr(schema, "read_leases", lambda: {"leases": []})

    code = schema.cmd_audit(Namespace(session=[str(session)], compact=True))
    payload = json.loads(capsys.readouterr().out)

    assert code == 1
    assert payload["ok"] is False
    usage_check = next(c for c in payload["data"]["checks"] if c["name"] == "usage_audit_checker")
    assert usage_check["ok"] is False
    assert usage_check["blockingFindings"][0]["code"] == "observe_page_fetch_without_high_level"
