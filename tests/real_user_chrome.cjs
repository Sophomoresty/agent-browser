// Real extension, Native Messaging, broker and br. Only temporary Chrome profiles and a loopback page.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const { randomBytes, createHash } = require("node:crypto");
const { promisify } = require("node:util");
const { execFile, spawn } = require("node:child_process");
const { once } = require("node:events");
const { setTimeout: delay } = require("node:timers/promises");
const run = promisify(execFile);
const root = path.resolve(__dirname, "..");
const {launchAgentChrome, python} = require("./agent_chrome.cjs");
const work = fs.mkdtempSync("/tmp/agent-browser-native-");
const userHome = path.join(work, "broker");
const extension = path.join(userHome, "extension");
const runtime = path.join(userHome, "runtime");
const profile = path.join(work, "profile");
const env = {...process.env, HOME: work, AGENT_BROWSER_USER_CHROME_HOME: userHome,
  AGENT_BROWSER_STATE_DIR: path.join(work, "state"), AGENT_BROWSER_ARTIFACT_DIR: path.join(work, "artifacts")};
delete env.AGENT_BROWSER_USER_CHROME_RUNTIME;
const quote = s => "'" + s.replaceAll("'", "'\\''") + "'";
const id = randomBytes(6).toString("hex");
const host = "test.br_" + id;
let navigationGate;
const server = http.createServer(async (req, res) => {
  if(req.url==="/redirect"){
    res.writeHead(302,{location:"/arrived"});
    return res.end();
  }
  if(req.url.startsWith("/arrived"))await navigationGate;
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.end('<!doctype html><title>Local form</title><main><h1>Local example</h1>' +
    '<label>Name<input id="entry"></label><button id="go" onclick="out.textContent=entry.value">Save</button>' +
    '<output id="out">Waiting</output><a href="/next" target="_blank">Details</a>' +
    '<a href="/redirect">Follow</a><form action="/arrived"><button>Submit</button></form>' +
    '<input type="password" value="fixture-private-input"></main>');
});
let browser, secondary, third, broker;

async function setup() {
  const installed = (await br(["setup"])).data;
  assert.equal(installed.extension, extension);
  assert.equal(installed.reloadRequired, true);
  const repeated = (await br(["setup"])).data;
  assert.equal(repeated.reloadRequired, false);
  assert.equal(repeated.changed, false);
  const offline = await br(["doctor", "--user"], 1);
  assert.equal(offline.failure.error_class, "broker_offline");
  assert.equal(offline.failure.recovery.extensionPath, extension);
  const bg = path.join(extension, "background.js");
  const text = fs.readFileSync(bg, "utf8");
  assert.equal(text.split("com.agentbrowser.user_chrome").length, 2);
  // Never connect the temporary extension to a user's installed messaging host.
  fs.writeFileSync(bg, text.replace("com.agentbrowser.user_chrome", host));
  const manifest = JSON.parse(fs.readFileSync(path.join(extension, "manifest.json")));
  const hex = createHash("sha256").update(Buffer.from(manifest.key, "base64")).digest("hex").slice(0, 32);
  const eid = Array.from(hex, c => String.fromCharCode(97 + parseInt(c, 16))).join("");
  assert.equal(installed.extensionId, eid);
  assert.equal(installed.nativeHosts.length, 1);
  assert(installed.nativeHosts[0].startsWith(work + path.sep));
  const registered = JSON.parse(fs.readFileSync(installed.nativeHosts[0], "utf8"));
  assert.deepEqual(registered.allowed_origins, ["chrome-extension://" + eid + "/"]);
  const executable = path.join(work, "native");
  fs.writeFileSync(executable, "#!/bin/sh\nexport AGENT_BROWSER_USER_CHROME_HOME=" + quote(env.AGENT_BROWSER_USER_CHROME_HOME) + "\nexec " +
    quote(python) + " -B " + quote(path.join(runtime, "bridge.py")) + " native\n", {mode: 0o700});
  const dir = path.join(profile, "NativeMessagingHosts");
  fs.mkdirSync(dir, {recursive: true});
  fs.writeFileSync(path.join(dir, host + ".json"), JSON.stringify({
    name: host, path: executable, type: "stdio", description: "Isolated br regression",
    allowed_origins: ["chrome-extension://" + eid + "/"]}));
  return eid;
}

