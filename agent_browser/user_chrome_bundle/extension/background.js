import {BridgeError, webURL, sameURL, selectTab, mergeCookies, SerialQueue, tabInfo, canCloseCreated, taskLabel} from './core.mjs';
import {pageAction} from './page.js';
const HOST='com.agentbrowser.user_chrome', TTL=10*60*1000;
const queue=new SerialQueue();
let port=null, profile={}, leases={}, orders={}, paused=false, history=[], connection='disconnected', lastError='';
const inFlight=new Map(), ownDebuggers=new Set(), opening=new Set();
// Navigation URLs can contain credentials. Keep them only in memory and bind
// them to the exact lease, never to a reusable tab number or storage entry.
const navigation=new WeakMap(), destinations=new WeakMap();
const ready=(async()=>{
  const local=await chrome.storage.local.get(['profile','paused']);
  profile=local.profile || {id:crypto.randomUUID(),name:'Chrome '+crypto.randomUUID().slice(0,4)};
  paused=!!local.paused;
  const state=await chrome.storage.session.get(['leases','history','orders']);
  leases=state.leases || {}; history=state.history || []; orders=state.orders || {};
  await chrome.storage.local.set({profile});
})();
const save=()=>chrome.storage.session.set({leases,history,orders});
function forget(id) {
  const windowId=leases[id]?.restoreWindow;
  delete leases[id];
  if(windowId!==undefined && !Object.values(leases).some(l=>l.restoreWindow===windowId))delete orders[windowId];
}
async function rememberPosition(tab,lease) {
  // One snapshot per window: grouping a second tab shifts the indices of later
  // borrowers. Only numeric IDs live in session storage until the last return.
  const w=tab.windowId;
  if(!orders[w]?.includes(tab.id)){
    const ids=(await chrome.tabs.query({windowId:w})).filter(t=>t.windowId===w && !leases[t.id]?.created)
      .sort((a,b)=>a.index-b.index).map(t=>t.id);
    if(!orders[w])orders[w]=ids;
    else{
      const next=ids.slice(ids.indexOf(tab.id)+1).find(id=>orders[w].includes(id));
      orders[w].splice(next===undefined ? orders[w].length : orders[w].indexOf(next),0,tab.id);
    }
  }
  lease.restoreWindow=w;
}
async function restorePosition(tabId,lease) {
  const w=lease.restoreWindow, order=orders[w];
  if(!order)return;
  const tabs=(await chrome.tabs.query({windowId:w})).filter(t=>t.windowId===w).sort((a,b)=>a.index-b.index);
  const tab=tabs.find(t=>t.id===tabId);
  if(!tab || tab.pinned || tab.groupId!==-1 || !Number.isInteger(tab.index))return;
  // Return only this tab, relative to neighbours that are still in this window.
  // Ignore other temporary groups until they too have been restored.
  const rest=tabs.filter(t=>t.id!==tabId);
  const positions=new Map();
  rest.forEach((t,index)=>{if(leases[t.id]?.restoreWindow!==w)positions.set(t.id,index);});
  const pos=order.indexOf(tabId);
  if(pos<0)return;
  const left=positions.get(order.slice(0,pos).reverse().find(id=>positions.has(id))) ?? -1;
  const right=positions.get(order.slice(pos+1).find(id=>positions.has(id))) ?? rest.length;
  if(left>=right || (left<tab.index && tab.index<=right))return;
  const index=tab.index<=left ? left+1 : right;
  // Never split a user group when its members changed during this task.
  if(rest[index]?.groupId>=0 && rest[index-1]?.groupId===rest[index].groupId)return;
  await chrome.tabs.move(tabId,{index});
}
const send=msg=>{try {port?.postMessage(msg);} catch {}};
const fail=(code,message)=>{throw new BridgeError(code,message);};
function record(method,tabId,ok,code) {
  history.unshift({at:Date.now(),method,tabId,ok,code}); history=history.slice(0,40); save();
}
const groupTitle=(label,busy)=>`${busy?'● ':''}${label} · AB`;
function ownedGroup(group,lease) {
  return group && group.windowId===lease.groupWindow &&
    [groupTitle(lease.groupLabel,false),groupTitle(lease.groupLabel,true)].includes(group.title);
}
async function taskInfo(tab,sessionId) {
  const lease=leases[tab.id];
  if(!sessionId || lease?.sessionId!==sessionId || !lease.taskName)return {};
  const info={taskName:lease.taskName,groupStatus:'unconfirmed'};
  if(tab.pinned)info.groupStatus='pinned';
  else if(tab.groupId===lease.agentGroup && Number.isInteger(lease.agentGroup)){
    const group=await chrome.tabGroups.get(lease.agentGroup).catch(()=>null);
    if(ownedGroup(group,lease))Object.assign(info,{groupStatus:'grouped',groupTitle:group.title});
    else if(group && lease.groupVerified)info.groupStatus='user_group';
  }else if(tab.groupId>=0)info.groupStatus='user_group';
  else if(lease.groupVerified)info.groupStatus='user_ungrouped';
  return info;
}
async function listTabs(sessionId) {
  const tabs=await chrome.tabs.query({});
  return Promise.all(tabs.filter(t=>!t.incognito && /^https?:/.test(t.pendingUrl || t.url || '')).map(async t=>{
    const lease=leases[t.id], info=await taskInfo(t,sessionId);
    const grouped=!info.groupStatus || info.groupStatus==='grouped';
    return {...tabInfo(t),owned:!!lease,sessionId:lease?.sessionId,...info,
      ...(lease?{created:lease.created,closeEligible:grouped && canRelease(lease,t),...navigationInfo(lease,t)}:{})};
  }));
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
function mark(tabId,busy,required=true) {
  // Joining a group can shift unrelated indices. It must not interleave with
  // the neighbour lookup and tabs.move used to restore another borrowed tab.
  return queue.run('tab-strip',()=>markTab(tabId,busy,required));
}
async function markTab(tabId,busy,required) {
  await chrome.action.setBadgeText({tabId,text:busy?'RUN':leases[tabId]?'AG':''}).catch(()=>{});
  await chrome.action.setBadgeBackgroundColor({tabId,color:busy?'#8b5cf6':'#475569'}).catch(()=>{});
  const lease=leases[tabId];if(!lease)return;
  try {
    const tab=await chrome.tabs.get(tabId);
    if(tab.pinned || !lease.taskName)return;
    if(lease.agentGroup!==undefined){
      // A detached, regrouped or manually renamed tab belongs to the user.
      if(tab.groupId!==lease.agentGroup || !ownedGroup(await chrome.tabGroups.get(tab.groupId),lease)){
        await handoff(tabId);
        return;
      }
    }else{
      if(tab.groupId!==-1)return;
      if(!lease.created)await rememberPosition(tab,lease);
      const groups=new Map();
      for(const l of Object.values(leases)){
        if(l.groupWindow===tab.windowId && l.groupVerified)groups.set(l.agentGroup,l);
      }
      // A user may have taken over an older group without changing its ID.
      // Find the current live task group even while the old leases are present.
      let peer;
      const labels=new Set();
      for(const l of groups.values()){
        if(l.sessionId!==lease.sessionId || l.taskName!==lease.taskName){
          labels.add(l.groupLabel);
          continue;
        }
        const group=await chrome.tabGroups.get(l.agentGroup).catch(()=>null);
        if(ownedGroup(group,l)){peer=l;break;}
      }
      if(peer){
        await chrome.tabs.group({tabIds:[tabId],groupId:peer.agentGroup});
        lease.agentGroup=peer.agentGroup;
        lease.groupLabel=peer.groupLabel;
      }else{
        let label=lease.taskName;
        for(let i=2;labels.has(label);i++)label=`${lease.taskName} ${i}`;
        lease.agentGroup=await chrome.tabs.group({tabIds:[tabId],createProperties:{windowId:tab.windowId}});
        lease.groupLabel=label;
      }
      lease.groupWindow=tab.windowId;
    }
    const groupBusy=[...inFlight.keys()].some(t=>leases[t]?.agentGroup===lease.agentGroup);
    await chrome.tabGroups.update(lease.agentGroup,{title:groupTitle(lease.groupLabel,groupBusy),color:groupBusy?'purple':'grey'});
    const actual=await chrome.tabs.get(tabId);
    const group=await chrome.tabGroups.get(lease.agentGroup);
    if(actual.groupId!==lease.agentGroup || actual.windowId!==lease.groupWindow || !ownedGroup(group,lease))
      fail('GROUP_UNCONFIRMED','Chrome did not confirm the task group.');
    lease.groupVerified=true;
    await save();
  }catch{
    record('group',tabId,false,'GROUP_UNCONFIRMED');
    if(required)fail('GROUP_UNCONFIRMED','Chrome did not confirm the task group. Check browser_tabs before continuing.');
  }
}
async function handoff(tabId) {
  await ready;
  const lease=leases[tabId];
  if(lease?.created && !lease.keep){
    navigation.delete(lease);destinations.delete(lease);
    lease.keep=true;await save();
  }
}
function canRelease(lease,tab) {
  const destination=destinations.get(lease);
  return !paused && canCloseCreated(lease,tab) && (!destination || destination.url===tab.url);
}
function navigationInfo(lease,tab) {
  if(paused || !lease.created || lease.keep)return {};
  if(!tab.pendingUrl)return destinations.get(lease)?.url===tab.url ? {agentNavigation:'committed'} : {};
  const intent=navigation.get(lease);
  if(intent?.pending===tab.pendingUrl && Date.now()<=intent.until && canCloseCreated(lease,{...tab,pendingUrl:undefined}))
    return {agentNavigation:'pending'};
  return {};
}
async function observeNavigation(tabId,lease,intent) {
  if(!intent || navigation.get(lease)!==intent)return;
  // A form or a JS handler may dispatch just after the input acknowledgement.
  // Only a pending browser navigation can extend this observation past dispatch.
  let tab=await chrome.tabs.get(tabId);
  if(!tab.pendingUrl && !intent.sampled && navigation.get(lease)===intent){
    await new Promise(resolve=>setTimeout(resolve,100));
    tab=await chrome.tabs.get(tabId);
  }
  if(navigation.get(lease)!==intent)return;
  if(tab.pendingUrl && /^https?:/.test(tab.pendingUrl)){
    intent.pending=tab.pendingUrl;
    intent.until=Date.now()+30000;
  }else{
    // Drain URL notifications already queued with this reply, then disarm.
    setTimeout(()=>{if(navigation.get(lease)===intent)navigation.delete(lease);},0);
  }
}
async function confirmRedirect(tabId,loaderId) {
  // A redirect keeps its document loader. An unrelated background navigation
  // that supersedes the request gets a new loader, even without tab activation.
  try {
    const {frameTree}=await cdp(tabId,send=>send('Page.getFrameTree'),false);
    return frameTree?.frame?.loaderId===loaderId;
  }catch{return false;}
}
async function releaseTarget(tabId) {
  try{return await chrome.tabs.get(tabId);}
  catch(error){
    // Losing a read is not proof that the tab disappeared. Keep the lease on
    // an ambiguous reply so a later inspection can still identify the owner.
    if((await chrome.tabs.query({})).some(t=>t.id===tabId))throw error;
    return null;
  }
}
async function releaseTab(tabId, closeCreated=false, strict=false, deadline) {
  const lease=leases[tabId];
  if(!lease)return false;
  if(closeCreated){
    let tab=await releaseTarget(tabId);
    // Never cancel an in-progress submission by closing the tab. If its commit
    // takes longer than this request, leave time for a partial receipt.
    const until=Math.min(Date.now()+10000,(deadline || Infinity)-200);
    while(tab && navigationInfo(lease,tab).agentNavigation==='pending'){
      if(Date.now()+50>=until)fail('NAVIGATION_PENDING','Navigation is still pending. Inspect tabs before releasing.');
      await new Promise(resolve=>setTimeout(resolve,50));
      tab=await releaseTarget(tabId);
    }
  }
  // Each tab waits independently. Change the tab strip in sequence so that
  // restoring a borrowed tab cannot invalidate another tab's position.
  return queue.run('tab-strip',async()=>{
    if(leases[tabId]!==lease)return false;
    if(deadline && Date.now()>=deadline)fail('EXPIRED','Request expired before tab release.');
    return finishRelease(tabId,lease,closeCreated,strict,deadline);
  });
}
async function finishRelease(tabId,lease,closeCreated,strict,deadline) {
  let closed=false;
  if(closeCreated){
    let tab=await releaseTarget(tabId);
    if(tab && navigationInfo(lease,tab).agentNavigation==='pending')
      fail('NAVIGATION_PENDING','Navigation is still pending. Inspect tabs before releasing.');
    const destination=destinations.get(lease);
    if(destination?.loaderId && canRelease(lease,tab)){
      if(!await confirmRedirect(tabId,destination.loaderId))await handoff(tabId);
      tab=await releaseTarget(tabId);
    }
    // Renaming a group keeps its numeric ID and never fires tabs.onUpdated.
    // Respect this handoff even when no command ran between the rename and release.
    if(lease.groupVerified && canRelease(lease,tab)){
      const group=await chrome.tabGroups.get(lease.agentGroup);
      if(!ownedGroup(group,lease))await handoff(tabId);
      tab=await releaseTarget(tabId);
    }
    // Check again inside the tab queue, immediately before removal. User takeover
    // is sticky for the entire lease, even after switching to another tab.
    if(leases[tabId]===lease && !inFlight.has(tabId) && canRelease(lease,tab)){
      if(deadline && Date.now()>=deadline)fail('EXPIRED','Request expired before tab removal.');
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
  if(!closed){
    const t=await releaseTarget(tabId);
    if(t && t.groupId===lease.agentGroup && t.windowId===lease.groupWindow){
      const group=await chrome.tabGroups.get(t.groupId);
      if(ownedGroup(group,lease) || (!lease.groupVerified && !group.title)){
        await chrome.tabs.ungroup([tabId]);
        const restored=await releaseTarget(tabId);
        if(restored?.groupId===lease.agentGroup)fail('RELEASE_UNCONFIRMED','Chrome did not remove the temporary group.');
        if(restored && !lease.created)await restorePosition(tabId,lease);
      }
    }
    await chrome.action.setBadgeText({tabId,text:''}).catch(()=>{});
  }
  // onRemoved may already have deleted the lease. The caller still released it.
  if(leases[tabId]===lease)forget(tabId);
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
    const requested=taskLabel(args.taskName);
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
    }else tab=selectTab(await chrome.tabs.query({}),{...args,url,taskName:requested},leases);
    const prior=tab && leases[tab.id];
    if(prior?.taskName && requested && prior.taskName!==requested)fail('TASK_MISMATCH','This tab is already leased for another task.');
    const names=new Set(Object.values(leases).filter(l=>l.sessionId===args.sessionId && l.taskName).map(l=>l.taskName));
    const taskName=requested || prior?.taskName || (names.size===1 && [...names][0]) ||
      new URL(url).hostname.replace(/^www\./,'').slice(0,32) || '网页';
    const created=!tab;
    if(!tab){
      // Verify the group before the first website request, including child tabs.
      tab=await chrome.tabs.create({url:'about:blank',active:false});
      leases[tab.id]={sessionId:args.sessionId,taskName,created:true,preparing:true,createdWindow:tab.windowId,touched:Date.now(),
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
    lease.taskName=taskName;
    lease.touched=Date.now();
    await save();
    try{
      await mark(tab.id,false);
      checkDeadline(args);
      const target=await chrome.tabs.get(tab.id);
      if(created && (target.active || target.pinned || target.audible || lease.keep ||
         target.windowId!==lease.createdWindow || target.groupId!==lease.agentGroup ||
         (target.pendingUrl || target.url)!=='about:blank'))
        fail('TAB_CHANGED','The temporary tab was taken over before navigation.');
    }catch(error){
      if(!prior)await releaseTab(tab.id,created);
      throw error;
    }
    opening.add(tab.id);
    try{
      if(created || !sameURL(tab.pendingUrl || tab.url,url)){
        navigation.delete(lease);destinations.delete(lease);
        await chrome.tabs.update(tab.id,{url});
        delete lease.preparing;
      }
      await waitLoaded(tab.id,args.timeoutMs);
    }finally{
      opening.delete(tab.id);
      lease.touched=Date.now();lease.loaded=true;await save();
    }
    tab=await chrome.tabs.get(tab.id);await publish();
    return {...tabInfo(tab),...await taskInfo(tab,args.sessionId),created,reused:!created,expectedUrl:tab.url,sessionId:args.sessionId};
    }).catch(async error=>{
      // A rejected first navigation or an expired queue entry can leave an
      // invisible (non-web) lease. Only dispose of our untouched staging tab.
      const lease=leases[tab.id];
      if(created && lease?.preparing && lease.sessionId===args.sessionId && !lease.keep){
        await queue.run(tab.id,async()=>{
          const current=await chrome.tabs.get(tab.id).catch(()=>null);
          if(leases[tab.id]===lease && current?.url==='about:blank' && !current.pendingUrl)
            await releaseTab(tab.id,true);
        });
      }
      throw error;
    });
  });
}
async function waitLoaded(tabId,timeout=15000) {
  const end=Date.now()+Math.min(timeout||15000,30000);
  while(Date.now()<end){const t=await chrome.tabs.get(tabId);if(t.status==='complete' && !t.pendingUrl && t.url!=='about:blank')return;await new Promise(r=>setTimeout(r,100));}
  fail('NAVIGATION_TIMEOUT','Page is still loading. Inspect the same tab before retrying.');
}
async function page(tabId,action,args){
  const r=await chrome.scripting.executeScript({target:{tabId},func:pageAction,args:[action,args]});
  const result=r[0]?.result;if(!result)fail('PAGE_UNAVAILABLE','No page result. Refresh the snapshot.');
  if(result.error)fail(result.error.code,result.error.message);return result;
}
async function cdp(tabId,fn,enablePage=true) {
  let attached=false;
  try{await chrome.debugger.attach({tabId},'1.3');attached=true;
    if(enablePage){
      ownDebuggers.add(tabId);
      await chrome.debugger.sendCommand({tabId},'Page.enable');
    }
    const result=await fn((method,params={})=>chrome.debugger.sendCommand({tabId},method,params));
    const intent=navigation.get(leases[tabId]);
    if(enablePage && intent && !intent.loaderId && !intent.pending){
      // Form submission can start just after mouseReleased. Observe the
      // browser's loader ID before detaching from this command.
      await new Promise(resolve=>setTimeout(resolve,100));
      intent.sampled=true;
    }
    return result;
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
    l.touched=Date.now();inFlight.set(t.id,{sessionId:l.sessionId});
    let intent;
    const dispatch=()=>{
      if(l.created && !l.keep && !t.pendingUrl){
        intent={until:Date.now()+30000};
        navigation.set(l,intent);
      }
    };
    try {
      await mark(t.id,true);
      checkDeadline(args);
      let result;
      switch(args.method) {
        case 'snapshot': result=await page(t.id,'snapshot',args);break;
        case 'fill': dispatch();result=await page(t.id,'fill',args);break;
        case 'click': {
          const hit=await page(t.id,'click',args);
          if(hit.href && hit.target==='_blank' && /^https?:/.test(hit.href)) result={linkToOpen:hit.href};
          else result=await cdp(t.id,async send=>{
            // A never-visible tab may have no compositor surface: its first input can be dropped.
            // Paint one pixel without activating the tab, then revalidate geometry before one click.
            await send('Page.captureScreenshot',{format:'png',clip:{x:0,y:0,width:1,height:1,scale:1},captureBeyondViewport:false});
            const position=await page(t.id,'click',args);
            await send('Input.dispatchMouseEvent',{type:'mouseMoved',x:position.x,y:position.y});
            dispatch();
            await send('Input.dispatchMouseEvent',{type:'mousePressed',x:position.x,y:position.y,button:'left',buttons:1,clickCount:1});
            await send('Input.dispatchMouseEvent',{type:'mouseReleased',x:position.x,y:position.y,button:'left',buttons:0,clickCount:1});
            return {clicked:true};
          });
          break;
        }
        case 'navigate': dispatch();await chrome.tabs.update(t.id,{url:webURL(args.url).href});await waitLoaded(t.id,args.timeoutMs);result=tabInfo(await chrome.tabs.get(t.id));break;
        case 'evaluate': result=await cdp(t.id,async send=>{
          dispatch();
          const r=await send('Runtime.evaluate',{expression:`(() => {if(location.href !== ${JSON.stringify(args.expectedUrl)}) throw new Error('BR_URL_CHANGED'); return (0,eval)(${JSON.stringify(args.expression)});})()`,awaitPromise:true,returnByValue:true,allowUnsafeEvalBlockedByCSP:true,timeout:Math.min(args.timeoutMs||10000,30000)});
          if(r.exceptionDetails)fail('JAVASCRIPT_ERROR',r.exceptionDetails.exception?.description||r.exceptionDetails.text);
          return {value:r.result.value,description:r.result.description};
        });break;
        case 'screenshot': result=await cdp(t.id,send=>send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false}));break;
        case 'cdp':
          if(!/^(DOM\.|CSS\.|Accessibility\.|Network\.get|Page\.(captureScreenshot|get|printToPDF)|Runtime\.(evaluate|getProperties)|Input\.)/.test(args.cdpMethod))
            fail('CDP_RESTRICTED','Use explicit browser tools for navigation, tabs and focus.');
          result=await cdp(t.id,send=>{
            if(/^(Input\.dispatch|Runtime\.evaluate$)/.test(args.cdpMethod))dispatch();
            return send(args.cdpMethod,args.params||{});
          });break;
        default:fail('UNKNOWN_METHOD',args.method);
      }
      await observeNavigation(t.id,l,intent);
      const current=await chrome.tabs.get(t.id);
      record(args.method,t.id,true);return {...result,tab:tabInfo(current),expectedUrl:current.url};
    }catch(e){
      if(intent && navigation.get(l)===intent)navigation.delete(l);
      record(args.method,t.id,false,e.code||'CHROME_ERROR');throw e;
    }
    finally {l.touched=Date.now();inFlight.delete(t.id);await mark(t.id,false,false);await save();await publish();}
  });
}
async function route(args) {
  await ready;
  checkDeadline(args);
  if(args.method==='status')return {connection,lastError,profile,paused,version:chrome.runtime.getManifest().version,tabs:await listTabs(),history};
  if(args.method==='tabs')return {tabs:await listTabs(args.sessionId),leasedTabIds:Object.keys(leases).map(Number).filter(id=>leases[id].sessionId===args.sessionId)};
  if(typeof args.sessionId!=='string' || !args.sessionId)fail('SESSION_REQUIRED','Missing agent session ID.');
  if(args.method==='release') {
    const single=args.tabId!==undefined;
    const ids=single?[args.tabId]:Object.keys(leases).map(Number);
    const selected=ids.map(id=>[id,leases[id]]).filter(([,lease])=>lease?.sessionId===args.sessionId);
    const outcomes=await Promise.allSettled(selected.map(([id,lease])=>queue.run(id,async()=>{
      checkDeadline(args);
      if(leases[id]!==lease)return;
      return releaseTab(id,args.closeCreated!==false,single && args.closeCreated===true,args._deadline);
    })));
    const releasedIds=[],closedIds=[],failures=[];
    for(const [i,outcome] of outcomes.entries()){
      const [tabId]=selected[i];
      if(outcome.status==='rejected'){
        if(single)throw outcome.reason;
        const code=outcome.reason instanceof BridgeError ? outcome.reason.code : 'CHROME_ERROR';
        failures.push({tabId,code});
      }else if(outcome.value!==undefined){
        releasedIds.push(tabId);
        if(outcome.value)closedIds.push(tabId);
      }
    }
    await publish();
    const receipt={released:releasedIds.length,closed:closedIds.length,releasedIds,closedIds};
    if(!failures.length)return receipt;
    const remainingIds=ids.filter(id=>leases[id]?.sessionId===args.sessionId);
    return {...receipt,ok:false,code:'RELEASE_PARTIAL',failures,remainingIds};
  }
  if(paused)fail('PAUSED','Browser bridge is paused.');
  if(args.method==='open')return acquire(args);
  if(args.method==='cookies')return cookies(args);
  const result=await operate(args);
  if(result.linkToOpen){
    const url=result.linkToOpen;delete result.linkToOpen;
    result.openedTab=await acquire({...args,tabId:undefined,url,taskName:leases[args.tabId]?.taskName,excludeTabId:args.tabId});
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
chrome.debugger.onEvent.addListener((source,method,params)=>{
  if(method==='Page.frameStartedNavigating' && ownDebuggers.has(source.tabId)){
    const intent=navigation.get(leases[source.tabId]);
    if(intent && !intent.loaderId && params.loaderId){
      intent.loaderId=params.loaderId;
      intent.requestUrl=params.url;
    }
  }
  if(method==='Page.javascriptDialogOpening' && ownDebuggers.has(source.tabId))
    chrome.debugger.sendCommand(source,'Page.handleJavaScriptDialog',{accept:false}).catch(()=>{});
});
chrome.debugger.onDetach.addListener(source=>ownDebuggers.delete(source.tabId));
chrome.tabs.onRemoved.addListener(async id=>{await ready;forget(id);await save();await publish();});
let updateTimer;
const schedulePublish=()=>{clearTimeout(updateTimer);updateTimer=setTimeout(()=>publish().catch(()=>{}),150);};
chrome.tabs.onCreated.addListener(schedulePublish);
chrome.tabs.onUpdated.addListener(async (id,change,tab)=>{
  await ready;
  const lease=leases[id];
  if(lease?.created && (tab.active || tab.pinned || tab.audible ||
    (change.groupId!==undefined && lease.agentGroup!==undefined && change.groupId!==lease.agentGroup)))await handoff(id);
  if(lease?.created && !lease.keep && lease.loaded && !opening.has(id)){
    const intent=navigation.get(lease);
    if(change.url){
      // Consume exactly one main-tab commit, including a server redirect.
      navigation.delete(lease);
      const request=intent?.pending || intent?.requestUrl;
      const redirect=request && !sameURL(request,change.url);
      if(!intent || Date.now()>intent.until || !/^https?:/.test(change.url) ||
         (redirect && (!intent.loaderId || !sameURL(intent.requestUrl,request))))await handoff(id);
      else destinations.set(lease,{url:change.url,loaderId:redirect ? intent.loaderId : undefined});
    }else if(change.status==='complete' && intent?.pending)navigation.delete(lease);
  }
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
