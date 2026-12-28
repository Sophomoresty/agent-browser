// JavaScript for Automation (osascript). No script is executed in a webpage.
function run(argv) {
  const request = JSON.parse(argv[0]);
  const failure = error => JSON.stringify({error});
  try {
    ObjC.import('AppKit');
    const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier('com.google.Chrome');
    if (!Number(apps.count)) return failure('chrome_not_running');
    if (Number(apps.count) !== 1) return failure('ambiguous_chrome_process');
    const app = apps.firstObject;
    const started = Number(app.launchDate.timeIntervalSince1970);
    if (!Number.isFinite(started) || started <= 0) return failure('chrome_instance_unconfirmed');
    const instance = String(app.processIdentifier) + ':' + String(started);
    if (request.action === 'snapshot' && ObjC.unwrap(app.executableURL.path) !== request.executable)
      return failure('unexpected_chrome_installation');
    if (request.instance && request.instance !== instance) return failure('chrome_restarted');
    const chrome = Application('com.google.Chrome');
    if (!chrome.running()) return failure('chrome_not_running');
    const result = nativeAction(chrome, request, instance);
    if (app.terminated) return failure('chrome_restarted');
    return JSON.stringify(result);
  } catch (e) {
    return failure(e.errorNumber === -1743 ? 'automation_denied' : 'chrome_window_unconfirmed');
  }
}

function nativeAction(chrome, request, instance) {
  const {action, windowId, tabId, url} = request;
  const all = chrome.windows();
  const normal = all.filter(w => w.mode() === 'normal');
  const topId = () => Number(chrome.windows[0].id());
  const changed = {error:'chrome_window_changed'};
  const pinned = id => chrome.windows.byId(String(id));
  const ids = w => w.tabs.id().map(Number);
  if (action === 'inventory' || action === 'snapshot') {
    const windows = normal.map(w => ({
      windowId:Number(w.id()), activeTabId:Number(w.activeTab.id()),
      front:!w.minimized() && Number(w.id()) === Number(all[0].id()), minimized:w.minimized()
    }));
    const result = {instance, windows};
    if (action === 'snapshot') result.previousIds = normal.map(ids).flat();
    return result;
  }
  if (action === 'marker') {
    // Read only the probe's coordinates. Do not return other profiles' URLs or titles.
    const matches = [];
    for (const w of normal) {
      for (const tab of w.tabs()) {
        if (tab.url() === url) matches.push({windowId:Number(w.id()), tabId:Number(tab.id())});
      }
    }
    if (matches.length !== 1) return {error:matches.length ? 'ambiguous_probe' : 'probe_missing'};
    return matches[0];
  }
  if (normal.filter(w => Number(w.id()) === windowId).length !== 1) return changed;
  const w = pinned(windowId);
  const sameWindow = () => Number(w.id()) === windowId && w.mode() === 'normal';
  const exactTab = id => w.tabs.byId(String(id));
  const sameTab = id => sameWindow() && ids(w).includes(id) &&
    Number(exactTab(id).id()) === id && exactTab(id).url() === url;
  if (action === 'cleanup') {
    if (!sameTab(tabId)) return {error:'probe_changed'};
    const only = ids(w).length === 1;
    const probe = exactTab(tabId);
    const restore = Number(w.activeTab.id()) === tabId && ids(w).includes(request.previous);
    if (restore) {
      const index = ids(w).indexOf(request.previous);
      if (index < 0 || !sameTab(tabId) || Number(w.activeTab.id()) !== tabId) return changed;
      w.activeTabIndex = index + 1;
      if (Number(w.activeTab.id()) !== request.previous) return changed;
    }
    if (!sameTab(tabId) || only !== (ids(w).length === 1)) return {error:'probe_changed'};
    if (only) probe.url = 'chrome://newtab/';
    else probe.close();
    for (let n = 0; n < 20; n++) {
      if (!sameWindow()) return changed;
      const remaining = ids(w);
      if (remaining.length && (only ? remaining.includes(tabId) && probe.url() !== url : !remaining.includes(tabId))) {
        if (restore && Number(w.activeTab.id()) !== request.previous) return changed;
        return {windowId, cleared:true};
      }
      delay(0.05);
    }
    return {error:'cleanup_unconfirmed'};
  }
  if (action === 'tabs') {
    const active = Number(w.activeTab.id());
    const tabs = ids(w).map(id => {
      const tab = exactTab(id);
      return {tabId:id, windowId, url:tab.url(), title:tab.title(), active:id === active};
    });
    if (!sameWindow() || Number(w.activeTab.id()) !== active ||
        ids(w).join(',') !== tabs.map(tab => tab.tabId).join(',')) return changed;
    return {windowId, tabs};
  }
  if (!sameWindow() || w.minimized()) return changed;
  let target = tabId;
  const before = new Set(action === 'open' ? ids(w) : []);
  const additions = () => ids(w).filter(id => !before.has(id));
  // A single new ID is useful for reconciliation. Only an exact URL match allows handoff.
  const stop = error => {
    if (action !== 'open' || !target || !sameWindow()) return {error};
    const added = additions();
    if (!added.length) return {error:'new_tab_unconfirmed'};
    if (added.length !== 1 || added[0] !== target) return {error:'ambiguous_tab'};
    if (Number(exactTab(target).id()) !== target) return {error:'new_tab_unconfirmed'};
    if (exactTab(target).url() !== url) error = 'new_tab_url_changed';
    return {error,observedTab:{windowId,tabId:target}};
  };
  if (action === 'open') {
    w.tabs.push(chrome.Tab({url}));
    for (let n = 0; n < 30; n++) {
      if (!sameWindow() || w.minimized()) return stop('chrome_window_changed');
      const added = additions();
      if (added.length > 1 || (target && added.length && added[0] !== target)) return {error:'ambiguous_tab'};
      if (added.length === 1) {
        target = added[0];
        if (sameTab(target)) break;
      }
      delay(0.1);
    }
    if (!target) return {error:'new_tab_unconfirmed'};
  } else if (action !== 'focus') return {error:'invalid_action'};
  if (!sameTab(target)) return stop('tab_or_url_changed');
  const index = ids(w).indexOf(target);
  if (index < 0 || !sameTab(target) || w.minimized()) return stop('chrome_window_changed');
  if (Number(w.activeTab.id()) !== target) w.activeTabIndex = index + 1;
  const selected = () => sameTab(target) && !w.minimized() && Number(w.activeTab.id()) === target;
  if (!selected()) return stop('chrome_window_changed');
  if (topId() !== windowId) w.index = 1;
  chrome.activate();
  for (let n = 0; n < 20; n++) {
    if (!selected()) return stop('chrome_window_changed');
    if (chrome.frontmost() && topId() === windowId && Number(chrome.windows[0].activeTab.id()) === target) {
      if (action === 'open' && additions().length !== 1) return {error:'ambiguous_tab'};
      if (!selected()) return stop('chrome_window_changed');
      return {windowId, tabId:target, front:true, opened:action === 'open'};
    }
    delay(0.1);
  }
  return stop('focus_unconfirmed');
}
