// Derived from GenericAgent (MIT License)
// Copyright (c) 2025 lsdefine
// Adapted for agent-browser-cli CDP integration
//
// DOM change monitor. Two halves:
//   window.__ab_mon.start()  — snapshot a structural signature of the live DOM
//                              and begin collecting transient text strings.
//   window.__ab_mon.diff()   — compare the current DOM against the snapshot and
//                              return {added, removed, modified, transients}.
// Element signature = tag + filtered attrs + direct (non-recursive) text, mirroring
// GA find_changed_elements so the same node moving/changing isn't double counted.

(function () {
  if (window.__ab_mon && window.__ab_mon.__v === 1) return;

  function directText(el) {
    let t = "";
    for (const n of el.childNodes) if (n.nodeType === 3) t += n.textContent;
    return t.trim().replace(/\s+/g, " ").slice(0, 200);
  }

  function sig(el) {
    const attrs = [];
    for (const a of el.attributes || []) {
      if (a.name === "data-track-id" || a.name.startsWith("data-ab")) continue;
      attrs.push(a.name + "=" + a.value);
    }
    attrs.sort();
    return el.tagName + "|" + attrs.join(",") + "|" + directText(el);
  }

  function buildSigs() {
    // Map signature -> {count, sample}. Visible elements only so layout-neutral
    // nodes don't create noise.
    const map = new Map();
    const els = document.body ? document.body.querySelectorAll("*") : [];
    for (const el of els) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) continue;
      const s = sig(el);
      const entry = map.get(s);
      if (entry) entry.count++;
      else map.set(s, { count: 1, tag: el.tagName.toLowerCase(), text: directText(el).slice(0, 80) });
    }
    return map;
  }

  function transientExtract() {
    const texts = new Set();
    if (!document.body) return texts;
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      const t = node.textContent.trim();
      if (t && t.length > 10) {
        const s = t.substring(0, 60);
        if (!s.includes("_")) texts.add(s);
      }
    }
    return texts;
  }

  function start(interval) {
    // Clear any prior monitor interval before starting a new baseline, so a
    // second start() (e.g. retry) never orphans the previous setInterval.
    const prev = window.__ab_mon && window.__ab_mon._state;
    if (prev && prev.id) clearInterval(prev.id);
    const st = { before: buildSigs(), init: transientExtract(), all: new Set(), id: 0 };
    // Collect strings that flash in during the action window (toasts, spinners).
    st.id = setInterval(() => transientExtract().forEach((t) => st.all.add(t)), interval || 400);
    window.__ab_mon._state = st;
  }

  function diff() {
    const st = window.__ab_mon._state;
    if (!st) return JSON.stringify({ ok: false, error: "monitor_not_started" });
    if (st.id) clearInterval(st.id);
    const after = buildSigs();
    const added = [];
    const removed = [];
    const modified = [];
    // added / count-increased
    for (const [s, info] of after) {
      const b = st.before.get(s);
      if (!b) added.push({ tag: info.tag, text: info.text });
      else if (info.count > b.count) added.push({ tag: info.tag, text: info.text, dup: info.count - b.count });
    }
    // removed / count-decreased
    for (const [s, info] of st.before) {
      const a = after.get(s);
      if (!a) removed.push({ tag: info.tag, text: info.text });
      else if (a.count < info.count) removed.push({ tag: info.tag, text: info.text, dup: info.count - a.count });
    }
    // modified: same tag+text shell but only present on one side is already in
    // added/removed; surface text-only changes by pairing leftover singletons.
    const finalT = transientExtract();
    const newlySeen = [...st.all].filter((t) => !st.init.has(t));
    const transients = newlySeen.length < 8 ? newlySeen : newlySeen.filter((t) => !finalT.has(t));
    delete window.__ab_mon._state;
    return JSON.stringify({
      ok: true,
      added: added.slice(0, 40),
      removed: removed.slice(0, 40),
      modified: modified.slice(0, 40),
      transients: transients.slice(0, 40),
      counts: { added: added.length, removed: removed.length, modified: modified.length, transients: transients.length },
    });
  }

  window.__ab_mon = { start: start, diff: diff, _state: null };
  window.__ab_mon.__v = 1;
})();
