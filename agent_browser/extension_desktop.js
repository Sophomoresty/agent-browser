// Run in the agent's native desktop session. No shell, browser debugging or page JS.
// const next = agentBrowserInstaller(await cua.getApp(plan.app), plan); // plan = data.desktop
// Bind once. Do not run setup again while this picker is open. After ready, recheck the
// planned Chrome window, tab and extension directory before a separate next("submit").
// On focus_chrome, bring back ONLY this Chrome window and tab. Stop on unexpected state.
// A submission is never a verified connection. Check the window again with br.
function agentBrowserInstaller(app, plan) {
  const {app: bundle, windowId, tabId, extension: dir, extensionId} = plan;
  if (bundle !== 'com.google.Chrome' || ![windowId, tabId].every(n => Number.isSafeInteger(n) && n > 0) ||
      extensionId !== 'pmdoflapdkcfhfpaplfhldlkjlboialj' || typeof dir !== 'string' ||
      !dir.startsWith('/') || !dir.endsWith('/extension') || /[\x00-\x1f]|\/(?:\.{1,2})?\//.test(dir))
    throw Error('unverified_desktop_plan');
  const read = () => app.getAXState({emit:false, disableDiffing:true});
  const index = line => Number(line.trim().match(/^(\d+) /)[1]);
  const once = new Set();
  let page, picker = false, armed = false, end, busy = false;
  const report = stage => ({stage, windowId, tabId});
  const stop = reason => report(end = reason);

  return async function next(command = 'next') {
    if (end) return report(end);
    if (busy) return report('in_progress');
    busy = true;
    try {
      const before = await read();
      const act = async (stage, action) => {
        if (once.has(stage)) return stop('inspect_before_retry');
        once.add(stage);
        await action();
        // Native panels sometimes publish the previous AX tree briefly after a click.
        // Resample only unchanged snapshots. Never repeat the action or reuse an index.
        for (let i=0; i<3; i++) {
          if (await read() !== before) break;
        }
        return report(stage);
      };
      const lines = before.split('\n').filter(x => /^\s*\d+ /.test(x));
      const one = test => {
        const matches = lines.filter(test);
        return matches.length === 1 ? matches[0] : undefined;
      };
      const head = lines[0] || '';
      const submit = command === 'submit';
      if (submit !== armed || (!submit && command !== 'next')) return stop('unexpected_step');

      if (!picker) {
        if (!/^0 (标准窗口|standard window|window) .*Google Chrome.*, URL: chrome:\/\/extensions\/(?:, Secondary Actions: [^,]+)?$/i.test(head) ||
            (page && head !== page)) return stop('chrome_window_changed');
        page = head;
        const document = one(x => /(?:HTML 内容|HTML content|web area).*URL: chrome:\/\/extensions\/$/i.test(x));
        if (!document) return report('focus_chrome');
        const indent = x => x.length - x.trimStart().length;
        const content = lines.slice(lines.indexOf(document)+1);
        const boundary = content.findIndex(x => indent(x) <= indent(document));
        if (boundary !== -1) content.length = boundary;
        if (!content.length) return report('focus_chrome');
        if (lines.some(x => /(?:搜索扩展程序|Search extensions), Value: \S|相符的搜索结果/i.test(x)))
          return stop('extension_filter_active');
        if (content.some(x => x.includes(extensionId) || /\bAgent Browser\b/.test(x)))
          return stop('already_present');
        const dev = one(x => / (切换|switch|checkbox) (开发者模式|Developer mode), Value: (on|off|0|1)$/i.test(x));
        if (!dev) return stop('developer_control_unconfirmed');
        if (/(off|0)$/i.test(dev)) return await act('developer_mode', () => app.click(index(dev)));
        const load = one(x => / (按钮|button) (加载未打包的扩展程序|加载已解压的扩展程序|Load unpacked)$/i.test(x));
        if (!load) return report('focus_chrome');
        picker = true;
        return await act('open_picker', () => app.click(index(load)));
      }

      if (head.includes('ID: GoToWindow') && once.has('go_to_folder') && !submit) {
        const field = one(x => x.includes('ID: PathTextField') && x.includes('settable'));
        if (!field) return stop('path_field_unconfirmed');
        if (![dir, dir+'/'].some(p => field.endsWith('Value: '+p+', ID: PathTextField')))
          return await act('enter_path', () => app.setValue(index(field), dir));
        return await act('resolve_path', () => app.pressKey('Return'));
      }
      if (!head.includes('ID: open-panel') ||
          !one(x => / (文本|text|static text) (选择扩展程序目录|Select extension directory|Select the extension directory)[.。]?$/i.test(x)))
        return stop('extension_picker_unconfirmed');
      const folder = path => one(x => {
        const match = x.match(/ URL: (file:\/\/.*?), Value: /);
        return match && decodeURIComponent(match[1]) === 'file://'+path;
      });
      const entry = folder(dir+'/');
      if (!entry || !entry.includes('(selected,')) {
        if (submit) return stop('selection_changed');
        if (entry) return await act('select_folder', () => app.click(index(entry)));
        if (folder(dir+'/manifest.json')) return await act('parent_folder', () => app.pressKey('super+Up'));
        return await act('go_to_folder', () => app.pressKey('super+shift+g'));
      }
      if (!one(x => x.includes('(selected,') && x.includes(' URL: file://')))
        return stop('ambiguous_selection');
      const ok = one(x => / (按钮|button) (选择|选取|Select|Choose|Open), ID: OKButton$/i.test(x));
      if (!ok) return report('focus_chrome');
      if (!submit) {
        armed = true;
        return {...report('ready'), extension:dir};
      }
      // A missing acknowledgement must not cause a second install.
      end = 'verify_connection';
      await app.click(index(ok));
      await read();
      return report(end);
    } catch {
      return stop(end || 'inspect_before_retry');
    } finally {
      busy = false;
    }
  };
}
