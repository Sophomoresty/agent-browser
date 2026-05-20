from __future__ import annotations

def cmd_browser_cdp_command(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    if not info:
        return fail("DevTools not reachable", details={"port": port})
    ws_url = info.get("webSocketDebuggerUrl", "")
    if not ws_url:
        return fail("No webSocketDebuggerUrl in version info")
    params = parse_json_object(args.params_json, label="params")
    method = args.method
    timeout = getattr(args, "timeout", 10.0)
    # Use Node.js for WebSocket CDP call (consistent with existing cdp-command pattern)
    node_script = f"""
const WebSocket = require('ws');
const ws = new WebSocket({json.dumps(ws_url)});
const msg = JSON.stringify({{id:1, method:{json.dumps(method)}, params:{json.dumps(params)}}});
ws.on('open', () => ws.send(msg));
ws.on('message', (data) => {{
  const parsed = JSON.parse(data);
  if (parsed.id === 1) {{ console.log(JSON.stringify(parsed)); ws.close(); }}
}});
ws.on('error', (e) => {{ console.log(JSON.stringify({{error: String(e)}})); process.exit(1); }});
setTimeout(() => {{ console.log(JSON.stringify({{error:'timeout'}})); process.exit(1); }}, {int(timeout * 1000)});
"""
    proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, timeout=timeout + 5)
    if proc.returncode != 0:
        return fail("CDP command failed", details={"stderr": proc.stderr.strip(), "returncode": proc.returncode})
    try:
        result = json.loads(proc.stdout.strip())
    except Exception:
        return fail("CDP response not JSON", details={"stdout": proc.stdout.strip()})
    return emit({"ok": "error" not in result, "method": method, "result": result})

def cmd_download(args: argparse.Namespace) -> int:
    url = args.url
    output = Path(args.output).expanduser().resolve()
    timeout = getattr(args, "timeout", 60.0)
    port = BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    if not info:
        # Fallback: direct download
        result = download_file(url, output, referer=url)
        if result.get("status") == "ok":
            return emit({"ok": True, "path": str(output), "size": result.get("bytes", 0), "method": "direct"})
        return fail("Download failed", details=result)
    # Use CDP to set download behavior and navigate
    ws_url = info.get("webSocketDebuggerUrl", "")
    download_dir = str(output.parent)
    node_script = f"""
const WebSocket = require('ws');
const ws = new WebSocket({json.dumps(ws_url)});
let id = 0;
function send(method, params) {{ ws.send(JSON.stringify({{id:++id, method, params}})); }}
ws.on('open', () => {{
  send('Browser.setDownloadBehavior', {{behavior:'allow', downloadPath:{json.dumps(download_dir)}}});
  send('Target.createTarget', {{url:{json.dumps(url)}}});
}});
let done = false;
ws.on('message', (data) => {{
  const msg = JSON.parse(data);
  if (msg.id === 2 && !done) {{ done = true; setTimeout(() => {{ console.log(JSON.stringify({{ok:true}})); ws.close(); }}, 3000); }}
}});
ws.on('error', (e) => {{ console.log(JSON.stringify({{error:String(e)}})); process.exit(1); }});
setTimeout(() => {{ console.log(JSON.stringify({{ok:true, note:'timeout-reached'}})); ws.close(); }}, {int(timeout * 1000)});
"""
    proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, timeout=timeout + 5)
    # Poll for file
    deadline = time.time() + min(timeout, 30)
    while time.time() < deadline:
        if output.exists() and output.stat().st_size > 0:
            return emit({"ok": True, "path": str(output), "size": output.stat().st_size, "method": "cdp-download"})
        time.sleep(1)
    if output.exists():
        return emit({"ok": True, "path": str(output), "size": output.stat().st_size, "method": "cdp-download"})
    return fail("Download file not found after timeout", details={"expected_path": str(output)})

