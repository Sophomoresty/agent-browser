from __future__ import annotations

def instrumentation_script() -> str:
    return r"""
(() => {
  if (window.__agentBrowserInstrumentation?.installed) {
    return {status:'already_installed', seq: window.__agentBrowserInstrumentation.seq || 0};
  }
  const state = window.__agentBrowserInstrumentation = {
    installed: true,
    seq: 0,
    network: [],
    console: [],
    errors: [],
    trace: [],
    traceRecording: false,
    routes: []
  };
  const cap = (arr, max) => { while (arr.length > max) arr.shift(); };
  const nextSeq = () => ++state.seq;
  const bodyPreview = async (resp) => {
    try {
      const clone = resp.clone();
      const text = await clone.text();
      return text.length > 200000 ? text.slice(0, 200000) : text;
    } catch (e) { return undefined; }
  };
  const origFetch = window.fetch;
  window.fetch = async function(input, init) {
    const url = String(input && input.url || input);
    const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    const route = state.routes.find(r => url.includes(r.pattern) || (r.glob && new RegExp('^' + r.glob.split('*').map(x => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('.*') + '$').test(url)));
    const started = Date.now();
    const item = {seq: nextSeq(), url, method, type:'fetch', timestamp: started, requestBody: init && init.body !== undefined ? String(init.body) : undefined};
    state.network.push(item); cap(state.network, 500);
    if (route && route.abort) {
      item.failed = true; item.failureReason = 'aborted by agent-browser route';
      throw new Error(item.failureReason);
    }
    if (route && route.body !== undefined) {
      item.status = route.status || 200; item.statusText = 'MOCK'; item.responseBody = route.body; item.mocked = true;
      return new Response(route.body, {status: route.status || 200, headers: route.headers || {'content-type':'application/json'}});
    }
    try {
      const resp = await origFetch.apply(this, arguments);
      item.status = resp.status;
      item.statusText = resp.statusText;
      item.responseHeaders = Object.fromEntries(resp.headers.entries());
      item.mimeType = resp.headers.get('content-type') || '';
      item.responseBody = await bodyPreview(resp);
      return resp;
    } catch (error) {
      item.failed = true; item.failureReason = String(error && error.message || error);
      throw error;
    }
  };
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url) {
    this.__agentBrowserMethod = String(method || 'GET').toUpperCase();
    this.__agentBrowserUrl = String(url || '');
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function(body) {
    const xhr = this;
    const item = {seq: nextSeq(), url: xhr.__agentBrowserUrl || '', method: xhr.__agentBrowserMethod || 'GET', type:'xhr', timestamp: Date.now(), requestBody: body !== undefined ? String(body) : undefined};
    state.network.push(item); cap(state.network, 500);
    xhr.addEventListener('loadend', () => {
      item.status = xhr.status; item.statusText = xhr.statusText || '';
      try { item.responseBody = String(xhr.responseText || '').slice(0, 200000); } catch (e) {}
      try { item.responseHeadersRaw = xhr.getAllResponseHeaders(); } catch (e) {}
    });
    xhr.addEventListener('error', () => { item.failed = true; item.failureReason = 'xhr error'; });
    return origSend.apply(this, arguments);
  };
  for (const level of ['log','info','warn','error','debug']) {
    const orig = console[level];
    console[level] = function(...args) {
      state.console.push({seq: nextSeq(), type: level, text: args.map(x => { try { return typeof x === 'string' ? x : JSON.stringify(x); } catch(e) { return String(x); } }).join(' '), timestamp: Date.now(), url: location.href});
      cap(state.console, 200);
      return orig.apply(this, args);
    };
  }
  window.addEventListener('error', (event) => {
    state.errors.push({seq: nextSeq(), message: event.message || 'error', filename: event.filename || '', lineNumber: event.lineno || 0, columnNumber: event.colno || 0, timestamp: Date.now(), url: location.href});
    cap(state.errors, 100);
  });
  window.addEventListener('unhandledrejection', (event) => {
    state.errors.push({seq: nextSeq(), message: String(event.reason && event.reason.message || event.reason || 'unhandledrejection'), timestamp: Date.now(), url: location.href});
    cap(state.errors, 100);
  });
  const cssPath = (el) => {
    if (!el || !el.nodeType || el.nodeType !== 1) return '';
    if (el.id) return '#' + CSS.escape(el.id);
    const parts = [];
    while (el && el.nodeType === 1 && parts.length < 5) {
      let part = el.tagName.toLowerCase();
      if (el.classList && el.classList.length) part += '.' + Array.from(el.classList).slice(0,2).map(CSS.escape).join('.');
      const parent = el.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter(x => x.tagName === el.tagName);
        if (siblings.length > 1) part += `:nth-of-type(${siblings.indexOf(el)+1})`;
      }
      parts.unshift(part); el = parent;
    }
    return parts.join(' > ');
  };
  const traceEvent = (type, event, extra = {}) => {
    if (!state.traceRecording) return;
    const el = event.target;
    state.trace.push({seq: nextSeq(), type, timestamp: Date.now(), url: location.href, tag: el?.tagName?.toLowerCase?.() || '', text: (el?.innerText || el?.value || '').slice(0, 200), selector: cssPath(el), ...extra});
    cap(state.trace, 500);
  };
  document.addEventListener('click', e => traceEvent('click', e), true);
  document.addEventListener('input', e => traceEvent('input', e, {value: String(e.target?.value || '').slice(0, 500)}), true);
  document.addEventListener('change', e => traceEvent('change', e, {value: String(e.target?.value || '').slice(0, 500)}), true);
  document.addEventListener('keydown', e => traceEvent('keydown', e, {key: e.key}), true);
  window.addEventListener('scroll', e => {
    if (!state.traceRecording) return;
    state.trace.push({seq: nextSeq(), type:'scroll', timestamp: Date.now(), url: location.href, x: scrollX, y: scrollY});
    cap(state.trace, 500);
  }, true);
  return {status:'installed', seq: state.seq};
})()
"""

