"""Unit tests for the envelope — no Chrome needed."""

import json

from agent_browser.envelope import emit, make, set_emit_globals


class TestMakeEnvelope:
    def test_ok_envelope(self):
        env = make(True, "test", "all good")
        assert env["ok"] is True
        assert env["phase"] == "test"
        assert env["summary"] == "all good"
        assert env["schema"] == "ab.envelope.v1"
        assert "decision" not in env  # lean envelope: dropped

    def test_fail_envelope(self):
        env = make(False, "download", "timeout")
        assert env["ok"] is False

    def test_with_data(self):
        env = make(True, "go", "loaded", data={"url": "https://x.com"})
        assert env["data"]["url"] == "https://x.com"

    def test_summary_truncation(self):
        long_summary = "x" * 500
        env = make(True, "test", long_summary)
        assert len(env["summary"]) <= 220

    def test_failure_and_artifacts_kept_when_set(self):
        env = make(False, "go", "no tab", failure={"error_class": "x"}, artifacts=["a"])
        assert env["failure"] == {"error_class": "x"}
        assert env["artifacts"] == ["a"]


class TestEmit:
    def test_emit_prints_json(self, capsys):
        set_emit_globals(jq_filter="")
        result = emit(make(True, "test", "ok"))
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["ok"] is True
        assert result == 0

    def test_emit_fail_returns_1(self, capsys):
        set_emit_globals(jq_filter="")
        result = emit(make(False, "test", "fail"))
        assert result == 1

    def test_emit_with_jq_filter(self, capsys):
        set_emit_globals(jq_filter=".ok")
        emit(make(True, "test", "ok"))
        captured = capsys.readouterr()
        assert captured.out.strip() == "true"
        set_emit_globals(jq_filter="")

    def test_emit_max_output(self, capsys):
        set_emit_globals(jq_filter="", max_output=50)
        emit(make(True, "test", "ok", data={"big": "x" * 1000}))
        captured = capsys.readouterr()
        raw = captured.out.strip()
        assert len(raw) <= 50
        assert json.loads(raw) is not None
        set_emit_globals(max_output=0)


def test_envelope_has_no_timestamp_or_null_placeholders(capsys):
    from agent_browser.envelope import fail

    set_emit_globals(jq_filter="")
    emit(make(True, "t", "ok"))
    assert set(json.loads(capsys.readouterr().out)) == {"ok", "schema", "phase", "summary", "data"}
    fail("t", "boom")
    assert json.loads(capsys.readouterr().out)["failure"] == {"error_class": "command_failed", "symptoms": ["boom"]}
    fail("t", "boom", recovery="tool fix")
    assert json.loads(capsys.readouterr().out)["failure"]["recovery"] == {"command": "tool fix"}
