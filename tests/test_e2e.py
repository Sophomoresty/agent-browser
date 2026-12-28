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
from agent_browser import auto_recover, cdp, config, instances, node_runtime
from agent_browser._entry import main

instances.HOME = config.STATE_DIR.parent
instances.INSTANCE_PORT_BASE = 19460

def existing_only(port):
    named = any(row.get("port") == port and
                Path(row["profile"]).is_relative_to(instances.HOME) for row in instances.load_instances().values())
    if (port == config.BRIDGE_PORT or named) and cdp.version(port):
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
def ab(tmp_path, request):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_BROWSER_", "AB_"))}
    env.update(
        # The session daemon is a fresh interpreter. Keep the existing-only
        # launch guard and disposable instance HOME above in force for this fixture.
        AB_DISABLE_RUNTIME="1",
        AB_SESSION_ID=f"e2e-{uuid.uuid4().hex}",
        AGENT_BROWSER_STATE_DIR=str(tmp_path / "state"),
        AGENT_BROWSER_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        AB_PROXY_FILE=str(tmp_path / "proxies.txt"),
        AB_PROXY_STATE=str(tmp_path / "proxy.json"),
        npm_config_offline="true",
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
    )
    env.update(getattr(request, "param", {}))

    def call(*args, code=0, session=env["AB_SESSION_ID"], timeout=25):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _RUNNER, *args],
            cwd=ROOT,
            env={**env, "AB_SESSION_ID": session},
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
            timeout=timeout,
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


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ((), "missing_command"),
        (("nonexistent",), "unknown_command"),
        (("network", "start"), "command_removed"),
        (("version", "--compact"), "invalid_args"),
    ],
)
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
    assert (
        ab("eval", "document.querySelector('#welcome').textContent", "--tab", target)["data"]["value"]
        == "Welcome alice"
    )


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
    assert (
        ab("eval", "document.getElementById('welcome').textContent", "--tab", target)["data"]["value"]
        == "Welcome local"
    )


@pytest.fixture
def local_site():
    """Synthetic origin. A unique marker avoids reading or changing unrelated site state."""
    import http.server
    import threading

    key = "ab_e2e_" + uuid.uuid4().hex

    class Local(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if self.path == "/download":
                # Only return our synthetic cookie, never other cookies on the origin.
                found = next(
                    (v.split("=", 1)[1] for v in self.headers.get("Cookie", "").split("; ") if v.startswith(key + "=")),
                    "empty",
                )
                body = found.encode() + bytes(range(256)) * 1400
                self.send_header("Content-Type", "application/octet-stream")
            else:
                self.send_header("Content-Type", "text/html")
                body = (
                    b"<title>Temporary test</title><button id=inc onclick='window.n=(window.n||0)+1'>"
                    b"Add</button><input id=secret type=password value=synthetic-value><input id=user>"
                    b"""<button id=popup onclick="window.open('/popup','_blank')">Popup</button>"""
                    b"<a id=detached href=/detached target=_blank rel=noopener>Open</a>"
                )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Local) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/", key
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_context_routes_and_download(ab, managed, local_site, tmp_path):
    import hashlib

    url, key = local_site
    shared = ab("go", url)["data"]
    t = shared["targetId"]
    private = ab("go", url, "--context", "new", "--limit", "2")["data"]
    cid, tid = private["contextId"], private["targetId"]
    assert shared["scope"] == "tab" and private["scope"] == "context"
    assert private["contextTtlSec"] == private["lease"]["ttlSec"] == 1800
    assert len(private["refs"]) == 2 and "synthetic-value" not in json.dumps(private)
    assert "synthetic-value" not in ab("look", "--simplified", "--tab", tid)["data"]["simplified"]
    assert "rect" not in private["refs"][0] and "rect" in ab("look", "--tab", tid)["data"]["refs"][0]
    ab("do", "@e1", "click", "--tab", tid)
    assert ab("eval", "window.n", "--tab", tid)["data"]["value"] == 1
    read = f"localStorage.getItem('{key}')||'empty'"
    write = f"document.cookie='{key}=private; path=/';localStorage.setItem('{key}','private');return true"
    assert ab("eval", write, "--tab", tid)["data"]["value"]
    assert ab("eval", read, "--tab", t)["data"]["value"] == "empty"
    second = ab("go", url, "--context", cid, "--new-tab")["data"]["targetId"]
    assert ab("eval", read, "--tab", second)["data"]["value"] == "private"
    assert ab("go", url, "--context", cid)["data"]["targetId"] == tid
    assert ab("go", url, "--context", "default")["data"]["targetId"] == t
    assert ab("go", url, code=1)["failure"]["error_class"] == "context_required"
    assert ab("go", url, "--tab", tid)["data"]["contextId"] == cid
    for page, value in [(tid, b"private"), (t, b"empty")]:
        out = ab(
            "task", "download", url + "download", "--tab", page, "--out-dir", str(tmp_path), "--filename", "result.bin"
        )["data"]
        expected = value + bytes(range(256)) * 1400
        assert Path(out["path"]).read_bytes() == expected
        assert out["size"] == len(expected) and out["sha256"] == hashlib.sha256(expected).hexdigest()
    assert not ab("close-tab", second)["data"]["context"]["disposed"]
    assert ab("close-tab", tid)["data"]["context"]["disposed"]
    assert ab("eval", "1", code=1)["failure"]["error_class"] == "context_gone"
    assert ab("go", url, "--context", cid, code=1)["failure"]["error_class"] == "context_lease_mismatch"
    assert ab("eval", read, "--tab", t)["data"]["value"] == "empty"


