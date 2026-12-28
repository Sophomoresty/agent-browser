import {BridgeError, webURL, sameURL, selectTab, mergeCookies, SerialQueue, tabInfo, canCloseCreated} from './core.mjs';
import {pageAction} from './page.js';
const HOST='com.agentbrowser.user_chrome', TTL=10*60*1000;
const queue=new SerialQueue();
let port=null, profile={}, leases={}, paused=false, history=[], connection='disconnected', lastError='', groupIds={};
const inFlight=new Map(), ownDebuggers=new Set(), opening=new Set();
const ready=(async()=>{
  const local=await chrome.storage.local.get(['profile','paused']);
  profile=local.profile || {id:crypto.randomUUID(),name:'Chrome '+crypto.randomUUID().slice(0,4)};
  paused=!!local.paused;
  const state=await chrome.storage.session.get(['leases','history','groupIds']);
  leases=state.leases || {}; history=state.history || []; groupIds=state.groupIds || {};
  await chrome.storage.local.set({profile});
})();
const save=()=>chrome.storage.session.set({leases,history,groupIds});
const send=msg=>{try {port?.postMessage(msg);} catch {}};
const fail=(code,message)=>{throw new BridgeError(code,message);};
function record(method,tabId,ok,code) {
  history.unshift({at:Date.now(),method,tabId,ok,code}); history=history.slice(0,40); save();
}
async function listTabs() {
  const tabs=await chrome.tabs.query({});
  return tabs.filter(t=>!t.incognito && /^https?:/.test(t.pendingUrl || t.url || '')).map(t=>{
    const lease=leases[t.id];
    return {...tabInfo(t),owned:!!lease,sessionId:lease?.sessionId,
      ...(lease?{created:lease.created,closeEligible:!paused && canCloseCreated(lease,t)}:{})};
  });
}
async function publish() {
  await ready;
  send({type:'state',profile,tabs:await listTabs(),paused,version:chrome.runtime.getManifest().version});
}
async function connect() {
  await ready; if(port) return;
  connection='connecting';
  try {
    const p=chrome.runtime.connectNative(HOST); port=p;
    p.onMessage.addListener(async msg=>{
      if(msg.type==='welcome'){connection='connected';lastError='';return;}
      if(msg.type!=='request')return;
      if(msg.deadline && Date.now()>msg.deadline) {send({type:'response',id:msg.id,error:{code:'EXPIRED',message:'Request expired before delivery.'}});return;}
      try { const result=await route({...msg.args,method:msg.method,_deadline:msg.deadline}); p.postMessage({type:'response',id:msg.id,result}); }
      catch(e){ try{p.postMessage({type:'response',id:msg.id,error:{code:e.code||'CHROME_ERROR',message:e.message}});}catch{} }
    });
    p.onDisconnect.addListener(()=>{
      lastError=chrome.runtime.lastError?.message || 'Native host disconnected';
      if(port===p)port=null;connection='disconnected';
      chrome.alarms.create('br-reconnect',{delayInMinutes:0.5});
    });
    await publish();
  }catch(e){lastError=e.message;connection='disconnected';port=null;}
}
async function mark(tabId,busy) {
  await chrome.action.setBadgeText({tabId,text:busy?'RUN':leases[tabId]?'AG':''}).catch(()=>{});
  await chrome.action.setBadgeBackgroundColor({tabId,color:busy?'#8b5cf6':'#475569'}).catch(()=>{});
  const lease=leases[tabId];if(!lease)return;
  try {
    const tab=await chrome.tabs.get(tabId);
    // Preserve existing user groups and pinned tabs. Badge still identifies the operation.
    if(tab.pinned || (tab.groupId!==-1 && !Object.values(groupIds).includes(tab.groupId)))return;
    const key=`${tab.windowId}:${lease.sessionId}`;
    let id=groupIds[key];
    if(id!==undefined)try{await chrome.tabGroups.get(id);}catch{id=undefined;}
    if(id===undefined) {id=await chrome.tabs.group({tabIds:[tabId]});groupIds[key]=id;}
    else if(tab.groupId!==id)await chrome.tabs.group({tabIds:[tabId],groupId:id});
    lease.agentGroup=id;
    const groupBusy=[...inFlight.keys()].some(t=>leases[t]?.sessionId===lease.sessionId);
    await chrome.tabGroups.update(id,{title:groupBusy?'● Agent Browser · 运行中':'Agent Browser · 就绪',color:groupBusy?'purple':'grey'});
    await save();
  }catch{}
}
async function handoff(tabId) {
  await ready;
  const lease=leases[tabId];
  if(lease?.created && !lease.keep){lease.keep=true;await save();}
}
async function releaseTab(tabId, closeCreated=false, strict=false) {
  const lease=leases[tabId];
  if(!lease)return false;
  let closed=false;
  if(closeCreated){
    const tab=await chrome.tabs.get(tabId).catch(()=>null);
    // Check again inside the tab queue, immediately before removal. User takeover
    // is sticky for the entire lease, even after switching to another tab.
    if(leases[tabId]===lease && !paused && !inFlight.has(tabId) && canCloseCreated(lease,tab)){
      try {
        await chrome.tabs.remove(tabId);
        if((await chrome.tabs.query({})).some(t=>t.id===tabId))
          fail('RELEASE_UNCONFIRMED','Tab is still present. Inspect it before retrying.');
        closed=true;
      }catch(error){
        // Do not issue a second close on the next alarm after an uncertain reply.
        await handoff(tabId);
        throw error;
      }
    }else if(strict)fail('CLOSE_PROTECTED','Only untouched background tabs created by this session can close.');
  }
  // onRemoved may already have deleted the lease. The caller still released it.
  if(leases[tabId]===lease)delete leases[tabId];
  if(!closed){
    await chrome.action.setBadgeText({tabId,text:''}).catch(()=>{});
    try {const t=await chrome.tabs.get(tabId);if(Object.values(groupIds).includes(t.groupId))await chrome.tabs.ungroup([tabId]);}catch{}
  }
  await save();return closed;
}
async function expireLeases() {
  await ready;
  for(const [key,value] of Object.entries(leases)) {
    const id=Number(key);
    if(inFlight.has(id) || Date.now()-value.touched<=TTL)continue;
    await queue.run(id,async()=>{
      const lease=leases[id];
      if(lease===value && !inFlight.has(id) && Date.now()-lease.touched>TTL)await releaseTab(id,true);
    }).catch(e=>record('expire',id,false,e.code||'CHROME_ERROR'));
  }
}
function checkDeadline(args) { if(args._deadline && Date.now()>args._deadline)fail('EXPIRED','Request expired in the queue; no action executed.'); }
async function acquire(args) {
  return queue.run('acquire',async()=>{
    checkDeadline(args);
    if(paused)fail('PAUSED','Browser bridge is paused in the extension.');
    await expireLeases();
    const url=webURL(args.url).href;
    let tab;
    if(args.tabId!==undefined) {
      tab=await chrome.tabs.get(args.tabId);
      if(tab.incognito)fail('INCOGNITO_UNSUPPORTED','Use a regular Chrome profile.');
      const l=leases[tab.id];if(l && l.sessionId!==args.sessionId)fail('TAB_BUSY','Tab belongs to another agent session.');
      if(tab.active && !args.allowActive)fail('USER_ACTIVE_TAB','User is viewing this tab; use automatic background selection or explicitly allowActive.');
      webURL(tab.pendingUrl || tab.url);
      if(!sameURL(tab.pendingUrl || tab.url,url) && !args.allowUserNavigation && !l)
        fail('USER_TAB_PROTECTED','Navigating an existing user tab requires allowUserNavigation.');
    }else tab=selectTab(await chrome.tabs.query({}),{...args,url},leases);
    const created=!tab;
    if(!tab){
      tab=await chrome.tabs.create({url,active:false});
      leases[tab.id]={sessionId:args.sessionId,created:true,createdWindow:tab.windowId,touched:Date.now(),
        keep:!!(tab.active||tab.pinned||tab.audible)};
      await save();
    }
    return queue.run(tab.id,async()=>{
    checkDeadline(args);
    if(paused)fail('PAUSED','Browser bridge is paused.');
    const current=await chrome.tabs.get(tab.id);
    if(!created && !sameURL(current.pendingUrl || current.url,tab.pendingUrl || tab.url))
      fail('TAB_CHANGED','Tab changed while waiting; inspect it before acquiring again.');
    if(current.active || current.pinned || current.audible)await handoff(current.id);
    if(current.active && !args.allowActive)fail('USER_ACTIVE_TAB','The user selected this tab while waiting.');
    if(args.tabId===undefined && (current.pinned || current.audible))
      fail('USER_TAB_PROTECTED','The user pinned or started using this tab while waiting.');
    const original=leases[tab.id];
    if(original && original.sessionId!==args.sessionId)fail('TAB_BUSY','Tab ownership changed while waiting.');
    tab=current;
    const lease=leases[tab.id]=original || {sessionId:args.sessionId,created:false};
    lease.touched=Date.now();
    await save();await mark(tab.id,false);
    opening.add(tab.id);
    try{
      if(!created && !sameURL(tab.pendingUrl || tab.url,url))await chrome.tabs.update(tab.id,{url});
      await waitLoaded(tab.id,args.timeoutMs);
    }finally{
      opening.delete(tab.id);
      lease.touched=Date.now();lease.loaded=true;await save();
    }
    tab=await chrome.tabs.get(tab.id);await publish();
    return {...tabInfo(tab),created,reused:!created,expectedUrl:tab.url,sessionId:args.sessionId};
    });
  });
}
async function waitLoaded(tabId,timeout=15000) {
  const end=Date.now()+Math.min(timeout||15000,30000);
  while(Date.now()<end){const t=await chrome.tabs.get(tabId);if(t.status==='complete')return;await new Promise(r=>setTimeout(r,100));}
  fail('NAVIGATION_TIMEOUT','Page is still loading. Inspect the same tab before retrying.');
}
async function page(tabId,action,args){
  const r=await chrome.scripting.executeScript({target:{tabId},func:pageAction,args:[action,args]});
  const result=r[0]?.result;if(!result)fail('PAGE_UNAVAILABLE','No page result. Refresh the snapshot.');
  if(result.error)fail(result.error.code,result.error.message);return result;
}
async function cdp(tabId,fn) {
  let attached=false;
  try{await chrome.debugger.attach({tabId},'1.3');attached=true;ownDebuggers.add(tabId);
    await chrome.debugger.sendCommand({tabId},'Page.enable');
    return await fn((method,params={})=>chrome.debugger.sendCommand({tabId},method,params));
  }finally{if(attached){ownDebuggers.delete(tabId);await chrome.debugger.detach({tabId}).catch(()=>{});}}
}
async function cookies(args) {
  const tab=args.tabId!==undefined?await chrome.tabs.get(args.tabId):null;
  const url=webURL(args.url || tab?.url).href;
  let storeId=args.storeId;
  if(tab){const stores=await chrome.cookies.getAllCookieStores();storeId=stores.find(s=>s.tabIds.includes(tab.id))?.id;}
  const filter={url,...(storeId?{storeId}:{})};
  const base=await chrome.cookies.getAll(filter);
  let partition=[],warnings=[];
  if(tab){
    try{const key=await chrome.cookies.getPartitionKey({tabId:tab.id,frameId:0});
      partition=await chrome.cookies.getAll({...filter,partitionKey:key.partitionKey});
    }catch(e){warnings.push('Partitioned cookies unavailable: '+e.message);}
  }
  const items=mergeCookies(base,partition).map(c=>args.includeValues?c:{...c,value:'••••••',valueRedacted:true});
  return {url,items,warnings,storeId,valuesIncluded:!!args.includeValues};
}
async function operate(args) {
  if(!Number.isInteger(args.tabId))fail('TAB_REQUIRED','An explicit tabId is required.');
  return queue.run(args.tabId,async()=>{
    checkDeadline(args);
    if(paused)fail('PAUSED','Browser bridge is paused.');
    const l=leases[args.tabId];
    if(!l || l.sessionId!==args.sessionId)fail('LEASE_REQUIRED','Acquire this tab with browser_open first.');
    if(Date.now()-l.touched>TTL) {await releaseTab(args.tabId,true);fail('LEASE_EXPIRED','Inspect tabs before acquiring again.');}
    const t=await chrome.tabs.get(args.tabId);webURL(t.url);
    if(!args.expectedUrl)fail('EXPECTED_URL_REQUIRED','Use the URL returned by open/snapshot.');
    if(!sameURL(t.url,args.expectedUrl))fail('URL_CHANGED','The tab navigated. Read browser_tabs and acquire/inspect the same tab before acting.');
    l.touched=Date.now();inFlight.set(t.id,{sessionId:l.sessionId});await mark(t.id,true);
    try {
      let result;
      switch(args.method) {
        case 'snapshot': result=await page(t.id,'snapshot',args);break;
        case 'fill': result=await page(t.id,'fill',args);break;
        case 'click': {
          const hit=await page(t.id,'click',args);
          if(hit.href && hit.target==='_blank' && /^https?:/.test(hit.href)) result={linkToOpen:hit.href};
          else result=await cdp(t.id,async send=>{
            // A never-visible tab may have no compositor surface: its first input can be dropped.
            // Paint one pixel without activating the tab, then revalidate geometry before one click.
            await send('Page.captureScreenshot',{format:'png',clip:{x:0,y:0,width:1,height:1,scale:1},captureBeyondViewport:false});
            const position=await page(t.id,'click',args);
            await send('Input.dispatchMouseEvent',{type:'mouseMoved',x:position.x,y:position.y});
            await send('Input.dispatchMouseEvent',{type:'mousePressed',x:position.x,y:position.y,button:'left',buttons:1,clickCount:1});
            await send('Input.dispatchMouseEvent',{type:'mouseReleased',x:position.x,y:position.y,button:'left',buttons:0,clickCount:1});
            return {clicked:true};
          });
          break;
        }
        case 'navigate': await chrome.tabs.update(t.id,{url:webURL(args.url).href});await waitLoaded(t.id,args.timeoutMs);result=tabInfo(await chrome.tabs.get(t.id));break;
        case 'evaluate': result=await cdp(t.id,async send=>{
          const r=await send('Runtime.evaluate',{expression:`(() => {if(location.href !== ${JSON.stringify(args.expectedUrl)}) throw new Error('BR_URL_CHANGED'); return (0,eval)(${JSON.stringify(args.expression)});})()`,awaitPromise:true,returnByValue:true,allowUnsafeEvalBlockedByCSP:true,timeout:Math.min(args.timeoutMs||10000,30000)});
          if(r.exceptionDetails)fail('JAVASCRIPT_ERROR',r.exceptionDetails.exception?.description||r.exceptionDetails.text);
          return {value:r.result.value,description:r.result.description};
        });break;
        case 'screenshot': result=await cdp(t.id,send=>send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false}));break;
        case 'cdp':
          if(!/^(DOM\.|CSS\.|Accessibility\.|Network\.get|Page\.(captureScreenshot|get|printToPDF)|Runtime\.(evaluate|getProperties)|Input\.)/.test(args.cdpMethod))
            fail('CDP_RESTRICTED','Use explicit browser tools for navigation, tabs and focus.');
          result=await cdp(t.id,send=>send(args.cdpMethod,args.params||{}));break;
        default:fail('UNKNOWN_METHOD',args.method);
      }
      record(args.method,t.id,true);return {...result,tab:tabInfo(await chrome.tabs.get(t.id)),expectedUrl:(await chrome.tabs.get(t.id)).url};
    }catch(e){record(args.method,t.id,false,e.code||'CHROME_ERROR');throw e;}
    finally {l.touched=Date.now();inFlight.delete(t.id);await mark(t.id,false);await save();await publish();}
  });
}
async function route(args) {
  await ready;
  checkDeadline(args);
  if(args.method==='status')return {connection,lastError,profile,paused,version:chrome.runtime.getManifest().version,tabs:await listTabs(),history};
  if(args.method==='tabs')return {tabs:await listTabs(),leasedTabIds:Object.keys(leases).map(Number).filter(id=>leases[id].sessionId===args.sessionId)};
  if(typeof args.sessionId!=='string' || !args.sessionId)fail('SESSION_REQUIRED','Missing agent session ID.');
  if(args.method==='release') {
    const ids=args.tabId!==undefined?[args.tabId]:Object.keys(leases).map(Number);
    const selected=ids.map(id=>[id,leases[id]]).filter(([,lease])=>lease?.sessionId===args.sessionId);
    const releasedIds=[],closedIds=[];
    for(const [id,lease] of selected)await queue.run(id,async()=>{
      checkDeadline(args);
      if(leases[id]!==lease)return;
      if(await releaseTab(id,args.closeCreated!==false,args.tabId!==undefined && args.closeCreated===true))closedIds.push(id);
      releasedIds.push(id);
    });
    await publish();return {released:releasedIds.length,closed:closedIds.length,releasedIds,closedIds};
  }
  if(paused)fail('PAUSED','Browser bridge is paused.');
  if(args.method==='open')return acquire(args);
  if(args.method==='cookies')return cookies(args);
  const result=await operate(args);
  if(result.linkToOpen){
    const url=result.linkToOpen;delete result.linkToOpen;
    result.openedTab=await acquire({...args,tabId:undefined,url,excludeTabId:args.tabId});
  }
  return result;
}
chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
  // Only trusted extension UI. No page content scripts and no externally_connectable.
  if(sender.id!==chrome.runtime.id || !sender.url?.startsWith(chrome.runtime.getURL('')))return;
  (async()=>{
    await ready;
    if(msg.cmd==='status')return route({method:'status'});
    if(msg.cmd==='cookies')return cookies(msg);
    if(msg.cmd==='settings'){
      if(typeof msg.paused==='boolean')paused=msg.paused;
      if(typeof msg.name==='string')profile.name=msg.name.trim().slice(0,48)||profile.name;
      await chrome.storage.local.set({profile,paused});await publish();return {profile,paused};
    }
    if(msg.cmd==='releaseAll'){for(const id of Object.keys(leases).map(Number))await queue.run(id,()=>releaseTab(id));await publish();return {};}
    if(msg.cmd==='reconnect'){port?.disconnect();port=null;await connect();return {};}
    fail('UNKNOWN_COMMAND',msg.cmd);
  })().then(data=>reply({ok:true,data}),e=>reply({ok:false,error:e.message,code:e.code}));return true;
});
chrome.debugger.onEvent.addListener((source,method)=>{
  if(method==='Page.javascriptDialogOpening' && ownDebuggers.has(source.tabId))
    chrome.debugger.sendCommand(source,'Page.handleJavaScriptDialog',{accept:false}).catch(()=>{});
});
chrome.debugger.onDetach.addListener(source=>ownDebuggers.delete(source.tabId));
chrome.tabs.onRemoved.addListener(async id=>{await ready;delete leases[id];await save();await publish();});
let updateTimer;
const schedulePublish=()=>{clearTimeout(updateTimer);updateTimer=setTimeout(()=>publish().catch(()=>{}),150);};
chrome.tabs.onCreated.addListener(schedulePublish);
chrome.tabs.onUpdated.addListener(async (id,change,tab)=>{
  await ready;
  const lease=leases[id];
  if(lease?.created && (tab.active || tab.pinned || tab.audible ||
    (change.groupId!==undefined && lease.agentGroup!==undefined && change.groupId!==lease.agentGroup) ||
    (change.url && lease.loaded && !opening.has(id) && !inFlight.has(id))))await handoff(id);
  schedulePublish();
});
chrome.tabs.onActivated.addListener(({tabId})=>{handoff(tabId);schedulePublish();});
chrome.tabs.onAttached.addListener(id=>{handoff(id);schedulePublish();});
chrome.tabs.onMoved.addListener(schedulePublish);
chrome.alarms.onAlarm.addListener(a=>{
  if(a.name==='br-reconnect')return connect();
  if(a.name==='br-expire')return expireLeases().then(publish);
});
async function ensureExpiry(){
  if(!await chrome.alarms.get('br-expire'))await chrome.alarms.create('br-expire',{periodInMinutes:1});
}
chrome.runtime.onStartup.addListener(()=>{ensureExpiry();connect();});
chrome.runtime.onInstalled.addListener(async()=>{
  // Remove v2's global CSP-stripping rule. DNR permission is retained for this migration only.
  await chrome.declarativeNetRequest.updateDynamicRules({removeRuleIds:[9999],addRules:[]});
  await ensureExpiry();connect();
});
ensureExpiry();
connect();

// Named exports enable tests with a Chrome API fixture; no external extension messaging is exposed.
export {route, ready};