def cmd_bind(args: argparse.Namespace) -> int:
    domain = args.domain
    session_id = getattr(args, "session_id", None)
    bindings = _read_bindings()
    if not session_id:
        session_id = find_tab_for_domain(domain)
    if not session_id:
        return fail("No tab found for domain", details={"domain": domain})
    bindings[domain] = {"session_id": session_id, "bound_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _write_bindings(bindings)
    return emit({"ok": True, "domain": domain, "session_id": session_id})

def cmd_unbind(args: argparse.Namespace) -> int:
    name = args.name
    bindings = _read_bindings()
    if name not in bindings:
        return fail("Binding not found", details={"name": name, "available": list(bindings.keys())})
    del bindings[name]
    _write_bindings(bindings)
    return emit({"ok": True, "unbound": name})

def cmd_bindings(_: argparse.Namespace) -> int:
    bindings = _read_bindings()
    return emit({"ok": True, "bindings": bindings, "count": len(bindings)})

def cmd_close_tab(args: argparse.Namespace) -> int:
    target_id = args.target_id
    port = BRIDGE_PORT
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/close/{target_id}")
        urllib.request.urlopen(req, timeout=3)
        owned = _read_owned_tabs()
        if target_id in owned:
            owned.remove(target_id)
            _write_owned_tabs(owned)
        return emit({"ok": True, "closed": target_id})
    except Exception as exc:
        if getattr(args, "force", False):
            return emit({"ok": True, "closed": target_id, "note": "force-acknowledged"})
        return fail("Failed to close tab", details={"target_id": target_id, "error": str(exc)})

def cmd_print_to_pdf(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    save_path = getattr(args, "save_path", None) or str(ARTIFACT_DIR / f"page-{now_slug()}.pdf")
    result = quiet_call(srv.cdp_command, method="Page.printToPDF", params_json="{}", session_id=args.session_id, tab_id=None)
    if isinstance(result, dict) and result.get("data"):
        import base64
        pdf_data = base64.b64decode(result["data"])
        target = Path(save_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(pdf_data)
        return emit({"ok": True, "path": str(target), "size": len(pdf_data)})
    return fail("print-to-pdf failed", details=result)

def cmd_sync_user_session(args: argparse.Namespace) -> int:
    sync_domain = getattr(args, "sync_domain", None)
    port = BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    if not info:
        return fail("Bridge not reachable for cookie sync", details={"action": "agent-browser-cli bridge-up"})
    ws_url = info.get("webSocketDebuggerUrl", "")
    # Read cookies from user Chrome profile on DevTools port (19221)
    user_chrome_port = MANAGED_CHROME_PORT
    user_info = _bridge_devtools_reachable(user_chrome_port)
    if not user_info:
        # Fallback: read from managed Chrome itself (same-browser cookie export)
        source_ws = ws_url
        source_label = "managed-chrome"
    else:
        source_ws = user_info.get("webSocketDebuggerUrl", ws_url)
        source_label = "user-chrome"
    filter_expr = f'"domain": {json.dumps(sync_domain)}' if sync_domain else ""
    # Step 1: Read cookies from source
    read_script = f"""
const WebSocket = require('ws');
const ws = new WebSocket({json.dumps(source_ws)});
ws.on('open', () => ws.send(JSON.stringify({{id:1, method:'Storage.getCookies', params:{{{filter_expr}}}}})));
ws.on('message', (data) => {{
  const msg = JSON.parse(data);
  if (msg.id === 1) {{ console.log(JSON.stringify(msg.result || msg)); ws.close(); }}
}});
ws.on('error', (e) => {{ console.log(JSON.stringify({{error:String(e)}})); process.exit(1); }});
setTimeout(() => {{ ws.close(); process.exit(1); }}, 10000);
"""
    proc = subprocess.run(["node", "-e", read_script], capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        return fail("Cookie read failed", details={"stderr": proc.stderr.strip(), "source": source_label})
    try:
        result = json.loads(proc.stdout.strip())
    except Exception:
        return fail("Cookie read response not JSON", details={"stdout": proc.stdout[:500]})
    cookies = result.get("cookies", [])
    if not cookies:
        return emit({"ok": True, "synced_cookies": 0, "domain": sync_domain, "source": source_label, "note": "no cookies found"})
    # Step 2: Write cookies to managed Chrome (if source was user Chrome)
    if source_label == "user-chrome" and ws_url != source_ws:
        cookie_params = json.dumps(cookies[:200], ensure_ascii=False)
        write_script = f"""
const WebSocket = require('ws');
const ws = new WebSocket({json.dumps(ws_url)});
const cookies = {cookie_params};
ws.on('open', () => ws.send(JSON.stringify({{id:1, method:'Storage.setCookies', params:{{cookies}}}})));
ws.on('message', (data) => {{
  const msg = JSON.parse(data);
  if (msg.id === 1) {{ console.log(JSON.stringify({{ok:true, set:cookies.length}})); ws.close(); }}
}});
ws.on('error', (e) => {{ console.log(JSON.stringify({{error:String(e)}})); process.exit(1); }});
setTimeout(() => {{ ws.close(); process.exit(1); }}, 10000);
"""
        write_proc = subprocess.run(["node", "-e", write_script], capture_output=True, text=True, timeout=15)
        if write_proc.returncode != 0:
            return fail("Cookie write to managed Chrome failed", details={"stderr": write_proc.stderr.strip()})
    return emit({"ok": True, "synced_cookies": len(cookies), "domain": sync_domain, "source": source_label, "cookies": cookies[:20]})

class HiddenAwareArgumentParser(argparse.ArgumentParser):
    def format_help(self) -> str:
        raw = super().format_help()
        lines = [line for line in raw.splitlines() if "==SUPPRESS==" not in line]
        return "\n".join(lines) + "\n"

def add_common_session_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--session-id")

def build_parser() -> argparse.ArgumentParser:
    parser = HiddenAwareArgumentParser(
        prog=TOOL_NAME,
        description="CLI wrapper for agent-browser-mcp using a persistent local bridge daemon. Global flags: --json, --jq <expr>.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("start", help="Start local TMWebDriver bridge daemon in the background")
    p.add_argument("--timeout", type=float, default=8.0)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="Stop local daemon")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("restart", help="Restart local daemon")
    p.add_argument("--timeout", type=float, default=8.0)
    p.set_defaults(func=cmd_restart)

    p = sub.add_parser("status", help="Show daemon and session status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("doctor", help="Show setup diagnostics")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("self-test", help="Run offline CLI contract tests")
    p.set_defaults(func=cmd_self_test)

    p = sub.add_parser("audit", help="Run CLI, site adapter, skill and memory readiness audit")
    p.add_argument("--offline", action="store_true", help="Do not inspect live daemon or tabs")
    p.add_argument("--strict", action="store_true", help="Treat adapter validation warnings as failures")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("logs", help="Show daemon logs")
    p.add_argument("--tail", type=int, default=80)
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("wait-tabs", help="Wait until connected real Chrome tabs are visible")
    p.add_argument("--timeout", type=float, default=30.0)
    p.add_argument("--interval", type=float, default=0.5)
    p.add_argument("--min", type=int, default=1)
    p.set_defaults(func=cmd_wait_tabs)

    p = sub.add_parser("extension-path", aliases=["ext-path"], help="Print Chrome extension path")
    p.add_argument("--windows", action="store_true", help="Also print Windows path for loading in Windows Chrome")
    p.set_defaults(func=cmd_extension_path)

    p = sub.add_parser("list-tabs", aliases=["tabs"], help="List connected real Chrome tabs")
    p.set_defaults(func=cmd_list_tabs)

    p = sub.add_parser("switch-tab", help="Switch active tab by session id or URL substring")
    p.add_argument("--session-id")
    p.add_argument("--url-pattern")
    p.set_defaults(func=cmd_switch_tab)

    p = sub.add_parser("open-url", aliases=["open"], help="Navigate current tab to URL")
    p.add_argument("url")
    add_common_session_args(p)
    p.add_argument("--timeout", type=float, default=15.0)
    p.set_defaults(func=cmd_open_url)

    p = sub.add_parser("open-new-tab", aliases=["new-tab"], help="Open URL in a new real Chrome tab")
    p.add_argument("url")
    p.set_defaults(func=cmd_open_new_tab)

    p = sub.add_parser("scan-page", aliases=["scan"], help="Read current page with simplified HTML/text")
    add_common_session_args(p)
    p.add_argument("--text-only", action="store_true")
    p.add_argument("--no-cutlist", action="store_true")
    p.add_argument("--maxchars", type=int, default=35000)
    p.add_argument("--instruction", default="")
    p.add_argument("--extra-js", default="")
    p.add_argument("--extra-js-file")
    p.add_argument("--save-path")
    p.set_defaults(func=cmd_scan_page)

    p = sub.add_parser("execute-js", aliases=["js"], help="Execute JavaScript in current page")
    p.add_argument("script", nargs="?", default="")
    add_common_session_args(p)
    p.add_argument("--file")
    p.add_argument("--save-path")
    p.add_argument("--no-monitor", action="store_true")
    p.add_argument("--raw-driver", action="store_true")
    p.add_argument("--timeout", type=float, default=15.0)
    p.set_defaults(func=cmd_execute_js)

    p = sub.add_parser("cdp-command", help="Call one CDP method on current or specified tab")
    p.add_argument("method")
    p.add_argument("--params-json", default="{}")
    p.add_argument("--params-file")
    add_common_session_args(p)
    p.add_argument("--tab-id", type=int)
    p.set_defaults(func=cmd_cdp_command)

    p = sub.add_parser("cdp-batch", help="Run one bridge batch JSON command")
    p.add_argument("batch_json", nargs="?", default="")
    p.add_argument("--batch-file")
    add_common_session_args(p)
    p.set_defaults(func=cmd_cdp_batch)

    p = sub.add_parser("get-cookies", aliases=["cookies"], help="Read cookies from current page or specific tab")
    add_common_session_args(p)
    p.add_argument("--tab-id", type=int)
    p.add_argument("--save-path")
    p.set_defaults(func=cmd_get_cookies)

    p = sub.add_parser("list-extensions", help="List Chrome extensions visible to the bridge extension")
    add_common_session_args(p)
    p.set_defaults(func=cmd_list_extensions)

    p = sub.add_parser("capture-page-screenshot", aliases=["screenshot"], help="Capture current page screenshot")
    add_common_session_args(p)
    p.add_argument("--tab-id", type=int)
    p.add_argument("--format", default="png")
    p.add_argument("--save-path", required=True)
    p.set_defaults(func=cmd_capture_page_screenshot)

    p = sub.add_parser("site", help="Run website-as-CLI adapters")
    add_common_session_args(p)
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("site_args", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_site)

    p = sub.add_parser("fetch", help="Run browser-context fetch with current login state")
    p.add_argument("url")
    add_common_session_args(p)
    p.add_argument("--method", default="GET")
    p.add_argument("--body", default="")
    p.add_argument("--body-file")
    p.add_argument("--headers-json", default="{}")
    p.add_argument("--headers-file")
    p.add_argument("--output")
    p.add_argument("--timeout", type=float, default=45.0)
    p.add_argument("--open-wait", type=float, default=3.0)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("network", help="Inspect or route in-page fetch/XHR events")
    add_common_session_args(p)
    p.add_argument("network_command", nargs="?", default="requests", choices=["requests", "clear", "route", "unroute"])
    p.add_argument("filter", nargs="?", default="")
    p.add_argument("--with-body", action="store_true")
    p.add_argument("--since", default="")
    p.add_argument("--method")
    p.add_argument("--status", dest="status_code")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--abort", action="store_true")
    p.add_argument("--body")
    p.add_argument("--route-status", type=int, default=200)
    p.add_argument("--headers-json", default="")
    p.set_defaults(func=cmd_network)

    p = sub.add_parser("console", help="Read or clear in-page console events")
    add_common_session_args(p)
    p.add_argument("--clear", action="store_true")
    p.add_argument("--filter", default="")
    p.add_argument("--since", default="")
    p.add_argument("--limit", type=int, default=0)
    p.set_defaults(func=cmd_console)

    p = sub.add_parser("errors", help="Read or clear in-page JavaScript errors")
    add_common_session_args(p)
    p.add_argument("--clear", action="store_true")
    p.add_argument("--filter", default="")
    p.add_argument("--since", default="")
    p.add_argument("--limit", type=int, default=0)
    p.set_defaults(func=cmd_errors)

    p = sub.add_parser("trace", help="Record in-page user interactions")
    add_common_session_args(p)
    p.add_argument("trace_command", choices=["start", "stop", "status"])
    p.set_defaults(func=cmd_trace)

    p = sub.add_parser("snapshot", help="Create @ref snapshot for current page")
    add_common_session_args(p)
    p.add_argument("-i", "--interactive", action="store_true")
    p.add_argument("-s", "--selector", default="")
    p.add_argument("--max-items", type=int, default=250)
    p.add_argument("--timeout", type=float, default=20.0)
    p.set_defaults(func=cmd_snapshot)

    for action_name, help_text in [
        ("click", "Click an @ref"),
        ("hover", "Hover an @ref"),
        ("check", "Check checkbox @ref"),
        ("uncheck", "Uncheck checkbox @ref"),
    ]:
        p = sub.add_parser(action_name, help=help_text)
        p.set_defaults(func=cmd_ref_action, action_name=action_name)
        add_common_session_args(p)
        p.add_argument("ref")
        p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("fill", help="Fill an input @ref")
    p.set_defaults(func=cmd_ref_action, action_name="fill")
    add_common_session_args(p)
    p.add_argument("ref")
    p.add_argument("text")
    p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("type", help="Append text to an input @ref")
    p.set_defaults(func=cmd_ref_action, action_name="type")
    add_common_session_args(p)
    p.add_argument("ref")
    p.add_argument("text")
    p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("select", help="Select value for select @ref")
    p.set_defaults(func=cmd_ref_action, action_name="select")
    add_common_session_args(p)
    p.add_argument("ref")
    p.add_argument("value")
    p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("get", help="Get text/value/html/attribute from @ref")
    p.set_defaults(func=cmd_ref_action, action_name="get")
    add_common_session_args(p)
    p.add_argument("attribute")
    p.add_argument("ref")
    p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("press", help="Dispatch key event to active element")
    p.set_defaults(func=cmd_ref_action, action_name="press")
    add_common_session_args(p)
    p.add_argument("key")
    p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("scroll", help="Scroll current page")
    p.set_defaults(func=cmd_ref_action, action_name="scroll")
    add_common_session_args(p)
    p.add_argument("direction", choices=["up", "down", "left", "right"])
    p.add_argument("pixels", nargs="?", type=int, default=500)
    p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("wait", help="Wait milliseconds/seconds or check @ref")
    p.set_defaults(func=cmd_ref_action, action_name="wait")
    add_common_session_args(p)
    p.add_argument("target")
    p.add_argument("--timeout", type=float, default=15.0)

    for action_name in ["back", "forward", "refresh"]:
        p = sub.add_parser(action_name, help=f"Browser {action_name}")
        p.set_defaults(func=cmd_ref_action, action_name=action_name)
        add_common_session_args(p)
        p.add_argument("--timeout", type=float, default=15.0)

    p = sub.add_parser("guide", help="Show adapter development guide")
    p.set_defaults(func=cmd_guide)

    p = sub.add_parser("discourse-extract", help="Extract liked prompt posts and images from a Discourse topic")
    p.add_argument("url")
    add_common_session_args(p)
    p.add_argument("--min-likes", type=int, default=6)
    p.add_argument("--out-dir", default="")
    p.add_argument("--download-images", action="store_true")
    p.add_argument("--new-tab", action="store_true")
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--open-wait", type=float, default=2.0)
    p.add_argument("--batch-size", type=int, default=2)
    p.add_argument("--request-delay-ms", type=int, default=250)
    p.add_argument("--retry-delay-ms", type=int, default=1500)
    p.add_argument("--retries", type=int, default=4)
    p.add_argument("--extract-timeout", type=float, default=600.0)
    p.add_argument("--fetch-missing-posts", action="store_true")
    p.set_defaults(func=cmd_discourse_extract)

    # --- Restored bridge/hygiene/download/cdp commands ---

    p = sub.add_parser("bridge-up", help="Ensure managed Chrome bridge is ready")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_bridge_up)

    p = sub.add_parser("bridge-health", help="Output bridge health status")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_bridge_health)

    p = sub.add_parser("bridge-state", help="Output managed bridge state JSON")
    p.set_defaults(func=cmd_bridge_state)

    p = sub.add_parser("chrome-state", help="Output Chrome/DevTools/extension state")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_chrome_state)

    p = sub.add_parser("browser-hygiene", help="Clean agent-owned/transient/duplicate tabs")
    p.add_argument("--phase", required=True, choices=["pre", "post"])
    p.add_argument("--execute", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_browser_hygiene)

    p = sub.add_parser("tabs-cleanup", help="Plan or execute tab cleanup")
    p.add_argument("--dry-run", action="store_true", dest="dry_run_flag")
    p.add_argument("--execute", action="store_true")
    p.add_argument("--include-unowned", action="store_true")
    p.add_argument("--url-pattern", default=None)
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_tabs_cleanup)

    p = sub.add_parser("browser-cdp-command", help="Call browser-level CDP method via WebSocket")
    p.add_argument("method")
    p.add_argument("--params-json", default="{}")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--timeout", type=float, default=10.0)
    p.set_defaults(func=cmd_browser_cdp_command)

    p = sub.add_parser("download", help="Trigger browser download and wait for completion")
    p.add_argument("url")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("bind", help="Bind a domain to a tab session")
    p.add_argument("--domain", required=True)
    p.add_argument("--session-id", default=None)
    p.set_defaults(func=cmd_bind)

    p = sub.add_parser("unbind", help="Remove a tab binding")
    p.add_argument("name")
    p.set_defaults(func=cmd_unbind)

    p = sub.add_parser("bindings", help="List all tab bindings")
    p.set_defaults(func=cmd_bindings)

    p = sub.add_parser("close-tab", help="Close a tab by target ID")
    p.add_argument("target_id")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_close_tab)

    p = sub.add_parser("print-to-pdf", help="Print current page to PDF")
    add_common_session_args(p)
    p.add_argument("--save-path", default=None)
    p.set_defaults(func=cmd_print_to_pdf)

    p = sub.add_parser("sync-user-session", help="Copy cookies from user Chrome to managed browser")
    p.add_argument("--sync-domain", default=None)
    p.set_defaults(func=cmd_sync_user_session)

    p = sub.add_parser("_serve", help="==SUPPRESS==")
    p.set_defaults(func=cmd__serve)

    return parser

def main() -> int:
    global GLOBAL_COMMAND
    sys.argv = extract_global_flags(sys.argv)
    parser = build_parser()
    args = parser.parse_args()
    GLOBAL_COMMAND = (args.command or "unknown").replace("_", "")
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return fail("interrupted", exit_code=130)
    except Exception as exc:
        return fail(str(exc))

if __name__ == "__main__":
    raise SystemExit(main())
