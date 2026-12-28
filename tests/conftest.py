"""Keep unit tests off the real agent-browser state.

Every state path is redirected into a temp dir at import time, before any
agent_browser module reads its config.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

import pytest

_ROOT = tempfile.mkdtemp(prefix="ab-tests-")
atexit.register(shutil.rmtree, _ROOT, ignore_errors=True)

_DIRS = {
    "AGENT_BROWSER_STATE_DIR": "state",
    "AGENT_BROWSER_ARTIFACT_DIR": "artifacts",
}
for _key, _sub in _DIRS.items():
    os.environ[_key] = os.path.join(_ROOT, _sub)
os.environ["AB_PROXY_FILE"] = os.path.join(_ROOT, "proxies.txt")
os.environ["AB_PROXY_STATE"] = os.path.join(_ROOT, "proxy_state.json")


@pytest.fixture
def user_browser(monkeypatch, tmp_path):
    """Exercise the full br route against v3-shaped replies without a live user profile."""
    import json

    from agent_browser import cli, state_db, user_chrome, web_facade

    monkeypatch.setattr(state_db, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DB_FILE", tmp_path / "state.sqlite3")
    monkeypatch.setattr(web_facade, "STATE_DIR", tmp_path)

    class FakeClient:
        def __init__(self):
            self.calls = []
            self.replies = {}
            self.profiles = [{"id": "p", "name": "One", "connected": True, "paused": False}]
            self.rows = {"p": {}, "q": {}}
            self.nodes = [
                {"tag": "button", "name": "Go", "ref": "r1"},
                {"tag": "input", "name": "Name", "ref": "r2", "value": "do-not-emit"},
            ]

        def run(self, *args, code=0):
            from contextlib import redirect_stdout
            from io import StringIO

            stream = StringIO()
            with redirect_stdout(stream):
                rc = cli.main(list(args))
            assert rc == code, stream.getvalue()
            assert len(stream.getvalue().splitlines()) == 1
            payload = json.loads(stream.getvalue())
            assert payload["ok"] is (code == 0)
            return payload

        def acquire(self, url="https://x.example/", profile="p"):
            return self.run("go", url, "--user", "--profile", profile)["data"]

        def count(self, name):
            return sum(method == name for method, _ in self.calls)

        def call(self, tool, args):
            name = tool.removeprefix("browser_")
            self.calls.append((name, args.copy()))
            if name in self.replies:
                return self.replies[name]
            if name == "profiles":
                return {"structuredContent": {"profiles": self.profiles}}
            rows = self.rows[args["profileId"]]
            if name == "tabs":
                return {"structuredContent": {"tabs": list(rows.values())}}
            if name == "open":
                tid = args.get("tabId", max(rows, default=6) + 1)
                created = tid not in rows
                rows[tid] = {
                    **rows.get(tid, {}),
                    "id": tid,
                    "url": args["url"],
                    "owned": True,
                    "sessionId": user_chrome.SESSION,
                    "active": bool(args.get("allowActive")),
                    **(
                        {
                            "taskName": args["taskName"],
                            "groupTitle": args["taskName"] + " · AB",
                            "groupId": 100 + tid,
                            "groupStatus": "grouped",
                        }
                        if "taskName" in args
                        else {}
                    ),
                }
                return {
                    "structuredContent": {
                        **rows[tid],
                        "expectedUrl": args["url"],
                        "created": created,
                        "reused": not created,
                    }
                }
            row = rows[args["tabId"]]
            if name == "release":
                assert set(args) == {"tabId", "profileId", "closeCreated"}
                row.update(owned=False)
                row.pop("sessionId")
                if args["closeCreated"]:
                    del rows[args["tabId"]]
                return {"structuredContent": {"released": 1, "closed": int(args["closeCreated"])}}
            assert args["expectedUrl"] == row["url"] and row["sessionId"] == user_chrome.SESSION
            data = {"tab": row, "expectedUrl": row["url"]}
            if name == "snapshot":
                data.update(elements=self.nodes, text="Example", url=row["url"])
            elif name == "evaluate":
                data["value"] = True
            elif name in {"fill", "click"}:
                data["filled" if name == "fill" else "clicked"] = True
            else:
                raise AssertionError(name)
            return {"structuredContent": data}

    client = FakeClient()
    monkeypatch.setattr(user_chrome, "_client", lambda: client)
    return client
