// Exercise the installed worker with a deterministic clock and no browser or user data.
import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
import {webcrypto} from "node:crypto";

if (!globalThis.crypto) globalThis.crypto=webcrypto;
let clock=1000000000, nextId=10, nextGroup=4, gate, removeError=false;
Date.now=()=>clock;
const event=()=>({
  listeners:[],
  addListener(fn){this.listeners.push(fn);},
  async emit(...args){await Promise.all(this.listeners.map(fn=>fn(...args)));}
});
const alarms=new Map(), rows=new Map(), removals=[], groups=new Map(), visits=[];
let groupFailure,readFailure;
const blank=id=>({id,windowId:1,groupId:-1,url:"https://example.test/"+id,status:"complete",
  active:false,pinned:false,audible:false,incognito:false});
// This record predates the new creation proof. It must not be grandfathered into deletion.
rows.set(1,blank(1));
rows.set(2,blank(2));
let session={leases:{1:{sessionId:"old",created:true,touched:clock}}};
const noop=async()=>{};
const tabs={
  onCreated:event(),onRemoved:event(),onUpdated:event(),onActivated:event(),onMoved:event(),onAttached:event(),
  query:async()=>[...rows.values()].map(t=>({...t})),
  async get(id){
    if(readFailure===id)throw Error("tab read failed");
    if(!rows.has(id))throw Error("tab gone");
    return {...rows.get(id)};
  },
  async create({url,active}){
    const id=nextId++;
    rows.set(id,{...blank(id),url,active});
    return tabs.get(id);
  },
  async update(id,{url}){
    if(groupFailure==="navigate")throw Error("navigation rejected");
    const tab=rows.get(id);
    visits.push({id,url,groupId:tab.groupId,title:groups.get(tab.groupId)?.title});
    tab.url=url;
    await tabs.onUpdated.emit(id,{url},{...tab});
    return {...tab};
  },
  async group({tabIds,groupId=nextGroup++,createProperties}){
    if(groupFailure==="create")throw Error("tab strip busy");
    if(createProperties)groups.set(groupId,{id:groupId,windowId:createProperties.windowId,title:""});
    assert(groups.has(groupId));
    for(const id of tabIds)rows.get(id).groupId=groupId;
    return groupId;
  },
  async ungroup(ids){for(const id of ids)rows.get(id).groupId=-1;},
  async remove(id){
    removals.push(id);
    if(removeError===true || removeError===id)throw Error("missing acknowledgement");
    rows.delete(id);
    await tabs.onRemoved.emit(id);
  },
};
globalThis.chrome={
  tabs, alarms:{onAlarm:event(),get:async name=>alarms.get(name),create:async (name,opts)=>alarms.set(name,opts)},
  runtime:{onStartup:event(),onInstalled:event(),onMessage:event(),getManifest:()=>({version:"3.2.1"}),
    connectNative:()=>({onMessage:event(),onDisconnect:event(),postMessage(){}})},
  action:{setBadgeText:noop,setBadgeBackgroundColor:noop},tabGroups:{
    async get(id){if(!groups.has(id))throw Error("group gone");return {...groups.get(id)};},
    async update(id,fields){if(groupFailure!=="title")Object.assign(groups.get(id),fields);return {...groups.get(id)};},
  },
  storage:{local:{get:async()=>({}),set:noop},session:{get:async()=>structuredClone(session),
    set:async value=>{session=structuredClone(value);}}},
  scripting:{executeScript:async()=>{await gate;return [{result:{text:"ok",x:2,y:3}}];}},
  debugger:{onEvent:event(),onDetach:event(),attach:noop,detach:noop,
    async sendCommand({tabId},method,params){
      if(method==="Page.getFrameTree"){
        if(redirectCheckFails)throw Error("detached");
        return {frameTree:{frame:{loaderId:currentLoader}}};
      }
      if(method==="Runtime.evaluate" || (method==="Input.dispatchMouseEvent" && params.type==="mouseReleased")){
        if(nextDestination){
          rows.get(tabId).pendingUrl=nextDestination;
          await chrome.debugger.onEvent.emit({tabId},"Page.frameStartedNavigating",{url:nextDestination,loaderId:"agent"});
        }
        return {result:{value:true}};
      }
      return {};
    }},
};
let nextDestination, currentLoader="agent", redirectCheckFails=false;
const {ready,route}=await import(pathToFileURL(process.argv[2]));
await ready;
const call=(method,opts={})=>route({sessionId:"one",method,...opts});
const open=async(opts={})=>(await call("open",{url:"https://example.test/page",reuse:"never",...opts})).id;
const expire=()=>chrome.alarms.onAlarm.emit({name:"br-expire"});
const release=async (id,opts={})=>call("release",{tabId:id,...opts});
assert.equal(alarms.get("br-expire").periodInMinutes,1);
alarms.clear();
await chrome.runtime.onStartup.emit();
assert(alarms.has("br-expire"));
const borrowed=await open({tabId:2,url:rows.get(2).url});
const created=await open();
const other=await open({sessionId:"two"});
const kept=await open();
assert.equal((await release(kept,{closeCreated:false})).closed,0);
assert.deepEqual((await call("release")).closedIds,[created]);
assert(rows.has(borrowed) && rows.has(kept) && rows.has(other));
assert.deepEqual((await call("tabs")).leasedTabIds,[]);
assert.deepEqual((await call("tabs",{sessionId:"two"})).leasedTabIds,[other]);
assert.equal((await release(other)).released,0);

