// Derived from GenericAgent (MIT License)
// Copyright (c) 2025 lsdefine
// Adapted for agent-browser-cli CDP integration
//
// Exposes window.__ab_simphtml(opts) returning a JSON string:
//   { ok, url, title, refs: [...], html, counts }
// refs each carry { id, tag, text, href, rect, currentValue, checked,
//                   selectedOption, occluded, cssSelector } so `do` can
// locate the element by cssSelector (not a fragile DOM-order index).
//
// Self-contained and idempotent: re-evaluating redefines the function
// harmlessly, which keeps it navigation-safe under stateless CDP eval.

(function () {
  if (window.__ab_simphtml && window.__ab_simphtml.__v === 3) return;

  // ---- optHTML: GA's token-optimized simplified-DOM builder --------------
  function optHTML(text_only) {
    function createEnhancedDOMCopy() {
      const nodeInfo = new WeakMap();
      const ignoreTags = ['SCRIPT', 'STYLE', 'NOSCRIPT', 'META', 'LINK', 'COLGROUP', 'COL', 'TEMPLATE', 'PARAM', 'SOURCE'];
      const ignoreIds = ['ljq-ind'];
      function cloneNode(sourceNode, keep) {
        if (sourceNode.nodeType === 8 ||
            (sourceNode.nodeType === 1 && (
              ignoreTags.includes(sourceNode.tagName) ||
              (sourceNode.id && ignoreIds.includes(sourceNode.id))))) {
          return null;
        }
        if (sourceNode.nodeType === 3) return sourceNode.cloneNode(false);
        const clone = sourceNode.cloneNode(false);
        if (sourceNode.tagName === 'INPUT' && ['password', 'hidden'].includes(sourceNode.type)) {
          clone.removeAttribute('value');
        } else if ((sourceNode.tagName === 'INPUT' || sourceNode.tagName === 'TEXTAREA') && sourceNode.value) {
          clone.setAttribute('value', sourceNode.value);
        }
        if (sourceNode.tagName === 'INPUT' && (sourceNode.type === 'radio' || sourceNode.type === 'checkbox') && sourceNode.checked) clone.setAttribute('checked', '');
        else if (sourceNode.tagName === 'SELECT' && sourceNode.value) clone.setAttribute('data-selected', sourceNode.value);

        const isDropdown = (sourceNode.classList && sourceNode.classList.contains('dropdown-menu')) ||
          /dropdown|menu/i.test(sourceNode.className) || sourceNode.getAttribute('role') === 'menu';
        const _ddItems = isDropdown ? sourceNode.querySelectorAll('a, button, [role="menuitem"], li').length : 0;
        const isSmallDropdown = _ddItems > 0 && _ddItems <= 7 && sourceNode.textContent.length < 500;

        const childNodes = [];
        for (const child of sourceNode.childNodes) {
          const childClone = cloneNode(child, keep || isSmallDropdown);
          if (childClone) childNodes.push(childClone);
        }
        if (sourceNode.tagName === 'IFRAME') {
          try {
            const iDoc = sourceNode.contentDocument || (sourceNode.contentWindow && sourceNode.contentWindow.document);
            if (iDoc && iDoc.body && iDoc.body.children.length > 0) {
              const wrapper = document.createElement('div');
              wrapper.setAttribute('data-iframe-content', sourceNode.src || '');
              for (const ch of iDoc.body.childNodes) {
                const c = cloneNode(ch, keep);
                if (c) wrapper.appendChild(c);
              }
              if (wrapper.childNodes.length) childNodes.push(wrapper);
            }
          } catch (e) { /* cross-origin iframe */ }
        }
        if (sourceNode.shadowRoot) {
          for (const shadowChild of sourceNode.shadowRoot.childNodes) {
            const shadowClone = cloneNode(shadowChild, keep);
            if (shadowClone) childNodes.push(shadowClone);
          }
        }

        const rect = sourceNode.getBoundingClientRect();
        const style = window.getComputedStyle(sourceNode);
        const area = (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) <= 0) ? 0 : rect.width * rect.height;
        const isVisible = (rect.width > 1 && rect.height > 1 &&
          style.display !== 'none' && style.visibility !== 'hidden' &&
          parseFloat(style.opacity) > 0 &&
          Math.abs(rect.left) < 5000 && Math.abs(rect.top) < 5000) || isSmallDropdown;
        const zIndex = style.position !== 'static' ? (parseInt(style.zIndex) || 0) : 0;

        let info = {
          rect, area, isVisible, isSmallDropdown, zIndex,
          style: { display: style.display, visibility: style.visibility, opacity: style.opacity, position: style.position }
        };

        const nonTextChildren = childNodes.filter(child => child.nodeType !== 3);
        const hasValidChildren = nonTextChildren.length > 0;

        if (hasValidChildren) {
          const childrenInfos = nonTextChildren.map(c => nodeInfo.get(c)).filter(i => i && i.rect && i.rect.width > 0 && i.rect.height > 0);
          const bgAlpha = (() => {
            const c = style.backgroundColor;
            if (!c || c === 'transparent') return 0;
            const m = c.match(/rgba?\([^)]+,\s*([\d.]+)\)/);
            return m ? parseFloat(m[1]) : 1;
          })();
          const hasVisualBg = bgAlpha > 0.1 || style.backgroundImage !== 'none' || (style.backdropFilter && style.backdropFilter !== 'none') || style.boxShadow !== 'none';
          if (!hasVisualBg && childrenInfos.length > 0) {
            const flowChildren = childrenInfos.filter(cInfo => cInfo.style && cInfo.style.position !== 'fixed' && cInfo.style.position !== 'absolute');
            if (flowChildren.length > 0) {
              let minL = Infinity, minT = Infinity, maxR = -Infinity, maxB = -Infinity;
              for (const cInfo of flowChildren) {
                minL = Math.min(minL, cInfo.rect.left); minT = Math.min(minT, cInfo.rect.top);
                maxR = Math.max(maxR, cInfo.rect.right); maxB = Math.max(maxB, cInfo.rect.bottom);
              }
              info.rect = { left: minL, top: minT, right: maxR, bottom: maxB, width: maxR - minL, height: maxB - minT };
              info.area = info.rect.width * info.rect.height;
            } else {
              const maxC = childrenInfos.filter(i => i.isVisible).sort((a, b) => b.area - a.area)[0];
              if (maxC && maxC.area > 10000 && (!isVisible || maxC.area > info.area * 5)) info = maxC;
            }
          }
        }

        if (sourceNode.nodeType === 1 && sourceNode.tagName === 'DIV') {
          if (!hasValidChildren && !sourceNode.textContent.trim()) return null;
        }
        if (sourceNode.getAttribute && sourceNode.getAttribute('aria-hidden') === 'true' && !info.isVisible) return null;
        nodeInfo.set(clone, info);
        if (info.isVisible || hasValidChildren || keep) {
          childNodes.forEach(child => clone.appendChild(child));
          return clone;
        }
        return null;
      }
      return { domCopy: cloneNode(document.body, false), getNodeInfo: node => nodeInfo.get(node) };
    }
    // PLACEHOLDER_OPTHTML_BODY
    const { domCopy, getNodeInfo } = createEnhancedDOMCopy();
    if (!domCopy) return '';
    if (text_only) {
      const blocks = new Set(['DIV', 'P', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'LI', 'TR', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER', 'NAV', 'BLOCKQUOTE', 'PRE', 'HR', 'BR', 'DT', 'DD', 'FIGCAPTION', 'DETAILS', 'SUMMARY']);
      domCopy.querySelectorAll('*').forEach(el => { if (blocks.has(el.tagName)) el.insertAdjacentText('beforebegin', '\n'); });
      domCopy.querySelectorAll('input:not([type=hidden]),textarea,select').forEach(el => {
        const p = [el.tagName, el.id && '#' + el.id, el.getAttribute('name') && 'name=' + el.getAttribute('name'), el.tagName === 'INPUT' && 'type=' + (el.getAttribute('type') || 'text'), el.getAttribute('placeholder') && '"' + el.getAttribute('placeholder') + '"', el.disabled && 'disabled', el.tagName === 'SELECT' && el.getAttribute('data-selected') && '="' + el.getAttribute('data-selected') + '"'].filter(Boolean).join(' ');
        el.insertAdjacentText('beforebegin', '\n[' + p + ']\n');
      });
      domCopy.querySelectorAll('button[disabled]').forEach(el => el.insertAdjacentText('beforebegin', '[DISABLED] '));
      return domCopy.textContent;
    }
    const viewportArea = window.innerWidth * window.innerHeight;

    function hasOverlap(items) {
      return items.some((a, i) => items.slice(i + 1).some(b => {
        const r1 = a.rect, r2 = b.rect;
        if (!r1.width || !r2.width || !r1.height || !r2.height) return false;
        const epsilon = 1;
        const x1 = r1.x !== undefined ? r1.x : r1.left, y1 = r1.y !== undefined ? r1.y : r1.top;
        const x2 = r2.x !== undefined ? r2.x : r2.left, y2 = r2.y !== undefined ? r2.y : r2.top;
        return !(x1 + r1.width <= x2 + epsilon || x1 >= x2 + r2.width - epsilon || y1 + r1.height <= y2 + epsilon || y1 >= y2 + r2.height - epsilon);
      }));
    }
    function containsButton(container) {
      if (container.querySelector('button, input[type="button"], input[type="submit"], [role="button"]')) return true;
      return container.querySelector('[class*="-btn"], [class*="-button"], .button, .btn, [class*="btn-"]') !== null;
    }
    function handlePartitionContainer(childrenInfo, pathType) {
      childrenInfo.sort((a, b) => b.area - a.area);
      const totalArea = childrenInfo.reduce((s, item) => s + item.area, 0);
      const hasMainElement = childrenInfo.length >= 1 && (childrenInfo[0].area / totalArea > 0.5) &&
        (childrenInfo.length === 1 || childrenInfo[0].area > childrenInfo[1].area * 2);
      if (hasMainElement) {
        childrenInfo[0].node.dataset.mark = 'K:main';
        for (let i = 1; i < childrenInfo.length; i++) {
          const child = childrenInfo[i];
          const className = (child.node.getAttribute('class') || '').toLowerCase();
          let isSecondary = containsButton(child.node);
          if (className.includes('nav')) isSecondary = true;
          if (className.includes('breadcrumbs')) isSecondary = true;
          if (className.includes('header') && className.includes('table')) isSecondary = true;
          if (child.node.innerHTML.trim().replace(/\s+/g, '').length < 500) isSecondary = true;
          if (child.node.textContent.trim().length > 200) isSecondary = true;
          if (child.style.visibility === 'hidden') isSecondary = false;
          child.node.dataset.mark = isSecondary ? 'K:secondary' : 'K:nonEssential';
        }
      }
      // relaxed: list truncation in Python handles token budget for non-main partitions
    }
    function handleOverlayContainer(childrenInfo, pathType) {
      const _efp = document.elementFromPoint(window.innerWidth / 2, window.innerHeight / 2);
      if (_efp) { let _el = _efp; while (_el) { const _h = childrenInfo.find(c => c.node.id && c.node.id === _el.id); if (_h) { _h.zIndex = 9999; break; } _el = _el.parentElement; } }
      const sorted = [...childrenInfo].sort((a, b) => b.zIndex - a.zIndex);
      if (sorted.length === 0) return;
      const top = sorted[0], rect = top.rect, topNode = top.node;
      const isComplex = top.node.querySelectorAll('input, select, textarea, button, a, [role="button"]').length >= 1;
      const textLength = (topNode.textContent ? topNode.textContent.trim() : '').length;
      const hasLinks = topNode.querySelectorAll('a').length > 0;
      const isMostlyText = textLength > 7 && !hasLinks;
      const centerDiff = Math.abs((rect.left + rect.width / 2) - window.innerWidth / 2) / window.innerWidth;
      const minDimensionRatio = Math.min(rect.width / window.innerWidth, rect.height / window.innerHeight);
      const maxDimensionRatio = Math.max(rect.width / window.innerWidth, rect.height / window.innerHeight);
      const isNearTop = rect.top < 50;
      const isDialog = (top.node.querySelector('iframe') || top.node.querySelector('button') || top.node.querySelector('input')) && centerDiff < 0.3;
      if (isComplex && centerDiff < 0.2 && ((minDimensionRatio > 0.2 && rect.width / window.innerWidth < 0.98) || minDimensionRatio > 0.95)) {
        top.node.dataset.mark = 'K:mainInteractive';
        sorted.slice(1).forEach(e => { e.node.dataset.mark = ((parseInt(e.zIndex) || 0) <= (parseInt(sorted[0].zIndex) || 0)) ? 'R:covered' : 'K:noncovered'; });
      } else {
        if (isComplex && isNearTop && maxDimensionRatio > 0.4 && top.isVisible) topNode.dataset.mark = 'K:topBar';
        else if (isMostlyText || isComplex || isDialog) topNode.dataset.mark = 'K:messageContent';
        else topNode.dataset.mark = 'R:floatingAd';
        const rest = sorted.slice(1);
        if (rest.length) (!hasOverlap(rest) ? handlePartitionContainer(rest, pathType) : handleOverlayContainer(rest, pathType));
      }
    }
    function analyzeNode(node, pPathType) {
      if (node.nodeType !== 1 || !node.children.length) { if (node.nodeType === 1) node.dataset.mark = 'K:leaf'; return; }
      const pathType = (node.dataset.mark === 'K:secondary') ? 'second' : (pPathType || 'main');
      const nodeInfoData = getNodeInfo(node);
      if (!nodeInfoData || !nodeInfoData.rect) return;
      const rectn = nodeInfoData.rect;
      if (rectn.width < window.innerWidth * 0.8 && rectn.height < window.innerHeight * 0.8) return node;
      if (node.tagName === 'TABLE') return;
      const children = Array.from(node.children);
      if (children.length === 1) { node.dataset.mark = 'K:container'; return analyzeNode(children[0], pathType); }
      if (children.length > 10) return;
      const childrenInfo = children.map(child => {
        const info = getNodeInfo(child) || { rect: {}, style: {} };
        return { node: child, rect: info.rect, style: info.style, area: info.area, zIndex: (info.zIndex || 0), isVisible: info.isVisible };
      });
      childrenInfo.sort((a, b) => b.area - a.area);
      const isOverlay = hasOverlap(childrenInfo);
      node.dataset.mark = isOverlay ? 'K:overlayParent' : 'K:partitionParent';
      if (isOverlay) handleOverlayContainer(childrenInfo, pathType); else handlePartitionContainer(childrenInfo, pathType);
      for (const child of children) if (!child.dataset.mark || child.dataset.mark[0] !== 'R') analyzeNode(child, pathType);
    }

    const _fc = [...domCopy.querySelectorAll('*')].filter(el => {
      if (el.parentNode === domCopy) return false;
      const info = getNodeInfo(el);
      if (!info || !info.rect || info.style.position !== 'fixed') return false;
      const r = info.rect, cover = (r.width * r.height) / viewportArea;
      const cd = Math.abs((r.left + r.width / 2) - window.innerWidth / 2) / window.innerWidth;
      return cover > 0.15 && cover < 1.0 && cd < 0.3 && el.querySelector('button, input, a, [role="button"], iframe');
    }).filter((el, _, arr) => !arr.some(o => o !== el && o.contains(el)))
      .sort((a, b) => (getNodeInfo(b).rect.width * getNodeInfo(b).rect.height) - (getNodeInfo(a).rect.width * getNodeInfo(a).rect.height))
      .slice(0, 2);
    _fc.forEach(el => { el.parentNode.removeChild(el); domCopy.appendChild(el); });
    analyzeNode(domCopy, 'main');
    domCopy.querySelectorAll('[data-mark^="R:"]').forEach(el => el.parentNode && el.parentNode.removeChild(el));
    let root = domCopy;
    while (root.children.length === 1) root = root.children[0];
    for (let ii = 0; ii < 3; ii++) root.querySelectorAll('div').forEach(div => (!div.textContent.trim() && div.children.length === 0) && div.remove());
    root.querySelectorAll('[data-mark]').forEach(e => e.removeAttribute('data-mark'));
    root.removeAttribute('data-mark');
    root.querySelectorAll('iframe').forEach(f => {
      if (f.children.length) {
        const d = document.createElement('div');
        for (const a of f.attributes) d.setAttribute(a.name, a.value);
        d.setAttribute('data-tag', 'iframe');
        while (f.firstChild) d.appendChild(f.firstChild);
        f.parentNode.replaceChild(d, f);
      }
    });
    return root.outerHTML;
  }

  // ---- collectRefs: interactive-element refs with cssSelector targeting ---
  const INTERACTIVE_SEL = 'a[href],button,input,textarea,select,[role=button],[role=link],[role=menuitem],[role=tab],[role=checkbox],[role=radio],[onclick],[tabindex]';

  function isVisibleEl(e) {
    const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity) > 0 && r.width > 0 && r.height > 0;
  }

  function cssSelectorFor(e) {
    // Stable-ish path: prefer #id; else build a short tag.class:nth-of-type chain
    // up to <body> so `do` can re-find this exact element without DOM-order idx.
    if (e.id && /^[A-Za-z][\w-]*$/.test(e.id) && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) {
      return '#' + CSS.escape(e.id);
    }
    const parts = [];
    let node = e;
    while (node && node.nodeType === 1 && node.tagName !== 'BODY' && node.tagName !== 'HTML') {
      let part = node.tagName.toLowerCase();
      const cls = String(node.className || '').split(/\s+/).filter(c => c && /^[A-Za-z][\w-]*$/.test(c)).slice(0, 2);
      if (cls.length) part += '.' + cls.map(c => CSS.escape(c)).join('.');
      const parent = node.parentElement;
      if (parent) {
        const sameType = Array.from(parent.children).filter(c => c.tagName === node.tagName);
        if (sameType.length > 1) part += ':nth-of-type(' + (sameType.indexOf(node) + 1) + ')';
      }
      parts.unshift(part);
      if (node.id && /^[A-Za-z][\w-]*$/.test(node.id)) { parts[0] = '#' + CSS.escape(node.id) + (parts[0].includes('.') ? parts[0].slice(parts[0].indexOf('.')) : ''); break; }
      node = parent;
    }
    const sel = parts.join(' > ');
    // Only return the selector if it resolves to EXACTLY this element. Otherwise
    // `do`'s document.querySelector(css) would act on a wrong first match; return
    // '' so the ref carries no selector and `do` uses the reliable idx fallback.
    try {
      if (sel && document.querySelectorAll(sel).length === 1 && document.querySelector(sel) === e) return sel;
    } catch (err) { /* invalid selector */ }
    return '';
  }

  function isOccluded(e, r) {
    // Element is occluded if the topmost element at its center is neither it
    // nor a descendant (something is painted over it).
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) return false; // offscreen, not occluded
    let topEl;
    try { topEl = document.elementFromPoint(cx, cy); } catch (err) { return false; }
    if (!topEl) return false;
    return !(e === topEl || e.contains(topEl) || topEl.contains(e));
  }

  function collectRefs(limit) {
    const nodes = [];
    for (const el of document.querySelectorAll(INTERACTIVE_SEL)) {
      if (isVisibleEl(el)) nodes.push(el);
      if (nodes.length >= limit) break;
    }
    return nodes.map((e, i) => {
      const r = e.getBoundingClientRect();
      const tag = e.tagName.toLowerCase();
      const sensitive = tag === 'input' && ['password', 'hidden'].includes(e.type);
      const ref = {
        ref: '@e' + (i + 1),
        id: e.id || null,
        tag: tag,
        text: (e.innerText || (!sensitive && e.value) || e.getAttribute('aria-label') || e.getAttribute('title') || e.getAttribute('placeholder') || '').trim().replace(/\s+/g, ' ').slice(0, 160),
        href: e.href || null,
        name: e.getAttribute('name') || null,
        type: e.getAttribute('type') || null,
        rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
        currentValue: !sensitive && ('value' in e) ? (e.value != null ? String(e.value).slice(0, 200) : '') : null,
        checked: (e.type === 'checkbox' || e.type === 'radio') ? !!e.checked : null,
        selectedOption: tag === 'select' ? (e.options && e.selectedIndex >= 0 ? (e.options[e.selectedIndex].textContent || '').trim().slice(0, 120) : '') : null,
        occluded: isOccluded(e, r),
        cssSelector: cssSelectorFor(e)
      };
      return ref;
    });
  }

  function run(opts) {
    opts = opts || {};
    if (!document.body) return JSON.stringify({ ok: false, error: 'no_body', refs: [], html: '', url: location.href, title: document.title });
    let html = '';
    let text = '';
    let htmlError = null;
    let refsError = null;
    try {
      if (!opts.refs_only) {
        if (opts.text_only) text = optHTML(true);
        else html = optHTML(false);
      }
    } catch (err) {
      // Surface the error instead of silently returning empty html — the Python
      // layer can then tell a crash apart from a genuinely empty simplification.
      htmlError = String(err && err.message || err);
    }
    let refs = [];
    try { refs = collectRefs(opts.limit || 200); } catch (err) { refsError = String(err && err.message || err); }
    return JSON.stringify({
      ok: true,
      url: location.href,
      title: document.title,
      readyState: document.readyState,
      refs: refs,
      html: html,
      text: text,
      htmlError: htmlError,
      refsError: refsError,
      counts: { refs: refs.length, htmlLength: html.length, textLength: text.length }
    });
  }

  window.__ab_simphtml = run;
  window.__ab_simphtml.__v = 3;
})();
