"""Unit tests for envelope and exitcodes — no Chrome needed."""

import json

from agent_browser.envelope import emit, make, set_emit_globals
from agent_browser.exitcodes import EX_NOPERM, EX_OK, EX_TEMPFAIL, EX_UNAVAILABLE, exit_for_exception, exit_for_http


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

    def test_next_command_dropped(self):
        env = make(True, "go", "done", next_command="ab look --agent")
        assert "next" not in env  # lean envelope: dropped

    def test_failure_and_artifacts_kept_when_set(self):
        env = make(False, "go", "no tab", failure={"error_class": "x"}, artifacts=["a"])
        assert env["failure"] == {"error_class": "x"}
        assert env["artifacts"] == ["a"]


class TestEmit:
    def test_emit_prints_json(self, capsys):
        set_emit_globals(jq_filter="")
        result = emit(make(True, "test", "ok"), compact=True)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["ok"] is True
        assert result == 0

    def test_emit_fail_returns_1(self, capsys):
        set_emit_globals(jq_filter="")
        result = emit(make(False, "test", "fail"), compact=True)
        assert result == 1

    def test_emit_with_jq_filter(self, capsys):
        set_emit_globals(jq_filter=".ok")
        emit(make(True, "test", "ok"), compact=True)
        captured = capsys.readouterr()
        assert captured.out.strip() == "true"
        set_emit_globals(jq_filter="")

    def test_emit_max_output(self, capsys):
        set_emit_globals(jq_filter="", max_output=50)
        emit(make(True, "test", "ok", data={"big": "x" * 1000}), compact=True)
        captured = capsys.readouterr()
        raw = captured.out.strip()
        assert len(raw) <= 50
        assert json.loads(raw) is not None
        set_emit_globals(max_output=0)


class TestExitCodes:
    def test_http_200(self):
        assert exit_for_http(200) == EX_OK

    def test_http_403(self):
        assert exit_for_http(403) == EX_NOPERM

    def test_http_500(self):
        assert exit_for_http(500) == EX_TEMPFAIL

    def test_http_503(self):
        assert exit_for_http(503) == EX_TEMPFAIL

    def test_exception_timeout(self):
        assert exit_for_exception(TimeoutError("timed out")) == EX_TEMPFAIL

    def test_exception_connection(self):
        assert exit_for_exception(ConnectionError("refused")) == EX_UNAVAILABLE