const protectedIds=[];
for(const reason of ["active","pinned","audible","groupId","windowId","url"]){
  const id=await open(), tab=rows.get(id), original=tab[reason];
  protectedIds.push(id);
  if(reason==="active"){
    await tabs.onActivated.emit({tabId:id});
  }else if(reason==="windowId"){
    await tabs.onAttached.emit(id);
  }else{
    const value=reason==="url"?"https://example.test/manual":reason==="groupId"?999:true;
    tab[reason]=value;
    await tabs.onUpdated.emit(id,{[reason]:value},{...tab});
    tab[reason]=original;
  }
  assert.equal((await call("tabs")).tabs.find(t=>t.id===id).closeEligible,false);
}
await assert.rejects(release(protectedIds[0],{closeCreated:true}),{code:"CLOSE_PROTECTED"});
const pending=await open();
rows.get(pending).pendingUrl="https://example.test/in-progress";
const idle=await open();
clock+=600000;
await expire();
assert(rows.has(idle));
clock++;
await expire();
assert(!rows.has(idle) && !rows.has(other) && rows.has(pending) && rows.has(1));
assert(protectedIds.every(id=>rows.has(id)));
assert.equal(Object.keys(session.leases).length,0);

// A slow command cannot expire under the worker. Idle time starts on completion.
const slow=await open();
let complete;
gate=new Promise(resolve=>{complete=resolve;});
const operation=call("snapshot",{tabId:slow,expectedUrl:rows.get(slow).url});
await new Promise(resolve=>setImmediate(resolve));
clock+=700000;
await expire();
complete();
await operation;
await expire();
assert(rows.has(slow) && session.leases[slow]);
assert.equal((await release(slow)).closed,1);

// A lost close response never causes another removal on a later alarm.
const uncertain=await open();
removeError=true;
await assert.rejects(release(uncertain),/missing acknowledgement/);
removeError=false;
clock+=700000;
await expire();
assert.equal(removals.filter(id=>id===uncertain).length,1);
assert(rows.has(uncertain) && !session.leases[uncertain]);
assert.equal((await call("tabs")).leasedTabIds.length,0);

// The first navigation is issued by the agent but committed after CDP returns.
const changeUrl=async(id,url)=>{
  const t=rows.get(id);
  delete t.pendingUrl;
  t.url=url;
  await tabs.onUpdated.emit(id,{url},{...t});
};
const act=async(id,method)=>call(method,{tabId:id,expectedUrl:rows.get(id).url,ref:"link",expression:"location.href='/go'"});
const info=async(id)=>(await call("tabs")).tabs.find(t=>t.id===id);
// Grouping must be observable before the first navigation and must be scoped
// to this window, session and task, even for two copies of the same URL.
const logistics=await open({taskName:" 查物流 "});
const partition=await info(logistics);
assert.equal(partition.groupStatus,"grouped");
assert.equal(partition.groupTitle,"查物流 · AB");
assert.equal(visits.at(-1).title,partition.groupTitle);
assert.equal((await info(await open())).groupId,partition.groupId);
const billing=await open({taskName:"核对账单"});
assert.notEqual((await info(billing)).groupId,partition.groupId);
assert.equal((await info(billing)).groupTitle,"核对账单 · AB");
assert.equal(await open({reuse:"exact",taskName:"核对账单"}),billing);
await assert.rejects(open({tabId:billing,taskName:"查物流"}),{code:"TASK_MISMATCH"});
const concurrent=await open({sessionId:"two",taskName:"查物流"});
const otherInfo=(await call("tabs",{sessionId:"two"})).tabs.find(t=>t.id===concurrent);
assert.notEqual(otherInfo.groupId,partition.groupId);
assert.equal(otherInfo.groupTitle,"查物流 2 · AB");
assert.equal((await info(concurrent)).taskName,undefined);
let finishRead;
gate=new Promise(resolve=>{finishRead=resolve;});
const reading=act(logistics,"snapshot");
await new Promise(resolve=>setImmediate(resolve));
assert.equal((await info(logistics)).groupTitle,"● 查物流 · AB");
assert.equal((await info(billing)).groupTitle,"核对账单 · AB");
finishRead();
await reading;
assert.equal((await info(logistics)).groupTitle,"查物流 · AB");
await call("release");
await call("release",{sessionId:"two"});