def snapshot_script(interactive: bool = False, selector: str = "", max_items: int = 250) -> str:
    return f"""
(() => {{
  const root = {json.dumps(selector)} ? document.querySelector({json.dumps(selector)}) : document.body;
  if (!root) return JSON.stringify({{status:'error', error:'selector not found', selector:{json.dumps(selector)}}});
  const isVisible = (el) => {{
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style && style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
  }};
  const isInteractive = (el) => {{
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || '';
    return ['a','button','input','textarea','select','summary','option'].includes(tag) || ['button','link','checkbox','radio','textbox','combobox','menuitem'].includes(role) || el.onclick || el.tabIndex >= 0;
  }};
  const nameOf = (el) => (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('alt') || el.getAttribute('title') || el.getAttribute('placeholder') || '').replace(/\\s+/g, ' ').trim().slice(0, 180);
  const nodes = Array.from(root.querySelectorAll('a,button,input,textarea,select,summary,[role],[tabindex],label')).filter(isVisible);
  const filtered = {str(bool(interactive)).lower()} ? nodes.filter(isInteractive) : nodes;
  window.__agentBrowserRefMap = {{}};
  const refs = [];
  let idx = 1;
  for (const el of filtered.slice(0, {int(max_items)})) {{
    const ref = String(idx++);
    el.setAttribute('data-agent-browser-ref', ref);
    window.__agentBrowserRefMap[ref] = el;
    const rect = el.getBoundingClientRect();
    refs.push({{
      ref: '@' + ref,
      tag: el.tagName.toLowerCase(),
      role: el.getAttribute('role') || '',
      type: el.getAttribute('type') || '',
      text: nameOf(el),
      href: el.href || '',
      placeholder: el.getAttribute('placeholder') || '',
      value: ['input','textarea','select'].includes(el.tagName.toLowerCase()) ? String(el.value || '').slice(0, 160) : '',
      checked: !!el.checked,
      disabled: !!el.disabled,
      x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height)
    }});
  }}
  const lines = refs.map(r => `${{r.ref}} [${{r.tag}}${{r.type ? ' type=\"' + r.type + '\"' : ''}}] ${{JSON.stringify(r.text || r.placeholder || r.value || '')}}`);
  return JSON.stringify({{status:'success', title:document.title, url:location.href, count:refs.length, refs, snapshot: lines.join('\\n')}});
}})()
"""

