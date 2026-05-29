from __future__ import annotations

import base64
import json
from argparse import Namespace

from agent_browser.commands.storage import cmd_storage_find


def jwt(payload: dict[str, object]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode()
    body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return f"header.{body}.sig"


def run_storage(capsys, tmp_path, *, include_sensitive: bool = False, decode_jwt: bool = True):
    token = jwt({"sub": "u1", "exp": 1999999999, "iat": 1, "token_version": "v1"})
    fixture = tmp_path / "storage.json"
    fixture.write_text(json.dumps({"localStorage": {"authToken": token}}, ensure_ascii=False), encoding="utf-8")
    code = cmd_storage_find(
        Namespace(
            origin="https://ctf.local",
            key="authToken",
            profile="Default",
            type="localStorage",
            decode_jwt=decode_jwt,
            include_sensitive=include_sensitive,
            fixture_json=str(fixture),
            target_id=None,
            port=0,
            compact=True,
        )
    )
    payload = json.loads(capsys.readouterr().out)
    return code, payload, token


def test_storage_find_redacts_value_by_default(capsys, tmp_path):
    code, payload, token = run_storage(capsys, tmp_path)
    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["result"]["value"] == "<redacted>"
    assert token not in json.dumps(payload, ensure_ascii=False)
    assert payload["data"]["jwt_decoded"]["sub"] == "u1"


def test_storage_find_include_sensitive_opt_in(capsys, tmp_path):
    code, payload, token = run_storage(capsys, tmp_path, include_sensitive=True)
    assert code == 0
    assert payload["data"]["result"]["value"] == token