def test_context_concurrency(ab, managed, local_site):
    from concurrent.futures import ThreadPoolExecutor

    url, key = local_site
    foreign = "e2e-" + uuid.uuid4().hex
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            other = pool.submit(ab, "go", url, "--context", "new", session=foreign)
            mine = ab("go", url, "--context", "new")["data"]
            theirs = other.result()["data"]
        tid, cid = mine["targetId"], mine["contextId"]
        assert cid != theirs["contextId"]
        ab("eval", f"localStorage.setItem('{key}', 'mine');return true", "--tab", tid)
        sibling = ab("go", url + "sibling", "--context", cid, "--new-tab")["data"]
        tabs = ab("tabs")["data"]
        assert [row["contextId"] for row in tabs["contexts"]] == [cid]
        assert sibling["lease"]["contextId"] == cid
        assert ab("eval", f"localStorage.{key}", "--tab", sibling["targetId"])["data"]["value"] == "mine"
        foreign_tabs = ab("tabs", session=foreign)["data"]["tabs"]
        assert {tid, sibling["targetId"]}.isdisjoint(t["id"] for t in foreign_tabs)
        for args in [
            ("eval", "1", "--tab", tid),
            ("go", url, "--context", cid),
            ("target", "adopt", "--target-id", tid),
            ("close-tab", tid),
            ("session", "close-context", cid),
            ("session", "destroy", mine["lease"]["sessionId"], "--force"),
        ]:
            assert not ab(*args, code=1, session=foreign)["ok"]
        clean = ab("session", "close-context", cid)["data"]
        assert clean["disposed"] and set(clean["closedTabs"]) == {tid, sibling["targetId"]}
        assert ab("eval", f"!localStorage.{key}", "--tab", theirs["targetId"], session=foreign)["data"]["value"]
    finally:
        ab("session", "destroy", foreign, "--force", session=foreign)


@pytest.mark.skipif(os.name != "posix", reason="context locking requires POSIX")
def test_background_expiry_without_a_follow_up_command(ab, managed, local_site, tmp_path):
    import sqlite3
    import time

    url, _ = local_site
    data = ab("go", url, "--context", "new", "--context-ttl", "2")["data"]
    cid, tid = data["contextId"], data["targetId"]
    assert data["lease"]["ttlSec"] == 2
    assert ab("eval", "await new Promise(r=>setTimeout(r,2200));return true", "--tab", tid)["data"]["value"]
    with sqlite3.connect(tmp_path / "state" / "state.sqlite3") as conn:

        def updated():
            return conn.execute("SELECT updated_at FROM context_leases WHERE context_id=?", (cid,)).fetchone()

        renewed = updated()
        assert renewed
        assert ab("session", "current")["data"]["targetId"] == tid
        assert ab("target", "current")["data"]["targetId"] == tid
        assert ab("tabs")["data"]["contexts"][0]["contextId"] == cid
        assert updated() == renewed
        deadline = time.monotonic() + 6
        while updated() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not updated()
        assert not conn.execute("SELECT 1 FROM leases WHERE target_id=?", (tid,)).fetchone()
    assert ab("eval", "1", "--tab", tid, code=1)["failure"]["error_class"] == "target_lease_mismatch"
    assert not ab("tabs")["data"].get("contexts")