def ref_action_script(action: str, ref: str, *, text: str = "", value: str = "", key: str = "", pixels: int = 500, direction: str = "down", attribute: str = "text") -> str:
    return f"""
(() => {{
  const ref = {json.dumps(normalize_ref(ref))};
  const getEl = () => (window.__agentBrowserRefMap && window.__agentBrowserRefMap[ref] && window.__agentBrowserRefMap[ref].isConnected ? window.__agentBrowserRefMap[ref] : document.querySelector(`[data-agent-browser-ref=\"${{CSS.escape(ref)}}\"]`));
  const action = {json.dumps(action)};
  const el = ref ? getEl() : null;
  const fire = (target, type) => target.dispatchEvent(new Event(type, {{bubbles:true, cancelable:true}}));
  if (['scroll','press','back','forward','refresh'].includes(action)) {{
    if (action === 'scroll') {{
      const map = {{down:[0,{int(pixels)}], up:[0,-{int(pixels)}], right:[{int(pixels)},0], left:[-{int(pixels)},0]}};
      const delta = map[{json.dumps(direction)}] || map.down;
      window.scrollBy(delta[0], delta[1]);
      return JSON.stringify({{status:'success', action, x:scrollX, y:scrollY}});
    }}
    if (action === 'press') {{
      const target = document.activeElement || document.body;
      const eventInit = {{key:{json.dumps(key)}, bubbles:true, cancelable:true}};
      target.dispatchEvent(new KeyboardEvent('keydown', eventInit));
      target.dispatchEvent(new KeyboardEvent('keyup', eventInit));
      return JSON.stringify({{status:'success', action, key:{json.dumps(key)}, activeTag: target.tagName}});
    }}
    if (action === 'back') {{ history.back(); return JSON.stringify({{status:'success', action}}); }}
    if (action === 'forward') {{ history.forward(); return JSON.stringify({{status:'success', action}}); }}
    if (action === 'refresh') {{ location.reload(); return JSON.stringify({{status:'success', action}}); }}
  }}
  if (!el) return JSON.stringify({{status:'error', error:'Ref not found', hint:'Run `agent-browser-cli snapshot -i` again after page changes.', ref:'@' + ref}});
  el.scrollIntoView({{block:'center', inline:'center'}});
  if (action === 'click') {{ el.click(); return JSON.stringify({{status:'success', action, ref:'@'+ref}}); }}
  if (action === 'hover') {{
    el.dispatchEvent(new MouseEvent('mouseover', {{bubbles:true}}));
    el.dispatchEvent(new MouseEvent('mouseenter', {{bubbles:true}}));
    return JSON.stringify({{status:'success', action, ref:'@'+ref}});
  }}
  if (action === 'fill') {{
    el.focus(); el.value = {json.dumps(text)}; fire(el, 'input'); fire(el, 'change');
    return JSON.stringify({{status:'success', action, ref:'@'+ref, value:el.value}});
  }}
  if (action === 'type') {{
    el.focus(); el.value = String(el.value || '') + {json.dumps(text)}; fire(el, 'input'); fire(el, 'change');
    return JSON.stringify({{status:'success', action, ref:'@'+ref, value:el.value}});
  }}
  if (action === 'select') {{
    el.value = {json.dumps(value)}; fire(el, 'input'); fire(el, 'change');
    return JSON.stringify({{status:'success', action, ref:'@'+ref, value:el.value}});
  }}
  if (action === 'check' || action === 'uncheck') {{
    el.checked = action === 'check'; fire(el, 'input'); fire(el, 'change');
    return JSON.stringify({{status:'success', action, ref:'@'+ref, checked:!!el.checked}});
  }}
  if (action === 'get') {{
    const attr = {json.dumps(attribute)};
    let result = '';
    if (attr === 'text') result = el.innerText || el.textContent || '';
    else if (attr === 'value') result = el.value || '';
    else if (attr === 'html') result = el.outerHTML || '';
    else result = el.getAttribute(attr) || '';
    return JSON.stringify({{status:'success', action, ref:'@'+ref, attribute:attr, value:result}});
  }}
  return JSON.stringify({{status:'error', error:'unknown action', action}});
}})()
"""

