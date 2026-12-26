// Executed in the extension's isolated world. References belong to exactly one snapshot/document.
export function pageAction(action, args = {}) {
  const fail = (code, message) => ({error:{code,message}});
  if(args.expectedUrl && location.href!==args.expectedUrl)return fail('URL_CHANGED','Document navigated before execution.');
  const visible = el => { const r=el.getBoundingClientRect(); const s=getComputedStyle(el); return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none'; };
  if (action === 'snapshot') {
    const id=crypto.randomUUID(), nodes=new Map();
    const candidates=[...document.querySelectorAll('a[href],button,input,textarea,select,[role="button"],[role="link"],[contenteditable="true"]')].filter(visible);
    const elements=candidates.slice(0,300).map((el,i) => {
      const ref=`${id}:${i}`; nodes.set(ref,el);
      return {ref, tag:el.tagName.toLowerCase(), role:el.getAttribute('role'), type:el.type || undefined,
        name:(el.getAttribute('aria-label') || el.labels?.[0]?.innerText || el.innerText || el.getAttribute('placeholder') || el.name || '').trim().slice(0,180),
        href:el.href || undefined, disabled:!!el.disabled, checked:el.checked,
        value:el.type==='password' ? '[password]' : (el.value?.slice(0,300))};
    });
    globalThis.__brSnapshot={id,nodes};
    return {url:location.href,title:document.title,snapshotId:id,text:document.body?.innerText.slice(0,args.maxChars || 16000) || '',elements,truncated:candidates.length>300};
  }
  let el;
  if (args.ref) el=globalThis.__brSnapshot?.nodes.get(args.ref);
  else if (args.selector) {
    let matches; try { matches=document.querySelectorAll(args.selector); } catch { return fail('INVALID_SELECTOR','Invalid CSS selector.'); }
    if (matches.length!==1) return fail('AMBIGUOUS_SELECTOR',`Selector matched ${matches.length} elements; use a snapshot ref.`);
    el=matches[0];
  }
  if (!el?.isConnected) return fail('STALE_REF','Element reference expired. Take a new snapshot.');
  if (!visible(el) || el.disabled) return fail('ELEMENT_UNAVAILABLE','Element is hidden or disabled.');
  if (action==='fill') {
    if (!el.matches('input,textarea,[contenteditable="true"]')) return fail('NOT_EDITABLE','Element is not a text field.');
    if (el.readOnly || ['file','checkbox','radio','submit','button'].includes(el.type)) return fail('NOT_EDITABLE','Use the appropriate control action.');
    if (el.isContentEditable) el.textContent=args.value;
    else {
      const proto=el.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto,'value').set.call(el,args.value);
    }
    el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true}));
    return {filled:true,url:location.href};
  }
  if(action==='click') {
    el.scrollIntoView({block:'center',inline:'center',behavior:'instant'});
    const r=el.getBoundingClientRect(), x=r.left+r.width/2, y=r.top+r.height/2;
    const top=document.elementFromPoint(x,y);
    if(top!==el && !el.contains(top)) return fail('ELEMENT_OCCLUDED','Element is covered by another element.');
    return {x,y,href:el.closest('a[href]')?.href,target:el.closest('a[href]')?.target};
  }
  return fail('UNKNOWN_ACTION',action);
}
