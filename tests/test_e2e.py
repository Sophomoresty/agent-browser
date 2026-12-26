"""Offline CLI regressions plus opt-in smoke tests against a running managed Chrome.

AB_E2E=1 python -m pytest tests/test_e2e.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Run the checkout's real entry point. Disable lifecycle recovery, including
# automatic Chrome restarts if the bridge disappears during a test.
_RUNNER = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from agent_browser import auto_recover, cdp, config, node_runtime
from agent_browser._entry import main

def existing_only(port):
    if port == config.BRIDGE_PORT and cdp.version(port):
        return {"ok": True, "source": "existing"}
    return {"ok": False, "error": "bridge_not_ready"}

def existing_ws():
    ws = node_runtime.node_modules_dir() / "ws"
    if not (ws / "package.json").is_file():
        raise RuntimeError("E2E requires the installed ws module")
    return ws

auto_recover.ensure_bridge = existing_only
node_runtime.ensure_ws = existing_ws
raise SystemExit(main())
"""


@pytest.fixture
def ab(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_BROWSER_", "AB_"))}
    env.update(
        AB_SESSION_ID=f"e2e-{uuid.uuid4().hex}",
        AGENT_BROWSER_STATE_DIR=str(tmp_path / "state"),
        AGENT_BROWSER_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        AB_PROXY_FILE=str(tmp_path / "proxies.txt"),
        AB_PROXY_STATE=str(tmp_path / "proxy.json"),
        npm_config_offline="true",
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
    )

    def call(*args, code=0, session=env["AB_SESSION_ID"], timeout=25):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _RUNNER, *args], cwd=ROOT,
            env={**env, "AB_SESSION_ID": session}, stdin=subprocess.DEVNULL,
            text=True, capture_output=True, timeout=timeout,
        )
        assert len(proc.stdout.splitlines()) == 1, (args[:1], proc.returncode, proc.stderr[-300:])
        payload = json.loads(proc.stdout)
        if proc.returncode != code:
            pytest.fail(f"{args[:1]} exit {proc.returncode}, expected {code}: {payload.get('summary', '')}")
        if "--jq" not in args:
            assert payload["schema"] == "ab.envelope.v1"
            assert payload["ok"] is (code == 0)
        return payload

    return call


def test_schema(ab):
    commands = ab("schema")["data"]["commands"]
    assert {"go", "look", "do", "web state", "session destroy"} <= set(commands)


def test_jq_filter(ab):
    assert ab("--jq", ".ok", "schema") is True


@pytest.mark.parametrize(("args", "error"), [
    ((), "missing_command"),
    (("nonexistent",), "unknown_command"),
    (("network", "start"), "command_removed"),
    (("version", "--compact"), "invalid_args"),
])
def test_rejected_arguments(ab, args, error):
    assert ab(*args, code=2)["failure"]["error_class"] == error


@pytest.fixture
def managed(ab, tmp_path):
    if os.environ.get("AB_E2E") != "1":
        pytest.skip("set AB_E2E=1 to use a running managed Chrome")
    modules = Path.home() / ".local/share/agent-browser-cli/node_modules"
    if not (modules / "ws/package.json").is_file():
        pytest.fail("managed Chrome's ws dependency must already be installed")
    state = tmp_path / "state"
    state.mkdir()
    (state / "node_modules").symlink_to(modules, target_is_directory=True)
    doctor = ab("doctor")["data"]
    sid = doctor["sessionId"]
    assert doctor["devtoolsReachable"] and doctor["launchAgentReady"]
    assert doctor["bridgePort"] == 19222 and doctor["chromePort"] == 19221
    assert sid.startswith("e2e-") and Path(doctor["stateDir"]) == state
    before = {t["id"] for t in ab("tabs")["data"]["tabs"]}

    def page(html, *, secondary=False):
        file = tmp_path / ("secondary.html" if secondary else "primary.html")
        file.write_text(html, encoding="utf-8")
        data = ab("go", file.as_uri(), *(["--new-tab"] if secondary else []))["data"]
        assert data["targetId"] not in before and data["lease"]["sessionId"] == sid
        return data["targetId"]

    try:
        yield page
    finally:
        tabs = ab("tabs")["data"]["tabs"]
        owned = {t["id"] for t in tabs if t.get("owned")}
        assert owned.isdisjoint(before)
        assert all(t.get("lease", {}).get("sessionId") == sid for t in tabs if t["id"] in owned)
        result = ab("session", "destroy", sid, "--force")["data"]
        assert result["sessionId"] == sid and set(result["closedTabs"]) == owned
        # Use a different observer so verification cannot re-register the destroyed session.
        remaining = {t["id"] for t in ab("tabs", session=sid + "-verify")["data"]["tabs"]}
        assert owned.isdisjoint(remaining)


_LOGIN_HTML = """<!doctype html><meta charset=utf-8><title>Login</title>
<form onsubmit="event.preventDefault();var w=document.getElementById('welcome');w.textContent='Welcome '+document.getElementById('u').value;w.style.display='block'">
<input type=text id=u placeholder=user><input type=password id=p placeholder=pass>
<button type=submit id=s>Log in</button></form><div id=welcome style=display:none></div>"""