def cmd__serve(_: argparse.Namespace) -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    stop = False

    def _handle(_sig: int, _frame: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    srv = _load_server()
    srv.ensure_config_js()
    driver = srv.get_driver()
    payload = {
        "status": "running",
        "pid": os.getpid(),
        "host": getattr(driver, "host", DEFAULT_HOST),
        "ws_port": getattr(driver, "port", DEFAULT_WS_PORT),
        "http_port": getattr(driver, "port", DEFAULT_WS_PORT) + 1,
        "extension_path": str(srv.chrome_extension_dir()),
    }
    print(json.dumps(payload, ensure_ascii=False), flush=True)

    while not stop:
        time.sleep(1)

    try:
        PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    return 0

def cmd_start(args: argparse.Namespace) -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if _daemon_running():
        return emit({"status": "already_running", "pid": _read_pid(), "log_file": str(LOG_FILE)})

    with LOG_FILE.open("ab") as log:
        proc = subprocess.Popen(
            [PYTHON, SELF, "_serve"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
        )

    deadline = time.time() + args.timeout
    while time.time() < deadline:
        if _port_open(DEFAULT_HOST, DEFAULT_HTTP_PORT):
            PID_FILE.write_text(str(proc.pid), encoding="utf-8")
            return emit({"status": "started", "pid": proc.pid, "log_file": str(LOG_FILE)})
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    return fail("failed to start daemon", details={"pid": proc.pid, "log_file": str(LOG_FILE)})

def cmd_stop(_: argparse.Namespace) -> int:
    pid = _read_pid()
    if not pid or not _pid_alive(pid):
        PID_FILE.unlink(missing_ok=True)
        return emit({"status": "not_running"})

    os.kill(pid, signal.SIGTERM)
    deadline = time.time() + 5
    while time.time() < deadline:
        if not _pid_alive(pid):
            PID_FILE.unlink(missing_ok=True)
            return emit({"status": "stopped", "pid": pid})
        time.sleep(0.2)
    return fail("stop timeout", details={"pid": pid})

def cmd_restart(args: argparse.Namespace) -> int:
    cmd_stop(args)
    return cmd_start(args)

def _status_payload() -> dict[str, Any]:
    payload: dict[str, Any] = {
        "daemon_running": _daemon_running(),
        "pid": _read_pid(),
        "host": DEFAULT_HOST,
        "ws_port": DEFAULT_WS_PORT,
        "http_port": DEFAULT_HTTP_PORT,
        "ws_port_open": _port_open(DEFAULT_HOST, DEFAULT_WS_PORT),
        "http_port_open": _port_open(DEFAULT_HOST, DEFAULT_HTTP_PORT),
        "log_file": str(LOG_FILE),
        "source_repo": str(SOURCE_REPO),
        "entrypoint": SELF,
    }
    if payload["daemon_running"]:
        srv = _load_server()
        driver = quiet_call(srv.get_driver)
        tabs = quiet_call(driver.get_all_sessions)
        payload["tabs"] = tabs
        payload["connected_tabs"] = len(tabs)
        payload["default_session_id"] = quiet_call(driver.get_default_session_id)
        payload["extension_path"] = str(srv.chrome_extension_dir())
    return payload

def cmd_status(_: argparse.Namespace) -> int:
    return emit(_status_payload())

def ensure_started() -> None:
    if _daemon_running():
        return
    rc = cmd_start(argparse.Namespace(timeout=8.0))
    if rc != 0 or not _daemon_running():
        raise RuntimeError("failed to start agent-browser daemon")

def cmd_wait_tabs(args: argparse.Namespace) -> int:
    ensure_started()
    deadline = time.time() + args.timeout
    last = _status_payload()
    while time.time() < deadline:
        last = _status_payload()
        if int(last.get("connected_tabs", 0) or 0) >= args.min:
            return emit({"status": "ok", **last})
        time.sleep(args.interval)
    return fail("connected tab wait timeout", details={"min": args.min, "last_status": last})

def cmd_extension_path(args: argparse.Namespace) -> int:
    srv = _load_server()
    path = str(srv.chrome_extension_dir())
    payload = {"linux_path": path, "source_repo": str(SOURCE_REPO)}
    if args.windows:
        result = subprocess.run(["wslpath", "-w", path], capture_output=True, text=True, check=True)
        payload["windows_path"] = result.stdout.strip()
    return emit(payload)

def cmd_logs(args: argparse.Namespace) -> int:
    if not LOG_FILE.exists():
        return emit({"status": "missing", "log_file": str(LOG_FILE), "lines": []})
    lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    selected = lines[-args.tail :] if args.tail > 0 else lines
    return emit({"status": "ok", "log_file": str(LOG_FILE), "lines": selected})

def cmd_doctor(_: argparse.Namespace) -> int:
    ensure_started()
    srv = _load_server()
    driver = quiet_call(srv.get_driver)
    sessions = quiet_call(driver.get_all_sessions)
    return emit(
        {
            "daemon_running": _daemon_running(),
            "pid": _read_pid(),
            "entrypoint": SELF,
            "source_repo": str(SOURCE_REPO),
            "python": PYTHON,
            "mcp_source_root": str(MCP_SOURCE_ROOT),
            "extension_path": str(srv.chrome_extension_dir()),
            "connected_tabs": len(sessions),
            "tabs": sessions,
            "cli_platform": {
                "site_system": True,
                "site_dirs": site_dirs(),
                "community_site_cache_exists": COMMUNITY_SITES_DIR.exists(),
                "community_site_count": len(scan_sites_dir(COMMUNITY_SITES_DIR, "community")),
                "local_site_count": len(scan_sites_dir(LOCAL_SITES_DIR, "local")),
                "jq_available": bool(shutil.which("jq")),
                "mcp_enabled": False,
                "mcp_note": "MCP intentionally excluded; this CLI is the stable entrypoint.",
            },
            "next_steps": [
                "Run: agent-browser-cli extension-path --windows",
                "Load the unpacked extension in Windows Chrome.",
                "Keep a normal http/https page open; about:blank is not a usable session.",
                "Run: agent-browser-cli tabs",
                "For website-as-CLI: agent-browser-cli site update && agent-browser-cli site list",
            ],
        }
    )

def collect_self_tests() -> dict[str, Any]:
    tests: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="agent-browser-cli-selftest-") as tmp:
        root = Path(tmp) / "sites"
        adapter = root / "demo" / "echo.js"
        adapter.parent.mkdir(parents=True)
        adapter.write_text(
            """/* @meta
{
  "name": "demo/echo",
  "description": "Echo test",
  "domain": "example.com",
  "args": {"query": {"required": true, "description": "text"}},
  "readOnly": true,
  "example": "agent-browser-cli site demo/echo hello"
}
*/
async function(args) { return {echo: args.query}; }
""",
            encoding="utf-8",
        )
        meta = parse_site_meta(adapter, "local", root)
        tests.append({"name": "parse_site_meta", "passed": bool(meta and meta["name"] == "demo/echo" and meta["args"]["query"]["required"])})
        parsed_args = parse_site_args(meta or {}, ["hello"])
        tests.append({"name": "parse_site_args", "passed": parsed_args.get("query") == "hello"})
        parsed_eq = parse_site_args(meta or {}, ["--query=hello=world"])
        tests.append({"name": "parse_site_args_equals", "passed": parsed_eq.get("query") == "hello=world"})
        script = build_site_script(site_js_body(str(adapter)), parsed_args)
        tests.append({"name": "build_site_script", "passed": "demo" not in script and "JSON.stringify" in script and "hello" in script})
        validation = validate_site_adapter(meta)
        tests.append({"name": "validate_site_adapter", "passed": bool(validation.get("valid"))})
        for wrapper, expected in [
            ("module.exports = async function(args) { return args; }", "module.exports"),
            ("export default async function(args) { return args; }", "export default"),
            ("async (args) => args", "async arrow"),
        ]:
            try:
                wrapped_script = build_site_script(wrapper, {"query": "hello"})
                ok = "const __fn" in wrapped_script and expected not in wrapped_script
            except Exception:
                ok = False
            tests.append({"name": f"build_site_script_{expected.replace(' ', '_')}", "passed": ok})
        scaffold = adapter_template("demo/search", domain="example.com", description="Search demo", arg_specs=["query:true:Search query"])
        scaffold_path = root / "demo" / "search.js"
        scaffold_path.write_text(scaffold, encoding="utf-8")
        scaffold_meta = parse_site_meta(scaffold_path, "local", root)
        tests.append({"name": "adapter_scaffold_template", "passed": bool(scaffold_meta and scaffold_meta["name"] == "demo/search" and scaffold_meta["args"]["query"]["required"])})
        text_args_adapter = root / "wiki" / "summary.js"
        text_args_adapter.parent.mkdir(parents=True, exist_ok=True)
        text_args_adapter.write_text(
            """/* @meta
{
  "name": "wiki/summary",
  "description": "Text arg form",
  "domain": "example.com",
  "args": {"title": "Page title"},
  "readOnly": true,
  "example": "agent-browser-cli site wiki/summary Python"
}
*/
async function(args) { return {title: args.title || args._input}; }
""",
            encoding="utf-8",
        )
        text_meta = parse_site_meta(text_args_adapter, "local", root)
        text_arg_map = parse_site_args(text_meta or {}, ["Python"])
        tests.append({"name": "bb_sites_text_arg_compat", "passed": text_arg_map.get("title") == "Python"})
    tests.append({"name": "jq_available", "passed": bool(shutil.which("jq"))})
    tests.append({"name": "snapshot_script_marker", "passed": "__agentBrowserRefMap" in snapshot_script(True)})
    tests.append({"name": "instrumentation_script_marker", "passed": "__agentBrowserInstrumentation" in instrumentation_script()})
    tests.append({"name": "global_entrypoint_path", "passed": str(Path(SELF)) == "/home/sophomores/.local/bin/agent-browser-cli"})
    passed = [item for item in tests if item["passed"]]
    failed = [item for item in tests if not item["passed"]]
    return {"status": "success" if not failed else "failed", "passed": len(passed), "failed": len(failed), "tests": tests, **site_dirs()}

def cmd_self_test(_: argparse.Namespace) -> int:
    payload = collect_self_tests()
    return emit(payload) or (1 if payload["failed"] else 0)

def cmd_site(args: argparse.Namespace) -> int:
    site_args = list(args.site_args or [])
    if not site_args or site_args[0] in {"help", "--help", "-h"}:
        return emit(site_usage_payload())
    sub = site_args[0]
    if sub == "update":
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if (COMMUNITY_SITES_DIR / ".git").exists():
            proc = subprocess.run(["git", "pull", "--ff-only"], cwd=str(COMMUNITY_SITES_DIR), capture_output=True, text=True)
            mode = "pull"
        else:
            COMMUNITY_SITES_DIR.parent.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(["git", "clone", "--depth", "1", COMMUNITY_SITES_REPO, str(COMMUNITY_SITES_DIR)], capture_output=True, text=True)
            mode = "clone"
        if proc.returncode != 0:
            return fail("site update failed", details={"mode": mode, "stderr": proc.stderr.strip(), **site_dirs()})
        return emit({"status": "success", "mode": mode, "site_count": len(scan_sites_dir(COMMUNITY_SITES_DIR, "community")), **site_dirs()})
    if sub == "dirs":
        return emit({"status": "success", **site_dirs()})
    if sub == "list":
        sites = all_sites()
        return emit({"status": "success", "count": len(sites), "sites": [{k: s.get(k) for k in ["name", "description", "domain", "args", "source", "example", "readOnly"]} for s in sites], **site_dirs()})
    if sub == "search":
        if len(site_args) < 2:
            return fail("site search requires query")
        query = site_args[1].lower()
        matches = [s for s in all_sites() if query in str(s.get("name", "")).lower() or query in str(s.get("description", "")).lower() or query in str(s.get("domain", "")).lower()]
        return emit({"status": "success", "query": site_args[1], "count": len(matches), "matches": [{k: s.get(k) for k in ["name", "description", "domain", "source", "example"]} for s in matches]})
    if sub == "info":
        if len(site_args) < 2:
            return fail("site info requires adapter name")
        site = find_site(site_args[1])
        if not site:
            suggestions = [s["name"] for s in all_sites() if site_args[1] in s["name"]][:8]
            return fail("site adapter not found", details={"name": site_args[1], "suggestions": suggestions, "action": "agent-browser-cli site update"})
        return emit({"status": "success", "site": {k: site.get(k) for k in ["name", "description", "domain", "args", "capabilities", "readOnly", "example", "source", "filePath"]}})
    if sub == "path":
        if len(site_args) < 2:
            return fail("site path requires adapter name")
        site = find_site(site_args[1])
        if site:
            return emit({"status": "success", "name": site_args[1], "filePath": site.get("filePath"), "source": site.get("source"), **site_dirs()})
        return emit({"status": "missing", "name": site_args[1], "localTarget": str(site_target_path(site_args[1])), **site_dirs()})
    if sub == "validate":
        strict, rest = consume_site_option(site_args[1:], "--strict", takes_value=False, default=False)
        target = rest[0] if rest else "all"
        strict_bool = bool(strict)
        if target == "all":
            reports = [validate_site_adapter(site, strict=strict_bool) for site in all_sites()]
            invalid = [report for report in reports if not report.get("valid")]
            warning_count = sum(len(report.get("warnings", [])) for report in reports)
            return emit({"status": "success" if not invalid else "failed", "target": "all", "strict": strict_bool, "count": len(reports), "invalid": len(invalid), "warnings": warning_count, "reports": reports[:200], **site_dirs()}) or (1 if invalid else 0)
        site = resolve_site_target(target)
        report = validate_site_adapter(site, strict=strict_bool)
        return emit({"status": "success" if report.get("valid") else "failed", "target": target, "strict": strict_bool, "report": report}) or (0 if report.get("valid") else 1)
    if sub == "scaffold":
        if len(site_args) < 2:
            return fail("site scaffold requires adapter name")
        name = site_args[1]
        try:
            domain, rest = consume_site_option(site_args[2:], "--domain", default="")
            description, rest = consume_site_option(rest, "--description", default="")
            read_only, rest = consume_site_option(rest, "--read-only", default="true")
            force, rest = consume_site_option(rest, "--force", takes_value=False, default=False)
            stdout, rest = consume_site_option(rest, "--stdout", takes_value=False, default=False)
            arg_specs, rest = consume_site_option(rest, "--arg", default=[], multiple=True)
            if rest:
                return fail("unknown scaffold arguments", details={"args": rest, "usage": "agent-browser-cli site scaffold platform/command --domain example.com --arg query:true:Search"})
            content = adapter_template(name, domain=str(domain or ""), description=str(description or ""), arg_specs=list(arg_specs), read_only=parse_bool_text(read_only, default=True))
            if stdout:
                return emit({"status": "success", "name": name, "content": content})
            target = site_target_path(name)
            if target.exists() and not force:
                return fail("adapter already exists", details={"filePath": str(target), "action": "add --force to overwrite"})
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            meta = parse_site_meta(target, "local", LOCAL_SITES_DIR)
            report = validate_site_adapter(meta)
            return emit({"status": "success", "name": name, "filePath": str(target), "validation": report, "next": [f"agent-browser-cli site validate {name}", f"agent-browser-cli site test {name} <args> --dry-run", f"agent-browser-cli site {name} <args>"]})
        except Exception as exc:
            return fail("site scaffold failed", details=str(exc))
    if sub == "test":
        dry_run, rest = consume_site_option(site_args[1:], "--dry-run", takes_value=False, default=False)
        static_only, rest = consume_site_option(rest, "--static", takes_value=False, default=False)
        if not rest:
            return fail("site test requires adapter name")
        name = rest[0]
        adapter_args = rest[1:]
        try:
            site = resolve_site_target(name)
        except Exception as exc:
            return fail("site test target failed", details=str(exc))
        if not site:
            suggestions = [s["name"] for s in all_sites() if name in s["name"]][:8]
            return fail("site adapter not found", details={"name": name, "suggestions": suggestions, "action": "agent-browser-cli site update"})
        validation = validate_site_adapter(site)
        try:
            arg_map = parse_site_args(site, adapter_args)
            script = build_site_script(site_js_body(str(site["filePath"])), arg_map)
        except Exception as exc:
            return fail("site test failed before execution", details={"validation": validation, "error": str(exc)})
        if dry_run or static_only:
            return emit({"status": "success" if validation.get("valid") else "failed", "mode": "dry-run", "site": name, "args": arg_map, "validation": validation, "scriptBytes": len(script), "wouldRun": f"agent-browser-cli site {name} " + " ".join(adapter_args)}) or (0 if validation.get("valid") else 1)
        target_session = ensure_tab_for_domain(str(site.get("domain") or ""), session_id=args.session_id)
        result = exec_page_script(script, session_id=target_session, timeout=args.timeout)
        return emit({"status": "success", "mode": "live", "site": name, "args": arg_map, "validation": validation, "session_id": target_session, "data": result})
    if sub == "recommend":
        _, driver = _common_driver()
        tabs = [compact_session(t) for t in quiet_call(driver.get_all_sessions)]
        domains = []
        for tab in tabs:
            host = urllib.parse.urlparse(tab_url(tab)).hostname
            if host:
                domains.append(host)
        sites = all_sites()
        recs = []
        for host in sorted(set(domains)):
            matched = [s for s in sites if s.get("domain") and domain_matches("https://" + host, str(s["domain"]))]
            if matched:
                recs.append({"domain": host, "adapterCount": len(matched), "adapters": [{k: s.get(k) for k in ["name", "description", "example"]} for s in matched[:8]]})
        return emit({"status": "success", "source": "connected_tabs", "tabs": tabs, "available": recs, "not_available": [d for d in sorted(set(domains)) if not any(r["domain"] == d for r in recs)]})

    if sub == "run":
        if len(site_args) < 2:
            return fail("site run requires adapter name")
        name = site_args[1]
        adapter_args = site_args[2:]
    else:
        name = sub
        adapter_args = site_args[1:]
    site = find_site(name)
    if not site:
        suggestions = [s["name"] for s in all_sites() if name in s["name"]][:8]
        return fail("site adapter not found", details={"name": name, "suggestions": suggestions, "action": "agent-browser-cli site update"})
    try:
        arg_map = parse_site_args(site, adapter_args)
        target_session = ensure_tab_for_domain(str(site.get("domain") or ""), session_id=args.session_id)
        result = exec_page_script(build_site_script(site_js_body(str(site["filePath"])), arg_map), session_id=target_session, timeout=args.timeout)
    except Exception as exc:
        return emit(site_error_payload(name, str(exc), hint=f"Open https://{site.get('domain')} in Windows Chrome and retry." if site.get("domain") else "Check adapter and current tab.", action=f"agent-browser-cli site info {name}")) or 1
    if isinstance(result, dict) and result.get("error"):
        return emit(site_error_payload(name, str(result.get("error")), hint=str(result.get("hint") or ""), action=str(result.get("action") or ""))) or 1
    return emit({"status": "success", "site": name, "args": arg_map, "session_id": target_session, "data": result})

def cmd_audit(args: argparse.Namespace) -> int:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool, details: Any = None, *, required: bool = True) -> None:
        checks.append({"name": name, "passed": bool(passed), "required": required, "details": details})

    self_tests = collect_self_tests()
    add("self_test", self_tests.get("failed") == 0, {"passed": self_tests.get("passed"), "failed": self_tests.get("failed")})
    resolved_entrypoint = shutil.which(TOOL_NAME)
    add("entrypoint_path", resolved_entrypoint == SELF, {"which": resolved_entrypoint, "expected": SELF})
    add("source_repo", SOURCE_REPO.exists(), str(SOURCE_REPO))
    add("cli_only_no_mcp", True, "MCP intentionally excluded from public CLI workflow.")
    sites = all_sites()
    validation_reports = [validate_site_adapter(site, strict=args.strict) for site in sites]
    invalid = [report for report in validation_reports if not report.get("valid")]
    add("site_adapter_index", len(sites) > 0, {"count": len(sites), **site_dirs()})
    add("site_adapter_validation", not invalid, {"count": len(sites), "invalid": len(invalid), "invalid_names": [report.get("name") for report in invalid[:20]]})
    readme = SOURCE_REPO / "README.md"
    add("readme_documents_cli_only", readme.exists() and "不启用 MCP" in readme.read_text(encoding="utf-8", errors="replace"), str(readme))
    skill = Path("/home/sophomores/.codex/skills/agent-browser/SKILL.md")
    add("companion_skill_exists", skill.exists(), str(skill))
    memory = Path("/home/sophomores/.codex/memory/runbooks/agent-browser-cli-bb-browser-absorption-baseline.md")
    add("canonical_memory_exists", memory.exists(), str(memory))
    if not args.offline:
        try:
            status = _status_payload()
            add("daemon_running", bool(status.get("daemon_running")), {"connected_tabs": status.get("connected_tabs", 0)})
        except Exception as exc:
            add("daemon_running", False, str(exc), required=False)

    required = [check for check in checks if check["required"]]
    failed = [check for check in required if not check["passed"]]
    optional_failed = [check for check in checks if not check["required"] and not check["passed"]]
    score = round(10 * (len(required) - len(failed)) / max(len(required), 1), 2)
    payload = {
        "status": "success" if not failed else "failed",
        "score": score,
        "grade": "best" if score >= 9.5 and not optional_failed else ("strong" if score >= 8.5 else "needs_work"),
        "offline": bool(args.offline),
        "strict": bool(args.strict),
        "checks": checks,
        "failed": len(failed),
        "optional_failed": len(optional_failed),
        "site_validation_summary": {"count": len(sites), "invalid": len(invalid), "warnings": sum(len(report.get("warnings", [])) for report in validation_reports)},
    }
    return emit(payload) or (1 if failed else 0)

