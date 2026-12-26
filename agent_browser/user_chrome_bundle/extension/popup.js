const $=id=>document.getElementById(id);
let state=null, cookieData=[], cookieURL='', generation=0, panel='activity';
const message=text=>{$('message').textContent=text;};
async function request(msg){const r=await chrome.runtime.sendMessage(msg);if(!r?.ok)throw Error(r?.error||'插件未响应');return r.data;}
function el(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;}
const empty=(target,text)=>{target.replaceChildren(el('div',text,'empty'));};
async function refreshState(){
  state=await request({cmd:'status'});
  $('connection').textContent=state.paused?'已暂停':({connected:'本机已连接',connecting:'连接中',disconnected:'未连接'})[state.connection];
  $('connection').className='pill '+state.connection;
  if(document.activeElement!==$('profile-name'))$('profile-name').value=state.profile.name;
  $('profile-id').textContent=state.profile.id;$('profile-id').title=state.profile.id;
  $('pause').textContent=state.paused?'恢复 Agent':'暂停 Agent';
  const owned=state.tabs.filter(t=>t.owned);$('tab-count').textContent=owned.length;
  $('agent-tabs').replaceChildren();
  if(!owned.length)empty($('agent-tabs'),'还没有 Agent 页面 · 任务开始后会显示在这里');
  for(const t of owned){const row=el('div',undefined,'tab-row'),button=el('button',t.title||t.url);button.title=t.url;
    button.addEventListener('click',async()=>{const tab=await chrome.tabs.update(t.id,{active:true});await chrome.windows.update(tab.windowId,{focused:true});});
    row.append(el('span',undefined,'tab-icon'),button);$('agent-tabs').append(row);}
  $('history').replaceChildren();
  if(!state.history.length)empty($('history'),'暂无操作记录');
  for(const item of state.history.slice(0,8)){const row=el('div',undefined,'history-row');row.append(el('span',`${item.ok?'✓':'!'} ${item.method} · #${item.tabId}`,item.ok?'ok':'error'),el('span',new Date(item.at).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'}),'muted'));row.title=item.code||'';$('history').append(row);}
  $('connection-help').hidden=state.connection!=='disconnected';
  $('connection-help').textContent='请点击"重新连接", 再运行 br doctor --user. 若尚未安装本机桥接, 请运行 agent-browser setup, 然后在 chrome://extensions 重新加载扩展.'+(state.lastError?' '+state.lastError:'');
  const selected=$('cookie-tab').value;
  const [active]=await chrome.tabs.query({active:true,currentWindow:true});
  $('cookie-tab').replaceChildren(...state.tabs.map(t=>{const o=el('option',(t.title||t.url).slice(0,65));o.value=t.id;return o;}));
  if(state.tabs.some(t=>String(t.id)===selected))$('cookie-tab').value=selected;
  else if(active)$('cookie-tab').value=active.id;
}
function filtered(){const q=$('search').value.toLowerCase();return cookieData.filter(c=>(c.name+' '+c.domain).toLowerCase().includes(q));}
function renderCookies(){
  const items=filtered();$('cookie-count').textContent=`${items.length} / ${cookieData.length} 个 Cookie`;
  $('copy').disabled=$('export').disabled=!items.length;$('cookie-list').replaceChildren();
  if(!items.length)empty($('cookie-list'),cookieData.length?'没有匹配的 Cookie':'这个页面没有可用 Cookie');
  for(const c of items){const row=el('div',undefined,'cookie'),head=el('div',undefined,'row'),flags=el('div',undefined,'flags');
    for(const [ok,label] of [[c.httpOnly,'HttpOnly'],[c.secure,'Secure'],[c.partitionKey,'分区']])if(ok)flags.append(el('span',label,'flag'));
    head.append(el('span',c.name,'cookie-name'),flags);
    const expiration=c.session?'会话 Cookie':new Date(c.expirationDate*1000).toLocaleString();
    row.append(head,el('div',c.domain+c.path+' · '+expiration,'cookie-meta'),el('div',$('reveal').checked?c.value:'••••••••••••','cookie-value'));
    if(c.partitionKey)row.append(el('div','分区站点：'+c.partitionKey.topLevelSite,'cookie-meta'));
    $('cookie-list').append(row);}
}
async function fetchCookies(){
  const run=++generation;cookieData=[];$('reveal').checked=false;renderCookies();
  const tabId=Number($('cookie-tab').value);if(!tabId){empty($('cookie-list'),'打开一个 http(s) 页面后重试');return;}
  empty($('cookie-list'),'正在读取…');
  try{const data=await request({cmd:'cookies',tabId,includeValues:true});if(run!==generation)return;
    cookieData=data.items;cookieURL=data.url;renderCookies();if(data.warnings.length)message(data.warnings.join(' '));
  }catch(e){if(run===generation){empty($('cookie-list'),e.message);message(e.message);}}
}
for(const button of document.querySelectorAll('.nav'))button.addEventListener('click',async()=>{
  panel=button.dataset.panel;document.body.classList.toggle('cookies-view',panel==='cookies');for(const b of document.querySelectorAll('.nav')){const active=b===button;b.classList.toggle('active',active);b.setAttribute('aria-selected',String(active));}
  $('activity').hidden=panel!=='activity';$('cookies').hidden=panel!=='cookies';message('');
  if(panel==='cookies'){await refreshState();await fetchCookies();}
});
$('pause').addEventListener('click',()=>request({cmd:'settings',paused:!state.paused}).then(refreshState).catch(e=>message(e.message)));
$('save-name').addEventListener('click',()=>request({cmd:'settings',name:$('profile-name').value}).then(()=>{message('名称已保存');return refreshState();}).catch(e=>message(e.message)));
$('release').addEventListener('click',()=>request({cmd:'releaseAll'}).then(refreshState).catch(e=>message(e.message)));
$('reconnect').addEventListener('click',()=>request({cmd:'reconnect'}).then(refreshState).catch(e=>message(e.message)));
$('refresh').addEventListener('click',fetchCookies);$('cookie-tab').addEventListener('change',fetchCookies);
$('search').addEventListener('input',renderCookies);$('reveal').addEventListener('change',renderCookies);
$('copy').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(filtered().map(c=>`${c.name}=${c.value}`).join('; '));message(`已复制 ${filtered().length} 个 Cookie`);}catch{message('复制失败，请使用导出 JSON。');}});
$('export').addEventListener('click',()=>{const blob=new Blob([JSON.stringify({url:cookieURL,cookies:filtered()},null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=el('a');a.href=url;a.download='cookies-'+new URL(cookieURL).hostname+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);message('已导出 JSON（含实际值）');});
refreshState().catch(e=>message(e.message));
setInterval(()=>{if(panel==='activity')refreshState().catch(()=>{});},2500);
