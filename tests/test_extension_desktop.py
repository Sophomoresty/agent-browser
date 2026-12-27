"""Offline native desktop adapter tests using real AX labels and no live browser."""

import json
import shutil
import subprocess

import pytest

from agent_browser.user_chrome_bundle.install import DEFAULT_EXTENSION_ID
from agent_browser.user_chrome_windows import DESKTOP_DRIVER

_NATIVE = r"""
const assert = require("node:assert/strict");
const dir = "/tmp/test installation/extension";
const plan = {app:"com.google.Chrome",windowId:101,tabId:10,extension:dir,extensionId:EXTENSION_ID};
const panel = "0 标准窗口 扩展程序 - Google Chrome - Fixture, URL: chrome://extensions/, Secondary Actions: Raise\n" +
    "  2 HTML 内容 扩展程序, URL: chrome://extensions/\n" +
    "    4 切换 开发者模式, Value: on\n    5 按钮 加载未打包的扩展程序\n" +
    "  6 标签 (settable, boolean) Agent Browser - project, Value: off";
const dialog = "0 表单 Description: 打开, ID: open-panel, Secondary Actions: Raise\n  8 文本 选择扩展程序目录。\n";
const go = "0 表单 ID: GoToWindow, Secondary Actions: Raise\n  3 文本栏 (settable) Value: ";
const url = "file:///tmp/test%20installation/extension/";
const folder = "  9 文本栏 (settable) URL: "+url+", Value: extension, Secondary Actions: 打开“访达”项目";
const selected = folder.replace("(settable)", "(selected, settable)");
const ok = "\n  10 按钮 选择, ID: OKButton";
function fixture(initial=panel, lost=false) {
  const writes = [];
  let state = initial;
  const app = {
    getAXState:async()=>state,
    click:async i=>{writes.push(i);if (lost && i===10) throw Error("acknowledgement lost")},
    pressKey:async k=>{writes.push(k)},
    setValue:async (i,v)=>{writes.push([i,v])},
  };
  const run = agentBrowserInstaller(app, plan);
  return {writes, run, step:async (s,expected,action)=>{
    if (s) state=s;
    assert.equal((await run(action)).stage,expected);
  }};
}
(async()=>{
  for (const bad of [{app:'other'},{extensionId:'x'},{windowId:0},{extension:'/tmp/../extension'}])
    assert.throws(()=>agentBrowserInstaller({}, {...plan,...bad}), /unverified_desktop_plan/);
  const slow=fixture(panel.replace('Value: on','Value: off'));
  await slow.step(null,'developer_mode');
  await slow.step(panel.replace('Fixture','Other'),'chrome_window_changed');
  assert.deepEqual(slow.writes,[4]);
  for (const [text,error] of [
    [panel.replace('chrome://extensions/', 'https://example.test/'),'chrome_window_changed'],
    [panel.replace('  6 标签','    7 标题 Agent Browser, Value: 3\n  6 标签'),'already_present'],
    [panel.replace('  6 标签','    9 搜索扩展程序, Value: filter\n  6 标签'),'extension_filter_active'],
    [panel.replace('  6 标签','    7 标题 ID：'+plan.extensionId+'\n  6 标签'),'already_present'],
  ]) {
    const test=fixture(text);
    await test.step(null,error);
    assert.deepEqual(test.writes,[]);
  }
  for (const lost of [false,true]) {
    const flow=fixture(panel.replace('Value: on','Value: off'),lost);
    await flow.step(null,'developer_mode');
    await flow.step(panel,'open_picker');
    await flow.step(dialog,'go_to_folder');
    await flow.step(go+'/tmp/elsewhere, ID: PathTextField','enter_path');
    await flow.step(go+dir+', ID: PathTextField','resolve_path');
    await flow.step(dialog+'  7 文本栏 (settable) URL: '+url+'manifest.json, Value: manifest.json','parent_folder');
    await flow.step(dialog+folder+ok,'select_folder');
    await flow.step(dialog+selected+ok.replace('按钮','按钮 (disabled)'),'focus_chrome');
    await flow.step(dialog+selected+ok,'ready');
    await flow.step(null,'verify_connection','submit');
    await flow.step(null,'verify_connection','submit');
    assert.deepEqual(flow.writes,[4,5,'super+shift+g',[3,dir],'Return','super+Up',9,10]);
  }
  const mismatch=fixture();
  await mismatch.step(null,'open_picker');
  await mismatch.step(dialog+selected+ok,'ready');
  await mismatch.step(dialog+selected.replace('test%20installation','other')+ok,'selection_changed','submit');
  assert.deepEqual(mismatch.writes,[5]);
  const multi=fixture();
  await multi.step(null,'open_picker');
  await multi.step(dialog+selected+'\n'+selected.replace('/extension/', '/another/')+ok,'ambiguous_selection');
  assert.deepEqual(multi.writes,[5]);
  const wrong=fixture();
  await wrong.step(null,'open_picker');
  await wrong.step(dialog.replace('选择扩展程序目录。','普通打开面板')+selected+ok,'extension_picker_unconfirmed');
  assert.deepEqual(wrong.writes,[5]);
  const repeat=fixture();
  await repeat.step(null,'open_picker');
  await repeat.step(dialog+folder+ok,'select_folder');
  await repeat.step(null,'inspect_before_retry');
  assert.deepEqual(repeat.writes,[5,9]);
  const early=fixture();
  await early.step(null,'unexpected_step','submit');
  assert.deepEqual(early.writes,[]);
  const parallel=fixture();
  const results=await Promise.all([parallel.run(),parallel.run()]);
  assert.deepEqual(results.map(v=>v.stage),['open_picker','in_progress']);
  assert.deepEqual(parallel.writes,[5]);
  // The first two AX reads after a click can still show the old window.
  // Reading the dialog must not require clicking the load button again.
  const clicks=[];
  let reads=0;
  const delayed=agentBrowserInstaller({
    getAXState:async()=>++reads<=3 ? panel : dialog+selected+ok,
    click:async i=>clicks.push(i),
  },plan);
  assert.equal((await delayed()).stage,'open_picker');
  assert.equal((await delayed()).stage,'ready');
  assert.deepEqual(clicks,[5]);
  // A frozen panel must have a finite read budget, even if its caller tries again.
  reads=0;
  const frozen=agentBrowserInstaller({
    getAXState:async()=>{reads++;return panel;},click:async i=>clicks.push(i),
  },plan);
  assert.equal((await frozen()).stage,'open_picker');
  assert.equal((await frozen()).stage,'extension_picker_unconfirmed');
  assert(reads<=5);
  assert.deepEqual(clicks,[5,5]);
})().catch(e=>{console.error(e);process.exitCode=1});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="native desktop driver uses JavaScript")
def test_native_desktop_adapter_loads_only_the_verified_directory_and_never_replays():
    script = DESKTOP_DRIVER.read_text() + "\n" + _NATIVE.replace("EXTENSION_ID", json.dumps(DEFAULT_EXTENSION_ID))
    reply = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=8)
    assert reply.returncode == 0, reply.stderr
