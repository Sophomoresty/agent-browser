"""Exercise the real QA launcher without running a browser or using a local profile."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("node"), reason="macOS QA launcher")


@pytest.fixture
def launcher(tmp_path):
    home = tmp_path.resolve()
    binary = home / "Applications/Agent Chrome.app/Contents/MacOS/Google Chrome"
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o700)
    prepare = home / "prepare"
    prepare.write_text('#!/bin/sh\nprintf "%s" "$PREPARED"\n')
    prepare.chmod(0o700)
    driver = home / "node_modules/@playwright/test"
    driver.mkdir(parents=True)
    (driver / "index.js").write_text("""
const fs = require("node:fs");
const log = event => fs.appendFileSync("events", JSON.stringify(event)+"\\n");
exports.chromium = {async launchPersistentContext(profile, options) {
  log({profile, ...options});
  const session = {
    async send(method, params) {
      log({method, params});
      if (method==="Browser.getBrowserCommandLine") {
        const args = [options.executablePath, "--user-data-dir="+profile, "--remote-debugging-pipe", ...options.args];
        if (!process.env.NO_MOCK) args.push("--use-mock-keychain");
        return {arguments:args};
      }
      return {id:process.env.EXTENSION_ID || "fixture"};
    },
    async detach(){log("detach");}
  };
  return {browser:()=>({newBrowserCDPSession:async()=>session}),close:async()=>log("close")};
}};
""")
    module = Path(__file__).with_name("agent_chrome.cjs")

    def run(*, extension=False, prepared=None, **extra):
        env = dict(os.environ, HOME=str(home), AB_TEST_PYTHON=str(prepare), BR_QA_ROOT=str(home), **extra)
        env["PREPARED"] = json.dumps(prepared or {"ok": True, "binary": str(binary)})
        env["AGENT_BROWSER_CHROME_BINARY"] = "/unrelated-browser"
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(home / "empty-cache")
        options = {"extension": str(home / "extension"), "extensionId": "fixture"} if extension else {}
        js = """const {launchAgentChrome}=require(process.argv[1]);
            launchAgentChrome(process.cwd(),JSON.parse(process.argv[2])).then(ctx=>ctx.close());"""
        result = subprocess.run(
            ["node", "-e", js, str(module), json.dumps(options)], cwd=home, env=env, capture_output=True, timeout=8
        )
        events = home / "events"
        return result, [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else []

    return run


@pytest.mark.parametrize("extension", [True, False])
def test_qa_uses_only_agent_chrome(launcher, tmp_path, extension):
    result, events = launcher(extension=extension)
    assert result.returncode == 0, result.stderr
    options = events[0]
    assert (
        Path(options["executablePath"])
        == tmp_path.resolve() / "Applications/Agent Chrome.app/Contents/MacOS/Google Chrome"
    )
    assert not options["headless"] and "--use-mock-keychain" not in options["ignoreDefaultArgs"]
    assert ("--remote-debugging-port=0" in options["args"]) is not extension
    assert ("--enable-unsafe-extension-debugging" in options["args"]) is extension
    assert events[1]["method"] == "Browser.getBrowserCommandLine"
    assert events[-2:] == ["detach", "close"]
    if extension:
        assert events[2] == {
            "method": "Extensions.loadUnpacked",
            "params": {"path": str(tmp_path.resolve() / "extension")},
        }
    else:
        assert len(events) == 4


@pytest.mark.parametrize("prepared", [{"ok": False, "error": "not available"}, {"ok": True, "binary": "/unrelated"}])
def test_qa_never_falls_back_to_default_browser(launcher, prepared):
    result, events = launcher(prepared=prepared)
    assert result.returncode != 0 and events == []


@pytest.mark.parametrize("fault", [{"NO_MOCK": "1"}, {"EXTENSION_ID": "other"}])
def test_qa_closes_rejected_context(launcher, fault):
    result, events = launcher(extension=True, **fault)
    assert result.returncode != 0 and events[-2:] == ["detach", "close"]
    assert sum(isinstance(event, dict) and "executablePath" in event for event in events) == 1
