// Shared macOS test launcher. Playwright drives the verified Agent Chrome app
// with a disposable user-data directory. Never let it select a browser.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {execFileSync} = require("node:child_process");
const home = require("node:os").homedir();
const root = path.resolve(__dirname, "..");
const python = process.env.AB_TEST_PYTHON || path.join(root, ".venv/bin/python");
const qa = process.env.BR_QA_ROOT || path.join(home, ".local/opt/br-qa");
const {chromium} = require(path.join(qa, "node_modules/@playwright/test"));

function prepareAgentChrome() {
  assert.equal(process.platform, "darwin", "Agent Chrome tests require macOS");
  const result = JSON.parse(execFileSync(python, ["-B", "-c",
    "import json; from agent_browser.darwin_chrome import ensure_test_chrome_app; print(json.dumps(ensure_test_chrome_app()))",
  ], {cwd: root, encoding: "utf8", timeout: 240000}));
  assert(result.ok, result.error || "Agent Chrome is unavailable");
  const binary = path.join(home, "Applications/Agent Chrome.app/Contents/MacOS/Google Chrome");
  assert.equal(result.binary, binary);
  assert.equal(fs.realpathSync(binary), binary);
  fs.accessSync(binary, fs.constants.X_OK);
  return binary;
}

const executablePath = prepareAgentChrome();
async function launchAgentChrome(profile, {extension, extensionId} = {}) {
  // Keep Playwright's macOS --use-mock-keychain switch. ignoreDefaultArgs
  // also strips matching user arguments.
  const args = ["--enable-automation", "--proxy-server=http://127.0.0.1:7890",
    "--disable-background-networking", "--no-first-run"];
  // Extension installation uses the private Playwright pipe only. The
  // comparison harness instead needs a loopback endpoint for the three CLIs.
  args.push(extension ? "--enable-unsafe-extension-debugging" : "--remote-debugging-port=0");
  const context = await chromium.launchPersistentContext(profile, {
    executablePath, headless: false, args,
    ignoreDefaultArgs: extension ? ["--disable-extensions"] : [],
  });
  try {
    const session = await context.browser().newBrowserCDPSession();
    try {
      const {arguments: argv} = await session.send("Browser.getBrowserCommandLine");
      assert.equal(argv[0], executablePath);
      assert(argv.includes("--use-mock-keychain"), "Missing test keychain isolation");
      const profileArg = argv.find(s=>s.startsWith("--user-data-dir="));
      assert.equal(fs.realpathSync(profileArg.slice("--user-data-dir=".length)), fs.realpathSync(profile));
      assert(argv.includes("--proxy-server=http://127.0.0.1:7890") && !argv.some(s=>s.startsWith("--headless")));
      if (extension) {
        assert(argv.includes("--remote-debugging-pipe") && !argv.some(s=>s.startsWith("--remote-debugging-port")));
        const {id} = await session.send("Extensions.loadUnpacked", {path: extension});
        assert.equal(id, extensionId, "Unexpected test extension");
      }
    } finally {
      await session.detach();
    }
    return context;
  } catch (error) {
    await context.close().catch(()=>{});
    throw error;
  }
}

module.exports = {launchAgentChrome, python, qa};
