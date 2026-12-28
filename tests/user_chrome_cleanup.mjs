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
const alarms=new Map(), rows=new Map(), removals=[];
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
  async get(id){if(!rows.has(id))throw Error("tab gone");return {...rows.get(id)};},
  async create({url,active}){
    const id=nextId++;
    rows.set(id,{...blank(id),url,active});
    return tabs.get(id);
  },
  async group({tabIds,groupId=nextGroup++}){for(const id of tabIds)rows.get(id).groupId=groupId;return groupId;},
  async ungroup(ids){for(const id of ids)rows.get(id).groupId=-1;},
  async remove(id){
    removals.push(id);
    if(removeError)throw Error("missing acknowledgement");
    rows.delete(id);
    await tabs.onRemoved.emit(id);
  },
};
globalThis.chrome={
  tabs, alarms:{onAlarm:event(),get:async name=>alarms.get(name),create:async (name,opts)=>alarms.set(name,opts)},
  runtime:{onStartup:event(),onInstalled:event(),onMessage:event(),getManifest:()=>({version:"3.1.0"}),
    connectNative:()=>({onMessage:event(),onDisconnect:event(),postMessage(){}})},
  action:{setBadgeText:noop,setBadgeBackgroundColor:noop},tabGroups:{get:noop,update:noop},
  storage:{local:{get:async()=>({}),set:noop},session:{get:async()=>structuredClone(session),
    set:async value=>{session=structuredClone(value);}}},
  scripting:{executeScript:async()=>{await gate;return [{result:{text:"ok"}}];}},
  debugger:{onEvent:event(),onDetach:event()},
};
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