const fallback=await open({url:"https://www.example.test/private?code=nav-sentinel"});
assert.equal((await info(fallback)).groupTitle,"example.test · AB");
await release(fallback);
for(const taskName of [" ","x".repeat(33),"https://x.example/?secret","user@example.test","a\nb"]){
  await assert.rejects(open({taskName}),{code:"INVALID_ARGUMENT"});
}
const firstForeign=3;
rows.set(firstForeign,{...blank(firstForeign),groupId:999});
groups.set(999,{title:"个人分组",windowId:1});
rows.set(4,{...blank(4),pinned:true});
for(const [id,expected] of [[firstForeign,"user_group"],[4,"pinned"]]){
  const before={...rows.get(id)};
  await open({tabId:id,url:before.url,taskName:"核对资料"});
  assert.equal((await info(id)).groupStatus,expected);
  await release(id);
  assert.deepEqual(rows.get(id),before);
}
assert.equal(groups.get(999).title,"个人分组");
const loan=await open({tabId:2,url:rows.get(2).url,taskName:"检查状态"});
const loanInfo=await info(loan);
assert.equal(loanInfo.groupTitle,"检查状态 · AB");
await release(loan);
assert.equal(rows.get(2).groupId,-1);
assert.deepEqual(session.orders,{});
// A user can take over the whole group by renaming it without changing any tab IDs.
const renamed=await open({taskName:"临时任务"});
const renamedGroup=groups.get(rows.get(renamed).groupId);
renamedGroup.title="用户保留";
assert.equal((await info(renamed)).groupStatus,"user_group");
assert.equal((await info(renamed)).closeEligible,false);
const nextPage=await open({taskName:"临时任务"});
const nextChild=await open({taskName:"临时任务"});
assert.notEqual(rows.get(nextPage).groupId,renamedGroup.id);
assert.equal(rows.get(nextPage).groupId,rows.get(nextChild).groupId);
assert.equal((await release(nextPage)).closed,1);
assert.equal((await release(nextChild)).closed,1);
assert.equal((await release(renamed)).closed,0);
assert.equal(rows.get(renamed).groupId,renamedGroup.id);
assert.equal(renamedGroup.title,"用户保留");
const expiringLoan=await open({tabId:2,url:rows.get(2).url,taskName:"到期归还"});
const expiringTemp=await open({taskName:"到期归还"});
assert.equal(rows.get(expiringLoan).groupId,rows.get(expiringTemp).groupId);
clock+=600001;
await expire();
assert(!rows.has(expiringTemp) && !session.leases[expiringLoan]);
assert.equal(rows.get(expiringLoan).groupId,-1);
assert.deepEqual(session.orders,{});
assert.equal(groups.get(999).title,"个人分组");
assert.equal(rows.get(firstForeign).groupId,999);
for(const fault of ["create","title"]){
  const count=rows.size, sent=visits.length;
  groupFailure=fault;
  await assert.rejects(open({taskName:"校验分组"}),{code:"GROUP_UNCONFIRMED"});
  groupFailure=undefined;
  assert.equal(visits.length,sent);
  assert.equal(rows.size,count);
  assert.deepEqual((await call("tabs")).leasedTabIds,[]);
}
groupFailure="navigate";
const beforeNavigate=rows.size;
await assert.rejects(open({taskName:"校验导航"}),/navigation rejected/);
assert.equal(rows.size,beforeNavigate);
assert.deepEqual((await call("tabs")).leasedTabIds,[]);
groupFailure=undefined;
for(const method of ["click","evaluate"]){
  const id=await open();
  await act(id,method);
  await changeUrl(id,"https://example.test/immediate");
  assert.equal((await info(id)).agentNavigation,"committed");
  assert.equal((await release(id)).closed,1);
}

