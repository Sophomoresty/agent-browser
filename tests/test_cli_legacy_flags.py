"""Legacy output flags are gone: stdout is always one line of compact JSON."""

from __future__ import annotations

import json

import pytest

from agent_browser.envelope import emit, make, set_emit_globals
from agent_browser.parser import build_parser

LEGACY = ["--json", "--compact", "--human", "--agent"]


@pytest.fixture(autouse=True)
def _plain_emit():
    set_emit_globals(max_output=0, content_boundaries=False, jq_filter="")


@pytest.mark.parametrize("flag", LEGACY)
@pytest.mark.parametrize("position", ["after", "before"])
def test_legacy_output_flags_are_rejected_with_a_json_error(capsys, flag, position):
    argv = ["schema", flag] if position == "after" else [flag, "schema"]
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(argv)
    assert exc.value.code == 2
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["failure"]["error_class"] == "invalid_args"


def test_emit_is_always_one_compact_line(capsys):
    emit(make(True, "t", "ok", data={"a": [1, 2], "b": {"c": 1}}))
    raw = capsys.readouterr().out
    assert raw.count(chr(10)) == 1 and ": " not in raw
    assert json.loads(raw)["data"]["b"] == {"c": 1}