def cmd_fetch(args: argparse.Namespace) -> int:
    url = args.url
    method = (args.method or "GET").upper()
    headers = parse_json_object(read_json_arg(args.headers_json, args.headers_file, default="{}"), label="headers")
    body = read_text_arg(args.body, args.body_file) if (args.body or args.body_file) else None
    session_id = args.session_id
    if url.startswith("http://") or url.startswith("https://"):
        parsed = urllib.parse.urlparse(url)
        if not session_id and parsed.hostname:
            session_id = ensure_tab_for_domain(parsed.hostname, wait_seconds=args.open_wait)
    result = exec_page_script(build_fetch_script(url, method=method, body=body, headers=headers), session_id=session_id, timeout=args.timeout)
    if isinstance(result, dict) and result.get("error"):
        return fail("fetch failed", details=result)
    if args.output:
        target = Path(args.output).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        content = result.get("body") if isinstance(result, dict) else result
        target.write_text(json.dumps(content, ensure_ascii=False, indent=2) if isinstance(content, (dict, list)) else str(content), encoding="utf-8")
        if isinstance(result, dict):
            result["saved_to"] = str(target)
    return emit({"status": "success", "session_id": session_id, "fetch": result})

def filter_events(items: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    since = args.since
    if since == "last_action":
        since_num = 0
    else:
        try:
            since_num = int(since) if since else 0
        except ValueError:
            since_num = 0
    results = [item for item in items if int(item.get("seq", 0) or 0) > since_num]
    if args.filter:
        results = [item for item in results if args.filter.lower() in json.dumps(item, ensure_ascii=False).lower()]
    if getattr(args, "method", None):
        results = [item for item in results if str(item.get("method", "")).upper() == args.method.upper()]
    if getattr(args, "status_code", None):
        status_filter = str(args.status_code)
        if status_filter.endswith("xx") and len(status_filter) == 3:
            results = [item for item in results if str(item.get("status", "")).startswith(status_filter[0])]
        else:
            results = [item for item in results if str(item.get("status", "")) == status_filter]
    if args.limit:
        results = results[-int(args.limit):]
    return results