const redirect="https://example.test/redirect?private=nav-sentinel";
const landed="https://example.test/final?private=nav-sentinel";
async function navigating(){
  const id=await open();
  nextDestination=redirect;
  await act(id,"click");
  nextDestination=undefined;
  const t=await info(id);
  assert(!t.closeEligible && t.agentNavigation==="pending");
  return id;
}
const late=await navigating();
clock+=2000;
await changeUrl(late,landed);
assert((await info(late)).closeEligible);
assert(!JSON.stringify(session).includes("nav-sentinel"));
const tookOver=await navigating();
await tabs.onActivated.emit({tabId:tookOver});
await changeUrl(tookOver,landed);
const redirectedAgain=await navigating();
await changeUrl(redirectedAgain,landed);
await changeUrl(redirectedAgain,"https://example.test/outside");
const stale=await navigating();
clock+=31000;
await changeUrl(stale,landed);
const cancelled=await navigating();
delete rows.get(cancelled).pendingUrl;
await tabs.onUpdated.emit(cancelled,{status:"complete"},{...rows.get(cancelled)});
await changeUrl(cancelled,landed);
const readOnly=await open();
await act(readOnly,"snapshot");
await changeUrl(readOnly,landed);
assert.deepEqual((await call("release")).closedIds,[late]);
for(const id of [tookOver,redirectedAgain,stale,cancelled,readOnly])assert(rows.has(id));

// A short MCP deadline must not cancel a submission or discard its lease.
const unresolved=await navigating();
await assert.rejects(release(unresolved,{_deadline:clock+20}),{code:"NAVIGATION_PENDING"});
assert(rows.has(unresolved) && session.leases[unresolved]);
await changeUrl(unresolved,landed);
clock+=600001;
await expire();
assert(!rows.has(unresolved) && !session.leases[unresolved]);

// A short MCP shutdown deadline must not strand the tabs after a pending submit.
const firstReady=await open();
const midSubmit=await navigating();
const lastReady=await open();
const another=await open({sessionId:"two"});
const partial=await call("release",{_deadline:clock+20});
assert.deepEqual(partial,{
  ok:false,code:"RELEASE_PARTIAL",released:2,closed:2,
  releasedIds:[firstReady,lastReady],closedIds:[firstReady,lastReady],
  failures:[{tabId:midSubmit,code:"NAVIGATION_PENDING"}],remainingIds:[midSubmit]
});
assert(!rows.has(firstReady) && !rows.has(lastReady));
assert(rows.has(midSubmit) && rows.has(another) && session.leases[another]);
assert.deepEqual((await call("tabs")).leasedTabIds,[midSubmit]);
await changeUrl(midSubmit,landed);
assert.deepEqual((await call("release")).closedIds,[midSubmit]);
assert.deepEqual((await call("release",{sessionId:"two"})).closedIds,[another]);

// Missing acknowledgements are also isolated. Do not retry a possibly applied close.
const noAck=await open(), nextReady=await open();
removeError=noAck;
const uncertainBatch=await call("release");
removeError=false;
assert.deepEqual(uncertainBatch.failures,[{tabId:noAck,code:"CHROME_ERROR"}]);
assert.deepEqual(uncertainBatch.closedIds,[nextReady]);
assert.deepEqual(uncertainBatch.remainingIds,[noAck]);
assert(!JSON.stringify(uncertainBatch).includes("missing acknowledgement"));
assert(rows.has(noAck) && !rows.has(nextReady));
assert.deepEqual((await call("release")).closedIds,[]);
assert.equal(removals.filter(id=>id===noAck).length,1);

// A transient tabs.get rejection is not proof of tab removal.
const unreadable=await open(), readable=await open();
readFailure=unreadable;
const readBatch=await call("release");
readFailure=undefined;
assert.deepEqual(readBatch.closedIds,[readable]);
assert.deepEqual(readBatch.failures,[{tabId:unreadable,code:"CHROME_ERROR"}]);
assert.deepEqual(readBatch.remainingIds,[unreadable]);
assert(rows.has(unreadable) && session.leases[unreadable]);
assert.equal((await release(unreadable)).closed,1);

const handedOff=await navigating();
assert.equal((await release(handedOff,{closeCreated:false})).closed,0);
await changeUrl(handedOff,landed);
assert(rows.has(handedOff) && !(await info(handedOff)).owned);

// An outside program can replace a pending page without activating the tab.
// Matching the document loader distinguishes this from a legitimate redirect.
for(const why of ["replaced","unverifiable"]){
  const id=await navigating();
  await changeUrl(id,"https://example.test/different");
  currentLoader=why==="replaced"?"another":"agent";
  redirectCheckFails=why==="unverifiable";
  assert.equal((await release(id)).closed,0);
  assert(rows.has(id) && !session.leases[id] && !removals.includes(id));
}
