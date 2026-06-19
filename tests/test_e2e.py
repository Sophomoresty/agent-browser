"""End-to-end verification tests for agent-browser-cli v1.0.

These tests require a running Chrome instance (bridge-up).
Run with: pytest tests/test_e2e.py -v --timeout=60
Skip if no Chrome: pytest tests/test_e2e.py -v -k "not e2e"
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

AB = "agent-browser-cli"
TIMEOUT = 30


def ab(*args: str, timeout: int = TIMEOUT) -> dict:
    """Run ab command and return parsed JSON output."""
    cmd = [AB, *args, "--compact"]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    stdout = result.stdout.strip()
    # Handle multi-line output (take last JSON line)
    for line in reversed(stdout.splitlines()):
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    return {"ok": False, "raw": stdout[:500], "stderr": result.stderr[:500], "code": result.returncode}


def chrome_available() -> bool:
    """Check if Chrome bridge is running."""
    result = ab("bridge-health")
    return result.get("ok", False)


skip_no_chrome = pytest.mark.skipif(not chrome_available(), reason="Chrome bridge not running (run: ab bridge-up)")


@pytest.fixture(scope="session", autouse=True)
def _bridge_warm():
    """Warm the Chrome bridge once before any Chrome-dependent test runs.

    Without this, the first `go` in a test pays the bridge cold-start cost
    (Chrome launch + extension load + initial snapshot), which can exceed a
    single test's 30s timeout and makes results depend on whether an earlier
    test happened to leave the bridge running. `bridge-up` is idempotent, so
    this is a fast no-op when the bridge is already healthy.
    """
    if chrome_available():
        # Already warm: nothing to pay, and a bridge-up round-trip would only
        # add latency.
        return
    # A generous, fixture-scoped budget so the cold start is not charged
    # against any individual test's per-test timeout.
    ab("bridge-up", timeout=90)


# === Scenario 1: CLI basics ===


class TestCliBasics:
    def test_schema(self):
        result = ab("schema")
        assert result.get("ok") is True

    def test_doctor(self):
        result = ab("doctor")
        assert "ok" in result

    def test_unknown_command_exit_code(self):
        r = subprocess.run([AB, "nonexistent", "--compact"], capture_output=True, text=True)
        assert r.returncode != 0

    def test_jq_filter(self):
        r = subprocess.run([AB, "--jq", ".ok", "schema"], capture_output=True, text=True, timeout=10)
        assert "true" in r.stdout.strip()


# === Scenario 2: Adapter system ===


class TestAdapters:
    def test_adapter_list(self):
        result = ab("adapter", "list")
        assert result.get("ok") is True
        assert result.get("data", {}).get("count", 0) >= 25

    def test_adapter_info_douyin(self):
        result = ab("adapter", "info", "douyin")
        assert result.get("ok") is True
        assert "douyin" in result.get("data", {}).get("name", "").lower()

    def test_adapter_info_unknown(self):
        result = ab("adapter", "info", "nonexistent_xyz")
        assert result.get("ok") is False


# === Scenario 3: DOM simplify ===


class TestDomSimplify:
    def test_simplify_via_accel(self):
        html = (
            "<html><head><style>x{}</style></head><body><h1>Title</h1><script>x()</script><p>Content</p></body></html>"
        )
        payload = json.dumps({"html": html, "mode": "simplified"})
        r = subprocess.run(["ab-accel", "dom-simplify"], input=payload, capture_output=True, text=True, timeout=10)
        data = json.loads(r.stdout)
        assert data["ok"] is True
        assert "Title" in data["simplified"]
        assert "script" not in data["simplified"].lower()
        assert int(data["reduction"].rstrip("%")) > 40


# === Scenario 4: Batch execution ===
#
# These exercise batch *orchestration* (sequencing, conditional skip, variable
# store), so they use `schema` — a bridge-independent command whose ok is
# always true — rather than `doctor`, whose ok reflects bridge health and would
# make the result depend on whether Chrome happens to be running.


class TestBatch:
    def test_batch_sequential(self):
        commands = json.dumps(
            [
                {"cmd": "schema"},
                {"cmd": "schema"},
            ]
        )
        result = ab("batch", "--commands", commands)
        assert result.get("ok") is True
        assert result.get("data", {}).get("passed") == 2

    def test_batch_conditional_skip(self):
        commands = json.dumps(
            [
                {"cmd": "schema"},
                {"cmd": "schema", "if_prev_ok": True},
            ]
        )
        result = ab("batch", "--commands", commands)
        assert result.get("ok") is True
        assert result.get("data", {}).get("passed") == 2

    def test_batch_variable_store(self):
        commands = json.dumps(
            [
                {"cmd": "schema", "store_as": "schema_result"},
            ]
        )
        result = ab("batch", "--commands", commands)
        assert result.get("ok") is True
        assert result.get("data", {}).get("variables") is not None


# === Scenario 5: Vault ===


class TestVault:
    def test_vault_lifecycle(self):
        ab("vault", "add", "--name", "e2e-test", "--username", "user", "--password", "pass")
        result = ab("vault", "list")
        assert "e2e-test" in str(result.get("data", {}).get("names", []))
        ab("vault", "remove", "--name", "e2e-test")
        result2 = ab("vault", "list")
        assert "e2e-test" not in str(result2.get("data", {}).get("names", []))


# === Scenario 6: Exit codes ===


class TestExitCodes:
    def test_success_exit_0(self):
        r = subprocess.run([AB, "schema", "--compact"], capture_output=True, text=True)
        assert r.returncode == 0

    def test_invalid_args_exit_2(self):
        r = subprocess.run([AB, "--compact"], capture_output=True, text=True)
        assert r.returncode == 2


# === Scenario 7-12: Chrome-dependent tests ===


@skip_no_chrome
class TestNavigation:
    def test_go_and_look(self):
        result = ab("go", "https://example.com", "--agent")
        assert "@e" in result.get("raw", result.get("data", {}).get("url", "")) or result.get("ok")

    def test_look_simplified(self):
        ab("go", "https://example.com")
        result = ab("look", "--simplified")
        assert result.get("ok") is True
        data = result.get("data", {})
        assert "simplified" in data or "reduction" in data

    def test_look_a11y(self):
        ab("go", "https://example.com")
        result = ab("look", "--a11y")
        assert result.get("ok") is True
        assert result.get("data", {}).get("ref_count", 0) > 0

    def test_wait_load(self):
        ab("go", "https://example.com")
        result = ab("wait", "load")
        assert result.get("ok") is True


@skip_no_chrome
class TestScreenshot:
    def test_screenshot_annotated(self):
        ab("go", "https://example.com")
        result = ab("screenshot", "--annotate", "--output", "/tmp/ab_e2e_shot.png")
        assert result.get("ok") is True
        assert os.path.exists("/tmp/ab_e2e_shot.png")
        os.remove("/tmp/ab_e2e_shot.png")


@skip_no_chrome
class TestNetwork:
    def test_network_start_stop(self):
        result = ab("network", "start")
        assert "ok" in result


# === Scenario 13: ab-accel daemon ===


class TestAccelDaemon:
    def test_accel_subprocess(self):
        payload = json.dumps({"html": "<p>hello</p>"})
        r = subprocess.run(["ab-accel", "dom-simplify"], input=payload, capture_output=True, text=True, timeout=5)
        assert r.returncode == 0
        data = json.loads(r.stdout)
        assert data["ok"] is True

    def test_accel_json_extract(self):
        payload = json.dumps({"data": {"a": {"b": 42}}, "path": ".a.b"})
        r = subprocess.run(["ab-accel", "json-extract"], input=payload, capture_output=True, text=True, timeout=5)
        data = json.loads(r.stdout)
        assert data["ok"] is True
        assert data["result"] == 42


# === Scenario A-C: Phase 4 end-to-end regression (simphtml + rich actions) ===


def _stage_fixture(name: str, html: str) -> str:
    """Write an HTML fixture to a Windows-accessible dir and return its file URL,
    or "" when not on WSL/Windows (caller skips)."""

    try:
        from agent_browser.bridge import _wsl_to_windows_path
        from agent_browser.config import WINDOWS_HOME
    except Exception:
        return ""
    d = WINDOWS_HOME / "AppData/Local/agent-browser-cli/e2e"
    d.mkdir(parents=True, exist_ok=True)
    dest = d / name
    dest.write_text(html, encoding="utf-8")
    win = _wsl_to_windows_path(dest)
    if not win:
        return ""
    return "file:///" + win.replace("\\", "/")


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


@skip_no_chrome
class TestPhase4E2E:
    def test_scenario_a_login_flow(self):
        url = _stage_fixture("login.html", _LOGIN_HTML)
        if not url:
            pytest.skip("fixture staging unavailable")
        ab("go", url)
        ab("look")
        ab("do", "@e1", "fill", "--value", "alice")
        ab("do", "@e2", "fill", "--value", "pw")
        r = ab("do", "@e3", "click", "--wait", "#welcome")
        assert r.get("ok") is True
        val = ab("eval", "document.getElementById('welcome').textContent")
        assert "Welcome alice" in str(val.get("data", {}).get("value", ""))

    def test_scenario_b_form_submit(self, tmp_path):
        url = _stage_fixture("form.html", _FORM_HTML)
        if not url:
            pytest.skip("fixture staging unavailable")
        upload = tmp_path / "u.txt"
        upload.write_text("data", encoding="utf-8")
        ab("go", url)
        ab("look")
        ab("do", "@e1", "fill", "--value", "Bob", "--no-monitor")
        ab("do", "@e2", "select", "--value", "large", "--no-monitor")
        ab("do", "@e3", "upload", "--value", str(upload), "--no-monitor")
        r = ab("do", "@e4", "click", "--wait", "#r")
        assert r.get("ok") is True
        val = ab("eval", "document.getElementById('r').textContent")
        text = str(val.get("data", {}).get("value", ""))
        assert "size=large" in text and "files=1" in text

    def test_scenario_c_iframe_action(self):
        url = _stage_fixture("iframe.html", _IFRAME_HTML)
        if not url:
            pytest.skip("fixture staging unavailable")
        ab("go", url)
        ab("do", "#inner", "fill", "--frame", "iframe#fr", "--value", "FRAME_OK")
        r = ab("do", "#inner", "get", "--frame", "iframe#fr")
        assert r.get("ok") is True
        assert "FRAME_OK" in str(r.get("data", {}).get("result", {}).get("text", ""))

    def test_perf_look_under_3s(self):
        import time

        ab("go", "https://example.com")
        t = time.time()
        r = ab("look")
        assert r.get("ok") is True
        assert time.time() - t < 3.0