_FORM_HTML = """<!doctype html><meta charset=utf-8><title>Form</title>
<form onsubmit="event.preventDefault();document.getElementById('r').textContent='OK size='+document.getElementById('z').value+' files='+document.getElementById('f').files.length;document.getElementById('r').style.display='block'">
<input type=text id=n placeholder=name><select id=z><option>small</option><option>large</option></select>
<input type=file id=f><button type=submit id=g>Submit</button></form><div id=r style=display:none></div>"""

_IFRAME_HTML = """<!doctype html><meta charset=utf-8><title>Iframe</title>
<iframe id=fr srcdoc='<input id=inner value=start><button id=b>go</button>'></iframe>"""


def refs(ab, target):
    items = ab("look", "--tab", target)["data"]["refs"]
    return {item["id"]: item["ref"] for item in items if item.get("id")}


def test_local_navigation_and_observation(ab, managed):
    target = managed(_LOGIN_HTML)
    assert ab("wait", "load", "--tab", target)["data"]["satisfied"]
    page = ab("look", "--tab", target, "--limit", "2", timeout=3)["data"]
    assert page["title"] == "Login" and len(page["refs"]) == 2
    assert ab("look", "--simplified", "--tab", target)["data"]["simplified"]
    assert ab("look", "--a11y", "--tab", target)["data"]["ref_count"] > 0


def test_screenshot(ab, managed, tmp_path):
    target = managed(_LOGIN_HTML)
    shot = tmp_path / "shot.png"
    data = ab("screenshot", "--tab", target, "--annotate", "--output", str(shot))["data"]
    assert data["bytes"] == shot.stat().st_size and data["path"] == str(shot)
    assert shot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_login_flow(ab, managed):
    target = managed(_LOGIN_HTML)
    ids = refs(ab, target)
    ab("do", ids["u"], "fill", "--value", "alice", "--tab", target)
    ab("do", ids["p"], "fill", "--value", "pw", "--tab", target)
    ab("do", ids["s"], "click", "--wait", "#welcome", "--tab", target)
    assert ab("eval", "document.querySelector('#welcome').textContent", "--tab", target)["data"]["value"] == "Welcome alice"


def test_form_submit(ab, managed, tmp_path):
    upload = tmp_path / "u.txt"
    upload.write_text("data", encoding="utf-8")
    target = managed(_FORM_HTML)
    ids = refs(ab, target)
    for key, action, value in (("n", "fill", "Bob"), ("z", "select", "large"), ("f", "upload", str(upload))):
        ab("do", ids[key], action, "--value", value, "--no-monitor", "--tab", target)
    ab("do", ids["g"], "click", "--wait", "#r", "--tab", target)
    text = ab("eval", "document.querySelector('#r').textContent", "--tab", target)["data"]["value"]
    assert text == "OK size=large files=1"


def test_iframe_action(ab, managed):
    target = managed(_IFRAME_HTML)
    frame = ("--frame", "iframe#fr", "--tab", target)
    ab("do", "#inner", "fill", "--value", "FRAME_OK", *frame)
    assert ab("do", "#inner", "get", *frame)["data"]["result"]["text"] == "FRAME_OK"


def test_pinned_tabs_reject_stale_refs(ab, managed):
    a = managed("<title>A</title><button id=add onclick='document.title=1'>Add</button>")
    b = managed("<title>B</title><button id=other>Other</button>", secondary=True)
    assert a != b
    rejected = ab("do", "@e1", "click", "--tab", a, code=1)
    assert rejected["failure"]["error_class"] == "refs_target_mismatch"
    assert ab("eval", "document.title", "--tab", a)["data"]["value"] == "A"
    ab("eval", "document.title", "--tab", a, session="other-" + uuid.uuid4().hex, code=1)
    ab("do", refs(ab, a)["add"], "click", "--tab", a)
    assert ab("eval", "document.title", "--tab", a)["data"]["value"] == "1"
    assert ab("eval", "document.title", "--tab", b)["data"]["value"] == "B"


def test_action_succeeded_but_wait_failed(ab, managed, tmp_path):
    target = managed("<title>Ready</title><button onclick='window.count++'>Add</button><script>window.count=0</script>")
    url = (tmp_path / "primary.html").as_uri() + "?again=1"
    result = ab("go", url, "--tab", target, "--do", "click @e1", "--wait", "selector:#never", code=1)
    assert result["failure"]["stage"] == "wait" and result["data"]["do"]["ok"] is True
    assert ab("eval", "window.count", "--tab", target)["data"]["value"] == 1

def test_enter_submits_in_background(ab, managed):
    target = managed(_LOGIN_HTML)
    ids = refs(ab, target)
    ab("do", ids["u"], "fill", "--value", "local", "--tab", target)
    ab("do", ids["p"], "press", "Enter", "--tab", target)
    assert ab("eval", "document.getElementById('welcome').textContent", "--tab", target)["data"]["value"] == "Welcome local"
