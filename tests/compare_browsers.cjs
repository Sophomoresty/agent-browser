// Compare explicit CDP connections to an identical loopback form, one disposable browser per tool.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { once } = require("node:events");
const { execFile } = require("node:child_process");
const run = require("node:util").promisify(execFile);
const home = require("node:os").homedir();
const qa = process.env.BR_QA_ROOT || path.join(home, ".local/opt/br-qa");
process.env.PLAYWRIGHT_BROWSERS_PATH = process.env.BR_QA_BROWSERS || path.join(home, ".local/share/browser-binaries/playwright");
const {chromium} = require(path.join(qa, "node_modules/@playwright/test"));
const server = require("node:http").createServer((req,res)=>{
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.end('<!doctype html><title>Form fixture</title><main><label>Name<input id="entry"></label>' +
    '<button id="save" onclick="out.textContent=entry.value;window.submits++">Save</button>' +
    '<output id="out">Waiting</output><script>window.submits=0</script></main>');
});
const tools = {
  br: path.join(home, ".local/bin/br"),
  playwright: path.join(qa, "node_modules/.bin/playwright-cli"),
  vercel: path.join(qa, "node_modules/.bin/agent-browser"),
};

async function exercise(name) {
  const dir = fs.mkdtempSync("/tmp/brqa-");
  const session = "qa" + path.basename(dir).split("-").at(-1).toLowerCase();
  const profile = path.join(dir,"profile");
  const browser = await chromium.launchPersistentContext(profile, {
    headless:false, args:["--remote-debugging-port=0","--proxy-server=http://127.0.0.1:7890",
                         "--disable-background-networking","--no-first-run"],
  });
  const port = fs.readFileSync(path.join(profile, "DevToolsActivePort"), "utf8").split(/\s/)[0];
  assert(Number(port)>19231);
  const url = "http://127.0.0.1:" + server.address().port + "/";
  const env = {PATH:process.env.PATH, HOME:dir, TMPDIR:dir, LANG:"en_US.UTF-8",
    npm_config_offline:"true"};
  const prefix = name==="playwright"?["-s="+session]:["--session",session,"--json"];
  if (name==="br") {
    prefix.splice(0,prefix.length,"--session-id",session);
    env.AGENT_BROWSER_CHROME_PORT=port;
    env.AGENT_BROWSER_STATE_DIR=path.join(dir,"state");
    fs.mkdirSync(env.AGENT_BROWSER_STATE_DIR);
    fs.symlinkSync(path.join(home,".local/share/agent-browser-cli/node_modules"),path.join(env.AGENT_BROWSER_STATE_DIR,"node_modules"));
  } else if (name==="vercel") {
    env.AGENT_BROWSER_NAMESPACE=session;
    env.AGENT_BROWSER_IDLE_TIMEOUT_MS="60000";
    env.AGENT_BROWSER_SOCKET_DIR=path.join(dir,"sockets");
  }
  let calls=0,bytes=0;
  const elapsed = [], sizes=[];
  const command = async (...args) => {
    const p = await run(tools[name], [...prefix,...args], {env,cwd:dir,timeout:18000}).catch(e=>e);
    if (p.code) throw new Error([name,args[0],p.code,p.stdout?.slice(0,360),p.stderr?.slice(0,360)].join(" "));
    calls++;
    bytes+=Buffer.byteLength(p.stdout);
    if (name === "playwright") {
      assert(!p.stdout.includes("### Error"), p.stdout.slice(0,500));
      return p.stdout;
    }
    const data = JSON.parse(p.stdout);
    assert(data.ok || data.success, name + " action failed");
    return data.data;
  };
  const start=performance.now();
  try {
    if(name==="playwright") await command("attach","--cdp=http://127.0.0.1:"+port,"--idle-timeout=45000");
    if(name==="vercel") await command("connect",port);

    const connectMs = Math.round(performance.now() - start);
    const read = async (id, label) => {
      if(name==="br") {
        const data = await command("look");
        return data.refs.find(e=>e.id===id).ref;
      }
      if(name==="vercel") {
        const data = await command("snapshot","-i");
        return "@"+Object.keys(data.refs).find(k=>data.refs[k].name===label);
      }
      const output = await command("snapshot");
      return output.split("\n").find(line=>line.includes('"'+label+'"')).match(/\[ref=(\w+)\]/)[1];
    };
    for(let i=0;i<6;i++) {
      bytes=0; calls=0;
      const before=performance.now();
      const target=url+"trial-"+i;
      const value="Local-"+i;
      await command(name==="br"?"go":name==="playwright"?"goto":"open",target);
      const input = await read("entry","Name");
      if(name==="br") await command("do",input,"fill",value);
      else await command("fill",input,value);
      const button=await read("save","Save");
      if(name==="br") await command("do",button,"click");
      else await command("click",button);
      const expr="document.getElementById('out').textContent";
      const check=await command("eval",name==="playwright"?"()=>"+expr:expr);
      if(name==="playwright") assert(check.includes('"'+value+'"'),check);
      else assert.equal(name==="br"?check.value:check.result, value);
      sizes.push(bytes);
      elapsed.push(Math.round(performance.now()-before));
      assert.equal(calls,6);
      const page=browser.pages().find(p=>p.url()===target);
      assert(page);
      assert.deepEqual(await page.evaluate(()=>[window.submits,document.getElementById("out").textContent]),[1,value]);
    }
    const median=a=>a.slice(1).sort((a,b)=>a-b)[2];
    const version=(await run(tools[name], [name==="br"?"version":"--version"], {cwd:dir,env})).stdout.trim();
    return {name,version:name==="br"?JSON.parse(version).data.version:version,
      browser:browser.browser().version(),connectMs,rounds:elapsed.length,commands:calls,elapsed,bytes:sizes,
      medianWarmMs:median(elapsed),medianWarmBytes:median(sizes)};

  } finally {
    if (name==="playwright") await command("detach").catch(()=>{});
    if (name==="vercel") await command("close").catch(()=>{});
    await browser.close().catch(()=>{});
    fs.rmSync(dir,{recursive:true,force:true});
  }
}
(async()=>{
  server.listen(0,"127.0.0.1");
  await once(server,"listening");
  try {
    const rows=[];
    for(const tool of Object.keys(tools)) rows.push(await exercise(tool));
    console.log(JSON.stringify({ok:true, rows}));
  } finally { server.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