async function br(args, code=0, session="fixture") {
  const p = await run(python, ["-B", "-m", "agent_browser", "--session-id", session, ...args],
    {cwd: root, env, timeout: 48000, maxBuffer: 1024*1024}).catch(e => e);
  const output = JSON.parse(p.stdout);
  assert([].concat(code).includes(p.code || 0), JSON.stringify([args[0], output.summary, output.failure, output.data?.released, output.data?.closed]));
  assert.equal(output.ok, (p.code || 0) === 0);
  assert(!p.stdout.includes("fixture-private-input"));
  return output;
}

async function test() {
  const extensionId = await setup();
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const url = "http://127.0.0.1:" + server.address().port + "/";
  async function startBroker() {
    const socket = path.join(userHome, "bridge.sock");
    fs.rmSync(socket, {force:true});
    broker = spawn(python, ["-B", path.join(runtime, "bridge.py"), "broker"], {env, stdio: "ignore"});
    for (let i = 0; i < 60 && !fs.existsSync(socket); i++) await delay(50);
    assert(fs.existsSync(socket) && broker.exitCode === null);
  }
  await startBroker();
  const options = {extension, extensionId};
  browser = await launchAgentChrome(profile, options);
  const isWorker = w => w.url() === "chrome-extension://" + extensionId + "/background.js";
  const worker = browser.serviceWorkers().find(isWorker) ||
    await browser.waitForEvent("serviceworker", {predicate:isWorker, timeout:10000});
  await browser.tracing.start({screenshots: true, snapshots: true});
  for (let i = 0; i < 60; i++) {
    if ((await worker.evaluate(() => chrome.runtime.getManifest().version)) && fs.existsSync(path.join(env.AGENT_BROWSER_USER_CHROME_HOME, "profiles.json"))) break;
    await delay(80);
  }
  if (!fs.existsSync(path.join(env.AGENT_BROWSER_USER_CHROME_HOME, "profiles.json"))) {
    const popup = await browser.newPage();
    await popup.goto(new URL("popup.html", worker.url()).toString());
    const result = await popup.evaluate(() => chrome.runtime.sendMessage({cmd: "status"}));
    throw new Error("isolated Native Messaging unavailable: " + JSON.stringify(result?.data?.lastError ?? result?.code));
  }
  const health = (await br(["--user", "doctor"])).data;
  assert.equal(health.ready, 1);
  assert.equal(health.profiles[0].version,"3.2.1");
  const panel = await browser.newPage();
  try {
    await panel.goto(new URL("popup.html", worker.url()).toString());
    await panel.locator("#connection.connected").waitFor({state: "attached", timeout: 5000});
    assert(await panel.locator("#connection-help").isHidden());
    const help = await panel.locator("#connection-help").textContent();
    assert(help.includes("br doctor --user") && help.includes("agent-browser setup"));
  } finally {
    await panel.close();
  }
  const route = ["--user", "--profile", health.profiles[0].id];
  const secondProfile = path.join(work, "other");
  fs.cpSync(path.join(profile, "NativeMessagingHosts"), path.join(secondProfile, "NativeMessagingHosts"), {recursive:true});
  secondary = await launchAgentChrome(secondProfile, options);
  let other;
  for (let i = 0; i < 50 && !other; i++) {
    const discovery = (await br(["--user", "doctor"])).data;
    other = discovery.profiles.find(p => p.connected && p.id !== health.profiles[0].id);
    if (!other) await delay(100);
  }
  assert(other);
  assert.equal((await br(["--user","tabs"],1)).failure.error_class, "profile_required");
  const route2 = ["--user", "--profile", other.id];
  const outside = secondary.pages()[0];
  await outside.goto(url + "second-profile");
  const untouched = (await br([...route2, "tabs"])).data.tabs[0];
  assert(!untouched.owned && untouched.active && untouched.url === url + "second-profile");
  const groupFor = async tabId => worker.evaluate(async id=>{
    const tab=await chrome.tabs.get(id);
    if(tab.groupId<0)return null;
    const group=await chrome.tabGroups.get(tab.groupId);
    return {id:group.id,title:group.title,color:group.color};
  },tabId);
  const open = (await br([...route, "go", url, "--new-tab", "--task", "查物流"])).data;
  assert.equal(open.created, true);
  assert.equal(open.groupStatus,"grouped");
  assert.equal(open.groupTitle,"查物流 · AB");
  assert.deepEqual(await groupFor(open.tabId),{id:open.groupId,title:open.groupTitle,color:"grey"});
  await worker.evaluate(id=>{
    globalThis.sawBusy=false;
    chrome.tabGroups.onUpdated.addListener(g=>{
      if(g.id===id && g.title==="● 查物流 · AB" && g.color==="purple")globalThis.sawBusy=true;
    });
  },open.groupId);
  const tab = ["--tab", open.targetId];
  const look = async () => (await br([...route, "look", ...tab])).data;
  const ref = (snap, name) => snap.refs.find(e => e.name === name).ref;
  const input = ref(open, "Name");
  const submit = ref(open, "Save");
  const owned = (await br([...route, "tabs"])).data.tabs.find(t => t.owned);
  assert.equal(owned.tabId, open.tabId);
  assert.equal(owned.active, false);
  assert.equal((await br([...route, "look", ...tab], 1, "other")).failure.error_class, "lease_required");
  assert.equal((await br([...route, "go", url, ...tab], 1, "other")).failure.error_class, "tab_busy");
  await br([...route, "do", input, "fill", "Verified", ...tab]);
  assert.equal((await br([...route, "do", submit, "click", ...tab], 1)).failure.error_class, "stale_ref");
  const ready = await look();
  assert(await worker.evaluate(()=>globalThis.sawBusy));
  assert.equal((await groupFor(open.tabId)).title,"查物流 · AB");
  await br([...route, "do", ref(ready, "Save"), "click", ...tab]);
  const page = browser.pages().find(p => p.url() === url);
  assert(page);
  await page.getByText("Verified", {exact:true}).waitFor({timeout:3000});
  assert.equal((await br([...route, "eval", "document.querySelector('output').textContent", ...tab])).data.value, "Verified");
  assert((await br([...route, "look", "--text", ...tab])).data.text.includes("Verified"));
  const response = (await br([...route, "fetch", url+"info", "--max-chars", "45", ...tab])).data.response;
  assert.equal(response.status, 200);
  assert.equal(response.text.length, 45);
  assert.equal((await br([...route, "fetch", "https://other.invalid/", ...tab], 1)).failure.error_class, "origin_mismatch");
  const shot = (await br([...route, "screenshot", ...tab])).data;
  assert(shot.bytes > 1000 && fs.statSync(shot.path).size === shot.bytes && shot.path.startsWith(work));
  const ax = (await br([...route, "browser-cdp-command", "Accessibility.getFullAXTree", ...tab])).data;
  assert(ax.result.nodes.length > 3);
  const link = ref(await look(), "Details");
  const child = (await br([...route, "do", link, "click", ...tab])).data.openedTab;
  assert.equal(child.url, url + "next");
  assert.equal(child.taskName,"查物流");
  assert.equal((await groupFor(child.tabId)).id,open.groupId);
  const otherTask = (await br([...route,"go",url,"--task","核对账单"])).data;
  assert(otherTask.created && otherTask.tabId!==open.tabId && otherTask.groupId!==open.groupId);
  assert.equal((await groupFor(otherTask.tabId)).title,"核对账单 · AB");
  const grouped = (await br([...route,"tabs"])).data.tabs.filter(t=>t.owned);
  assert.equal(grouped.filter(t=>t.groupId===open.groupId && t.groupTitle==="查物流 · AB").length,2);
  assert.equal((await br([...route,"release","--tab",otherTask.targetId])).data.closed,1);
  assert.equal((await br([...route, "look"], 1)).failure.error_class, "tab_required");
  assert.equal((await br([...route, "release", "--tab", child.targetId, "--close-created"])).data.closed, 1);
  const old = ref(await look(), "Save");
  await page.goto(url + "changed");
  assert.equal((await br([...route, "do", old, "click", ...tab], 1)).failure.error_class, "url_changed");
  await br([...route, "go", url + "changed", ...tab]);
  assert.equal((await br([...route, "release", ...tab, "--close-created"], 1)).failure.error_class, "close_protected");
  assert.equal((await br([...route, "release", ...tab])).data.closed, 0);
  assert(!page.isClosed());
  await page.close();
  const original = browser.pages()[0];
  await original.goto(url + "active");
  const current = (await br([...route, "tabs"])).data.tabs.find(t => t.active);
  const pin = ["--tab", current.targetId];
  assert.equal((await br([...route, "go", current.url, ...pin], 1)).failure.error_class, "user_active_tab");
  const borrowed=(await br([...route, "go", current.url, ...pin, "--active", "--task", "校验表单"])).data;
  assert.equal((await groupFor(current.tabId)).title,"校验表单 · AB");
  assert.equal(borrowed.groupStatus,"grouped");
  assert.equal((await br([...route, "release", ...pin, "--close-created"], 1)).failure.error_class, "close_protected");
  assert.equal((await br([...route, "release", ...pin])).data.released, 1);
  assert.equal(await groupFor(current.tabId),null);
  assert.equal(original.url(), url + "active");
  // Neither of the user's two same-URL pages may be implicitly acquired.
  const duplicate = await browser.newPage();
  await duplicate.goto(original.url());
  const privateGroup=await worker.evaluate(async id=>{
    const groupId=await chrome.tabs.group({tabIds:[id]});
    await chrome.tabGroups.update(groupId,{title:"我的资料",color:"blue"});
    return groupId;
  },current.tabId);
  const personal=(await br([...route,"go",original.url(),...pin,"--task","核对资料"])).data;
  assert.equal(personal.groupStatus,"user_group");
  await br([...route,"release",...pin]);
  assert.deepEqual(await groupFor(current.tabId),{id:privateGroup,title:"我的资料",color:"blue"});
  await worker.evaluate(async id=>{
    await chrome.tabs.ungroup([id]);
    await chrome.tabs.update(id,{pinned:true});
  },current.tabId);
  const fixed=(await br([...route,"go",original.url(),...pin,"--task","核对资料"])).data;
  assert.equal(fixed.groupStatus,"pinned");
  await br([...route,"release",...pin]);
  assert(await worker.evaluate(async id=>(await chrome.tabs.get(id)).pinned,current.tabId));
  await worker.evaluate(id=>chrome.tabs.update(id,{pinned:false}),current.tabId);
  // Borrow non-adjacent user tabs and return them without changing the tab strip.
  const samples=[];
  for(let i=0;i<5;i++){
    const p=await browser.newPage();
    await p.goto(url+"position-"+i);
    samples.push(p);
  }
  const order=()=>worker.evaluate(async()=>(await chrome.tabs.query({})).sort((a,b)=>a.index-b.index).map(t=>t.id));
  const beforeBorrow=await order();
  const available=(await br([...route,"tabs"])).data.tabs;
  const shared=[];
  for (const i of [3,0,2]){
    const t=available.find(t=>t.url===samples[i].url());
    const acquired=(await br([...route,"go",t.url,"--task","多页校验","--tab",t.targetId])).data;
    assert(!acquired.created && acquired.groupStatus==="grouped");
    shared.push(acquired.groupId);
  }
  assert.equal(new Set(shared).size,1);
  const restored=(await br([...route,"release","--all"])).data;
  assert(restored.verified && restored.released===3 && restored.closed===0);
  assert.deepEqual(await order(),beforeBorrow);
  for(const p of samples)await p.close();
  const same = (await br([...route, "go", original.url()])).data;
  assert(same.created && same.targetId !== current.targetId);
  const again = (await br([...route, "go", original.url()])).data;
  assert(!again.created && again.targetId === same.targetId);
  assert.equal((await br([...route, "release", "--tab", same.targetId])).data.closed, 1);
  assert.equal(duplicate.url(), original.url());
  assert.equal(browser.pages().length, 2);
  const openTemp = async (part, selected=route, session) =>
    (await br([...selected, "go", url+part, "--new-tab"], 0, session)).data;
  const renamed=await openTemp("rename-group");
  await worker.evaluate(id=>chrome.tabGroups.update(id,{title:"我的任务",color:"blue"}),renamed.groupId);
  const renamedInfo=(await br([...route,"tabs"])).data.tabs.find(t=>t.tabId===renamed.tabId);
  assert(renamedInfo.groupStatus==="user_group" && !renamedInfo.closeEligible);
  assert.equal((await br([...route,"release","--all"])).data.closed,0);
  assert.deepEqual(await groupFor(renamed.tabId),{id:renamed.groupId,title:"我的任务",color:"blue"});
  await browser.pages().find(p=>p.url()===url+"rename-group").close();
  const keep = await openTemp("keep");
  assert.equal((await br([...route, "release", "--tab", keep.targetId, "--keep"])).data.closed, 0);
  assert.equal(await groupFor(keep.tabId),null);
  const viewed = await openTemp("viewed");
  const firstTemp = await openTemp("one");
  const secondTemp = await openTemp("two");
  const separate = await openTemp("other",route,"other");
  const anotherProfile = await openTemp("second",route2);
  const focus = async tabId => worker.evaluate(id=>chrome.tabs.update(id,{active:true}),tabId);
  await focus(viewed.tabId);
  await focus(current.tabId);
  const finished = (await br([...route,"release","--all"])).data;
  assert(finished.verified && finished.released===3 && finished.closed===2);
  assert.deepEqual(finished.closedIds.sort(),[firstTemp.tabId,secondTemp.tabId].sort());
  const survivors = (await br([...route,"tabs"])).data.tabs;
  assert(survivors.some(t=>t.tabId===viewed.tabId && !t.owned && !t.active));
  assert(survivors.some(t=>t.tabId===keep.tabId && !t.owned));
  assert(survivors.some(t=>t.tabId===separate.tabId && t.busy));
  assert((await br([...route2,"tabs"])).data.tabs.some(t=>t.tabId===anotherProfile.tabId && t.owned));
  assert.equal((await br([...route,"release","--all"],0,"other")).data.closed,1);
  assert.equal((await br([...route2,"release","--all"])).data.closed,1);
  for(const part of ["keep","viewed"])await browser.pages().find(p=>p.url()===url+part).close();
  // Deliberately hold the HTTP response until after CDP has acknowledged the
  // input. A URL_CHANGED guard must not result in replaying the input.
  const startNavigation=async (kind)=>{
    const temp=await openTemp("depart");
    const tab=browser.pages().find(p=>p.url()===url+"depart");
    let unblock;
    navigationGate=new Promise(resolve=>{unblock=resolve;});
    const command=kind==="script" ? ["eval","location.href='/arrived'"] :
      kind==="async" ? ["eval","setTimeout(()=>location.assign('/arrived'),40)"] :
      ["do",ref(temp,kind),"click"];
    const result=await br([...route,...command,"--tab",temp.targetId],[0,1]);
    if(!result.ok)assert(result.failure.error_class==="url_changed" && result.failure.replay===false);
    const state=async()=>(await br([...route,"tabs"])).data.tabs.find(t=>t.tabId===temp.tabId);
    const pending=await state();
    assert(pending.owned && pending.agentNavigation==="pending" && !pending.closeEligible);
    const commit=async()=>{
      unblock();
      await tab.waitForURL(u=>u.pathname==="/arrived",{timeout:5000});
    };
    return {temp,tab,state,commit,unblock};
  };
  for(const kind of ["Follow","Submit","script","async"]){
    const {temp,tab,state,commit,unblock}=await startNavigation(kind);
    if(kind==="Submit"){
      const early=br([...route,"release","--all"]);
      await delay(200);
      assert(!tab.isClosed());
      unblock();
      const batch=(await early).data;
      assert(batch.verified && batch.closed===1 && batch.closedIds[0]===temp.tabId);
    }else{
      await commit();
      const landed=await state();
      assert(landed.closeEligible && landed.agentNavigation==="committed");
      const single=(await br([...route,"release","--tab",temp.targetId])).data;
      assert(single.closed===1 && single.verified);
    }
    assert(!await state());
  }
  // Keep a real form pending longer than the ten-second release window. Its
  // siblings must disappear while the HTTP response is still blocked.
  const edgeA=await openTemp("before-submit");
  const held=await startNavigation("Submit");
  const edgeB=await openTemp("after-submit");
  const edges=[edgeA,edgeB];
  const gone=edges.map(t=>browser.pages().find(p=>p.url()===t.url).waitForEvent("close",{timeout:5000}));
  try{
    const [failed]=await Promise.all([br([...route,"release","--all"],1),...gone]);
    assert(!held.tab.isClosed());
    assert.equal(failed.failure.error_class,"release_partial");
    assert(!failed.failure.replay && failed.data.verified===false);
    assert.deepEqual(failed.data.releasedIds,edges.map(t=>t.tabId));
    assert.deepEqual(failed.data.closedIds,failed.data.releasedIds);
    assert.deepEqual(failed.data.failures,[{tabId:held.temp.tabId,code:"NAVIGATION_PENDING"}]);
    assert.deepEqual(failed.data.remainingIds,[held.temp.tabId]);
    assert.equal((await held.state()).agentNavigation,"pending");
  }finally{
    await held.commit();
  }
  const afterCommit=(await br([...route,"release","--all"])).data;
  assert(afterCommit.verified);
  assert.deepEqual(afterCommit.closedIds,[held.temp.tabId]);
  console.log(JSON.stringify({pendingIsolated:true,readyClosed:2,pendingClosedAfterCommit:true}));
  const taken=await startNavigation("Follow");
  await focus(taken.temp.tabId);
  await focus(current.tabId);
  await taken.commit();
  assert.equal((await br([...route,"release","--all"])).data.closed,0);
  assert(!taken.tab.isClosed() && !(await taken.state()).owned);
  await taken.tab.close();
  const manual=await startNavigation("script");
  await manual.commit();
  await manual.tab.goto(url+"manual");
  assert.equal((await br([...route,"release","--all"])).data.closed,0);
  assert(!manual.tab.isClosed() && !(await manual.state()).owned);
  await manual.tab.close();
  const replaced=await startNavigation("Follow");
  await replaced.tab.goto(url+"external");
  replaced.unblock();
  assert.equal((await br([...route,"release","--all"])).data.closed,0);
  assert(!replaced.tab.isClosed() && !(await replaced.state()).owned && replaced.tab.url()===url+"external");
  await replaced.tab.close();
  console.log(JSON.stringify({sameTab:true,redirect:true,submission:true,script:true,lateScript:true,takeover:true,replaced:true}));
  const final = (await br([...route, "tabs"])).data;
  assert(!final.tabs.some(t => t.owned) && !final.leases.length);
  assert.equal(outside.url(), url + "second-profile");
  assert.equal(await outside.locator("output").textContent(), "Waiting");
  const second = (await br([...route2,"tabs"])).data;
  assert(!second.tabs.some(t => t.owned) && !second.leases.length);

  // End the real stdio client without calling browser_release. Only its new tab should disappear.
  const mcp = spawn(python, ["-B","-m","agent_browser","mcp"],
    {cwd:root, env:{...env,AB_DISABLE_RUNTIME:"1"}, stdio:["pipe","pipe","inherit"], timeout:25000});
  const exited = once(mcp,"close");
  const chunks = [];
  mcp.stdout.on("data", chunk => chunks.push(chunk));
  mcp.stdin.end(JSON.stringify({jsonrpc:"2.0",id:1,method:"tools/call",params:{
    name:"browser_open",arguments:{profileId:other.id,url:url+"mcp-cleanup",reuse:"never",taskName:"MCP 回归"}
  }})+"\n");
  assert.equal((await exited)[0],0);
  const receipt = JSON.parse(Buffer.concat(chunks).toString()).result.structuredContent;
  assert(receipt.created && receipt.id !== untouched.tabId && receipt.url === url+"mcp-cleanup");
  assert.equal(receipt.groupTitle,"MCP 回归 · AB");
  const afterMcp = (await br([...route2,"tabs"])).data;
  assert.deepEqual(afterMcp.tabs.map(t=>t.tabId),[untouched.tabId]);
  assert(!afterMcp.tabs[0].busy && !afterMcp.tabs[0].owned && outside.url()===untouched.url);

  // A third independently installed profile must never inherit another profile's route.
  const thirdProfile = path.join(work, "third");
  fs.cpSync(path.join(profile, "NativeMessagingHosts"), path.join(thirdProfile, "NativeMessagingHosts"), {recursive:true});
  async function waitProfiles(n, recovering=false) {
    const deadline = Date.now() + (recovering ? 65000 : 10000);
    while (Date.now() < deadline) {
      const result = await br(["doctor", "--user"], recovering ? [0,1] : 0);
      if (!result.ok) assert.equal(result.failure.error_class, "no_profile");
      const report = result.data;
      if (report.ready === n && report.registered === 3) return report;
      await delay(recovering ? 800 : 100);
    }
    assert.fail("Unexpected number of connected profiles, expected " + n);
  }
  third = await launchAgentChrome(thirdProfile, options);
  const triple = await waitProfiles(3);
  const thirdId = triple.profiles.find(p => p.id !== route[2] && p.id !== other.id).id;
  const route3 = ["--user", "--profile", thirdId];
  const exercise = async (context, selection, value) => {
    const local = context.pages()[0];
    await local.goto(url + "three-profiles");
    const tab = (await br([...selection, "tabs"])).data.tabs.find(t => t.url === local.url());
    assert(tab && tab.active && !tab.owned);
    const pin = ["--tab",tab.targetId];
    try {
      const opened = (await br([...selection,"go",local.url(),"--active",...pin])).data;
      assert.equal(opened.profileId,selection[2]);
      await br([...selection,"do",ref(opened,"Name"),"fill",value,...pin]);
      const fresh = (await br([...selection,"look",...pin])).data;
      await br([...selection,"do",ref(fresh,"Save"),"click",...pin]);
      assert.equal(await local.locator("output").textContent(), value);
    } finally {
      await br([...selection,"release",...pin]);
    }
    const result = (await br([...selection,"tabs"])).data;
    assert(!result.tabs.some(t=>t.owned) && !result.leases.length);
  };
  await exercise(secondary,route2,"Only two");
  await exercise(third,route3,"Only three");
  assert.equal(await outside.locator("output").textContent(), "Only two");
  assert.equal(await original.locator("output").textContent(), "Waiting");
  await third.close();
  third = null;
  await waitProfiles(2);
  assert.equal((await br([...route3,"tabs"],1)).failure.error_class, "profile_offline");
  assert.equal((await br(["tabs","--user"],1)).failure.error_class, "profile_required");
  third = await launchAgentChrome(thirdProfile, options);
  const reconnected = await waitProfiles(3);
  assert(reconnected.profiles.some(p => p.id === thirdId && p.connected));
  await exercise(third,route3,"Third reconnected");
  assert.equal(await outside.locator("output").textContent(), "Only two");

  // Lose the temporary broker while all three windows stay open. No extension reload.
  const routes = [route, route2, route3];
  const tabIds = () => Promise.all(routes.map(async r => (await br([...r, "tabs"])).data.tabs.map(t=>t.targetId).sort()));
  const before = await tabIds();
  const stopped = once(broker, "exit");
  assert(broker.kill());
  await stopped;
  await startBroker();
  const recovered = await waitProfiles(3, true);
  assert.deepEqual(recovered.profiles.filter(p=>p.connected).map(p=>p.id).sort(), routes.map(r=>r[2]).sort());
  assert.deepEqual(await tabIds(), before);
  await exercise(third,route3,"Automatic recovery");
  assert.equal(await outside.locator("output").textContent(), "Only two");
  const trace = path.join(work, "trace.zip");
  await browser.tracing.stop({path: trace});
  assert(fs.statSync(trace).size > 1000);
  const result = {app: "Agent Chrome", chrome: browser.browser().version(), bridge: health.profiles[0].version,
    profiles: 3, taskGroups:true, reconnected: true, brokerRecovered: true, mcpEof: true, trace: true, screenshot: true, popup: true, leases: final.leases.length};
  if(process.argv.includes("--idle")){
    // The idle check needs only the first profile. Release the other windows
    // and finish tracing before leaving the page alone for ten minutes.
    await third.close();
    third=null;
    await secondary.close();
    secondary=null;
    const started=Date.now();
    const beforeIdle=await order();
    const live=(await br([...route,"tabs"])).data.tabs.find(t=>!t.active && !t.owned);
    const loan=(await br([...route,"go",live.url,"--tab",live.targetId,"--task","空闲归还"])).data;
    assert(!loan.created && loan.groupStatus==="grouped");
    const {temp:idle,tab:idlePage,commit}=await startNavigation("Follow");
    await commit();
    assert(idlePage && idle.created && idle.groupId===loan.groupId);
    console.log(JSON.stringify({idleStarted:true,borrowedAndCreated:true,group:loan.groupTitle}));
    await idlePage.waitForEvent("close",{timeout:12*60*1000});
    assert(Date.now()-started>=10*60*1000);
    const afterIdle=(await br([...route,"tabs"])).data;
    assert(!afterIdle.leases.length && !afterIdle.tabs.some(t=>t.tabId===idle.tabId));
    assert.equal(await groupFor(loan.tabId),null);
    assert.deepEqual(await order(),beforeIdle);
    assert.equal(browser.pages().length,2);
    Object.assign(result,{idleVerified:true,loanRestored:true,elapsedSeconds:Math.round((Date.now()-started)/1000)});
  }
  return result;
}

test().finally(async () => {
  const closed=await Promise.allSettled([third,secondary,browser].filter(Boolean).map(ctx=>ctx.close()));
  if (broker && broker.exitCode === null) {
    const exited = once(broker, "exit");
    broker.kill();
    await exited;
  }
  if(server.listening)await new Promise(resolve=>server.close(resolve));
  fs.rmSync(work, {recursive:true, force:true});
  for(const close of closed)if(close.status==="rejected")throw close.reason;
}).then(result=>console.log(JSON.stringify({ok:true,...result,cleaned:true})))
  .catch(e=>{console.error(e);process.exitCode=1;});
