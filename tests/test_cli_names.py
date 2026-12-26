import json
import tomllib
from pathlib import Path

import pytest

from agent_browser import cli, config
from agent_browser.parser import build_parser


def test_both_names_use_one_entrypoint(capsys):
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    assert all(
        project["scripts"][name] == "agent_browser._entry:main" for name in ("br", "agent-browser", "agent-browser-cli")
    )
    assert config.TOOL_NAME == build_parser().prog == "agent-browser"
    assert cli.main(["schema"]) == 0
    schema = json.loads(capsys.readouterr().out)["data"]
    assert schema["cli"] == "agent-browser"
    assert schema["version"] == config.VERSION == project["version"]
    assert "System Google Chrome" in schema["userChrome"]["target"]
    assert schema["userChrome"]["discovery"] == "br --user doctor"
    assert "br doctor --user" in build_parser().format_help()


@pytest.mark.parametrize("old", ["hover", "check", "select", "batch", "upload", "type"])
def test_retired_recovery_never_guesses_a_target(old, capsys):
    assert cli.main(["--session-id", "sample", old]) == 2
    reply = json.loads(capsys.readouterr().out)
    assert reply["data"]["command"] == old
    assert reply["data"]["replacement"] == "agent-browser schema do"