def _disconnect_named_window(state, name, port, monkeypatch):
    """Leave a real blank and a detached CDP context without bringing a window to the front."""
    from agent_browser import bridge_reaper, browser_context, context_store, instances, state_db, visibility

    for module in (bridge_reaper, state_db, instances):
        monkeypatch.setattr(module, "STATE_DIR", state)
    monkeypatch.setattr(state_db, "STATE_DB_FILE", state / "state.sqlite3")
    monkeypatch.setattr(instances, "INSTANCES_FILE", state / "instances.json")
    entry = instances.load_instances()[name]
    assert entry["port"] == port and browser_context.endpoint(port) == entry["browser_id"]
    # Fail just after Chrome creates the actual target. No OS activation or hiding.
    monkeypatch.setattr(visibility, "_cdp", lambda *a, **kw: {"ok": False, "error": "lost window reply"})
    result = instances.set_instance_visible(name, visible=True)
    assert not result["ok"] and instances.load_instances()[name].get("window_target_id")
    with bridge_reaper.command_guard(port, record=True, exclusive=True), browser_context.browser(port) as client:
        lease = context_store.pending(port, entry["browser_id"], 60)
        cid = client.call("Target.createBrowserContext", disposeOnDetach=True)["browserContextId"]
        assert context_store.publish(lease, context_id=cid)
        tab = client.call("Target.createTarget", url="about:blank", background=True, browserContextId=cid)["targetId"]
        state_db.upsert_lease(
            {
                "port": port,
                "contextId": cid,
                "targetId": tab,
                "leaseId": "child",
                "owner": "session-" + context_store.SESSION_ID,
            }
        )
        context_store.closing(context_store.require(cid, port))
        assert cid in client.ids()
        browser_context.reconcile_disconnected(port)
        assert context_store.require(cid, port)["error"] == "context_closing"
    # Disconnecting this client triggers Chrome's disposeOnDetach without a follow-up CLI call.


@pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("AB_E2E") != "1", reason="opt-in macOS named Chrome")
@pytest.mark.parametrize("ab", [{"AB_MANAGED_IDLE_SHUTDOWN": "3", "AB_PRIMARY_LEASE_TTL": "5"}], indirect=True)
@pytest.mark.parametrize("scenario", ["idle", "disconnected"])
def test_named_instance_expires_without_another_command(ab, tmp_path, monkeypatch, scenario):
    import fcntl
    import time

    from agent_browser import cdp

    state = tmp_path / "state"
    state.mkdir()
    modules = Path.home() / ".local/share/agent-browser-cli/node_modules"
    assert (modules / "ws/package.json").is_file()
    (state / "node_modules").symlink_to(modules, target_is_directory=True)
    fixture = tmp_path / "local.html"
    fixture.write_text("<title>Named instance expiry</title>")
    name = "e2e-idle-" + uuid.uuid4().hex[:12]
    registry = state / "instances.json"
    try:
        data = ab("instance-up", "--name", name)["data"]
        profile = Path(data["profile"])
        assert profile.is_relative_to(tmp_path) and not data["headless"]
        assert ab("instance-list")["data"]["instances"][0]["tabs"] == 0
        if scenario == "disconnected":
            _disconnect_named_window(state, name, data["port"], monkeypatch)
        else:
            ab("go", fixture.as_uri(), "--label", name)
        deadline = time.monotonic() + 18
        while name in json.loads(registry.read_text()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert name not in json.loads(registry.read_text())
        assert profile.is_dir() and cdp.version(data["port"]) is None
        with (state / "instance-reaper.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if scenario == "disconnected":
            from agent_browser import context_store, state_db

            assert not context_store.owned(data["port"]) and not state_db.read_leases(port=data["port"])["leases"]
        assert not ab("instance-list")["data"]["instances"]
    finally:
        if registry.exists() and name in json.loads(registry.read_text()):
            ab("instance-down", "--name", name)


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin Agent Chrome required")
def test_headless_popup_and_teardown(ab, managed, local_site, tmp_path):
    # Exercise a real click. A synthetic window.open without a user gesture can
    # be blocked. Headless prevents the fixture's popup taking the user's focus.
    name = "e2e-" + uuid.uuid4().hex[:12]
    label = ("--label", name)
    url, _ = local_site
    result = ab("instance-up", "--name", name, "--headless")["data"]
    try:
        assert Path(result["profile"]).is_relative_to(tmp_path)
        assert result["headless"] and any(item["ok"] for item in result["loaded"])
        entry = ab("instance-list")["data"]["instances"][0]
        assert entry["headless"] and not entry["visible"]
        assert ab("chrome-show", *label, code=1)["failure"]["error_class"] == "headless_instance"
        data = ab("go", url, "--context", "new", *label)["data"]
        tid, cid = data["targetId"], data["contextId"]
        ref = next(item["ref"] for item in data["refs"] if item.get("id") == "popup")
        ab("do", ref, "click", "--tab", tid, *label)
        for _ in range(8):
            listing = ab("tabs", *label)["data"]
            child = next((t for t in listing["tabs"] if t.get("owned") and t["url"] == url + "popup"), None)
            if child:
                break
        assert child and child["lease"]["contextId"] == cid and child["lease"]["policy"] == "opener-owned"
        shot = tmp_path / "popup.png"
        ab("screenshot", "--tab", child["id"], *label, "--output", str(shot))
        assert shot.read_bytes().startswith(b"\x89PNG")
        assert ab("instance-down", "--name", name, code=1)["data"]["error"] == "instance_has_context_leases"
        assert ab("instance-gc", "--dry-run", "--idle-min", "0")["data"]["kept"][0]["reason"] == "context_leased"
        closed = ab("session", *label, "close-context", cid)["data"]
        assert set(closed["closedTabs"]) == {tid, child["id"]}
        # A site can leave only a detached popup after the parent is gone.
        data = ab("go", url, "--context", "new", *label)["data"]
        tid, cid = data["targetId"], data["contextId"]
        ref = next(item["ref"] for item in data["refs"] if item.get("id") == "detached")
        ab("do", ref, "click", "--tab", tid, *label)
        assert not ab("close-tab", tid, *label)["data"]["context"]["disposed"]
        listing = ab("tabs", *label)["data"]
        detached = next(t for t in listing["tabs"] if t["url"] == url + "detached")
        assert detached["lease"]["contextId"] == cid and detached["lease"]["policy"] == "context-owned"
        assert ab("close-tab", detached["id"], *label)["data"]["context"]["disposed"]
        assert not ab("tabs", *label)["data"].get("contexts")
    finally:
        for row in ab("tabs", *label)["data"].get("contexts", []):
            ab("session", *label, "close-context", row["contextId"])
        ab("instance-down", "--name", name)
        assert not ab("instance-list")["data"]["instances"]


_DYNAMIC = """<!doctype html><meta charset="utf-8"><title>Dynamic</title>
<style>section{margin:38px}input,button{margin:3px}</style>
<button id="outside">Other</button>
<section id="panel"><input id="name"><button id="save" onclick="window.n++">Save</button></section>
<article>中文🌿内容<span hidden>hidden-text</span></article>
<script>window.n=0</script>"""


def test_scoped_diff_survives_reorder_but_not_replacement(ab, managed):
    t = managed(_DYNAMIC)
    tab = ("--tab", t)
    view = ("look", "-s", "#panel", "--diff", *tab)
    data = ab(*view)["data"]
    assert data["mode"] == "full" and data["reset"] == "selector"
    assert [r["ref"] for r in data["refs"]] == ["@e2", "@e3"]
    assert ab(*view)["data"]["refs"] == []
    assert ab("do", "@e1", "click", *tab, code=1)["failure"]["error_class"] == "ref_not_found"
    ab(
        "eval",
        """document.querySelector('#panel').insertAdjacentHTML('afterbegin','<button id=new>New</button>')""",
        *tab,
    )
    ab("do", "@e3", "click", "--no-monitor", *tab)
    assert ab("eval", "window.n", *tab)["data"]["value"] == 1
    assert next(r for r in ab(*view)["data"]["refs"] if r.get("id") == "new")["ref"] == "@e4"
    ab("eval", "document.getElementById('save').outerHTML=document.getElementById('save').outerHTML", *tab)
    stale = ab("do", "@e3", "click", *tab, code=1)
    assert stale["failure"]["error_class"] == "stale_ref"
    assert ab("eval", "window.n", *tab)["data"]["value"] == 1
    delta = ab(*view)["data"]
    assert delta["removed"] == ["@e3"] and [r["ref"] for r in delta["refs"]] == ["@e5"]
    ab("eval", "document.getElementById('save').textContent='Delete'", *tab)
    assert ab("do", "@e5", "click", *tab, code=1)["failure"]["error_class"] == "stale_ref"
    assert ab("eval", "window.n", *tab)["data"]["value"] == 1


def test_scoped_text_html_and_errors(ab, managed):
    t = managed(_DYNAMIC)
    tab = ("--tab", t)
    view = ("look", "--text", "-s", "article", *tab)
    short = ab(*view, "--limit", "3")["data"]
    assert short["text"] == "中文🌿" and short["truncated"]
    assert ab(*view)["data"]["text"] == "中文🌿内容"
    assert ab("look", "--text", "-s", "article span", *tab)["data"]["text"] == ""
    simple = ab("look", "-s", "article", "--simplified", *tab)["data"]["simplified"]
    assert "中文🌿内容" in simple and "Other" not in simple and "hidden-text" not in simple
    ab("do", "@e2", "fill", "confirmed", "--no-monitor", *tab)
    assert ab("do", "@e2", "get", "--no-monitor", *tab)["data"]["result"]["text"] == "confirmed"
    for selector, error in [
        ("[", "invalid_selector"),
        ("#absent", "selector_not_found"),
        ("button", "selector_ambiguous"),
    ]:
        reply = ab("look", "-s", selector, *tab, code=1)
        assert reply["failure"]["error_class"] == error and "refs" not in reply["data"]
    assert ab("do", "@e3", "click", *tab, code=1)["failure"]["error_class"] == "ref_not_found"
    result = ab("look", "-s", "#name", "--diff", *tab)["data"]
    assert result["mode"] == "full" and [r["id"] for r in result["refs"]] == ["name"]
    assert ab("look", "--limit", "1", *tab)["data"]["truncated"]


def test_reload_and_ax_never_retarget_actions(ab, managed):
    t = managed(_DYNAMIC)
    tab = ("--tab", t)
    ab("eval", "location.reload()", *tab)
    ab("wait", "load", *tab)
    assert ab("do", "@e3", "click", "--no-monitor", *tab, code=1)["failure"]["error_class"] == "stale_ref"
    assert ab("look", "--diff", *tab)["data"]["reset"] == "documentId"
    ax = ab("look", "--a11y", "--limit", "2", *tab)["data"]
    assert ax["readOnly"] and len(ax["tree"]) == 2 and ax["refs"][0]["ref"].startswith("@a")
    assert ab("do", "@a1", "click", *tab, code=1)["failure"]["error_class"] == "ref_not_found"
    assert ab("eval", "window.n", *tab)["data"]["value"] == 0


def test_scoped_annotation_uses_actual_ref_numbers(ab, managed, tmp_path):
    from PIL import Image

    t = managed(_DYNAMIC)
    tab = ("--tab", t)
    ab("look", "-s", "#panel", *tab)
    annotated = tmp_path / "scope.png"
    plain = tmp_path / "raw.png"
    data = ab("screenshot", "--annotate", "-o", str(annotated), *tab)["data"]
    assert data["annotated"] and data["annotatedRefs"] == ["@e2", "@e3"]
    assert not ab("screenshot", "--no-annotate", "-o", str(plain), *tab)["data"]["annotated"]
    with Image.open(annotated) as a, Image.open(plain) as b:
        assert a.size == b.size
        assert sum(pixel == (22, 77, 188) for pixel in a.convert("RGB").getdata()) > 100
        assert all(pixel != (22, 77, 188) for pixel in b.convert("RGB").getdata())


def test_replaced_form_fields_block_writes(ab, managed, tmp_path):
    t = managed(_FORM_HTML)
    tab = ("--tab", t)
    ids = refs(ab, t)
    f = tmp_path / "sample.txt"
    f.write_text("local fixture")
    ab("eval", "document.querySelector('form').innerHTML=document.querySelector('form').innerHTML", *tab)
    for name, action, value in [
        ("n", "fill", "wrong"),
        ("z", "select", "large"),
        ("f", "upload", str(f)),
        ("n", "press", "Enter"),
        ("g", "hover", ""),
    ]:
        blocked = ab("do", ids[name], action, "--value", value, "--no-monitor", *tab, code=1)
        assert blocked["failure"]["error_class"] == "stale_ref"
    result = ab(
        "eval",
        "[document.getElementById('n').value,document.getElementById('z').value,document.getElementById('f').files.length]",
        *tab,
    )
    assert result["data"]["value"] == ["", "small", 0]
