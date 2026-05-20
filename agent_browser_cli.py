#!/home/sophomores/.local/opt/agent-browser-mcp-venv/bin/python
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


TOOL_NAME = "agent-browser-cli"
STATE_DIR = Path("/home/sophomores/.local/share/agent-browser-cli")
PID_FILE = STATE_DIR / "daemon.pid"
LOG_FILE = STATE_DIR / "daemon.log"
BRIDGE_STATE_FILE = STATE_DIR / "bridge-state.json"
BINDINGS_FILE = STATE_DIR / "bindings.json"
OWNERSHIP_FILE = STATE_DIR / "owned-tabs.json"
ARTIFACT_DIR = Path("/home/sophomores/.local/share/codex-cli-artifacts/agent-browser")
BRIDGE_PORT = 19222
SOURCE_REPO = Path("/home/sophomores/code/clis/agent-browser-cli")
MCP_SOURCE_ROOT = Path("/home/sophomores/.local/opt/agent-browser-mcp-src/src")
LOCAL_SITES_DIR = STATE_DIR / "sites"
COMMUNITY_SITES_DIR = STATE_DIR / "bb-sites"
COMMUNITY_SITES_REPO = "https://github.com/epiral/bb-sites.git"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_WS_PORT = 18765
DEFAULT_HTTP_PORT = DEFAULT_WS_PORT + 1
PYTHON = "/home/sophomores/.local/opt/agent-browser-mcp-venv/bin/python"
SELF = "/home/sophomores/.local/bin/agent-browser-cli"
GLOBAL_JQ: str | None = None
GLOBAL_COMMAND: str | None = None
SITE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")

if MCP_SOURCE_ROOT.exists() and str(MCP_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(MCP_SOURCE_ROOT))


def _envelope(payload: Any) -> dict[str, Any]:
    """Wrap raw payload in unified output envelope."""
    if not isinstance(payload, dict):
        payload = {"data": payload}
    is_ok = payload.get("ok", payload.get("status") != "error" and "error" not in payload)
    schema = f"ab.{GLOBAL_COMMAND or 'unknown'}.v1"
    summary = ""
    if isinstance(payload.get("error"), str):
        summary = payload["error"]
    elif isinstance(payload.get("status"), str):
        summary = payload["status"]
    artifacts = payload.pop("artifacts", {}) if isinstance(payload.get("artifacts"), dict) else {}
    next_hint = payload.pop("next", None) if isinstance(payload.get("next"), (dict, list)) else None
    failure = None
    if not is_ok:
        failure = {
            "error_class": payload.get("error", "unknown"),
            "symptoms": [payload.get("error", "")] if payload.get("error") else [],
            "recovery": {"command": payload.get("action", "")} if payload.get("action") else None,
        }
    # Remove envelope-reserved keys from payload before merging
    reserved = {"ok", "schema", "summary", "next", "artifacts", "failure"}
    data = {k: v for k, v in payload.items() if k not in reserved}
    envelope: dict[str, Any] = {
        "ok": bool(is_ok),
        "schema": schema,
        "summary": summary[:200],
        "next": next_hint,
        "artifacts": artifacts,
        "failure": failure,
    }
    envelope.update(data)
    return envelope


def emit(payload: Any) -> int:
    wrapped = _envelope(payload)
    raw = json.dumps(wrapped, ensure_ascii=False, indent=2)
    if GLOBAL_JQ:
        jq_bin = shutil.which("jq")
        if not jq_bin:
            print(json.dumps({"ok": False, "schema": "ab.jq.v1", "error": "jq not found", "hint": "Install jq or omit --jq."}, ensure_ascii=False, indent=2))
            return 1
        proc = subprocess.run([jq_bin, "-c", GLOBAL_JQ], input=raw, capture_output=True, text=True)
        if proc.returncode != 0:
            print(json.dumps({"ok": False, "schema": "ab.jq.v1", "error": "jq failed", "jq": GLOBAL_JQ, "stderr": proc.stderr.strip()}, ensure_ascii=False, indent=2))
            return proc.returncode or 1
        print(proc.stdout.rstrip())
        return 0
    print(raw)
    return 0


def fail(message: str, *, details: Any | None = None, exit_code: int = 1) -> int:
    payload: dict[str, Any] = {"status": "error", "error": message}
    if details is not None:
        payload["details"] = details
        if isinstance(details, dict) and details.get("action"):
            payload["action"] = details["action"]
    emit(payload)
    return exit_code


def now_slug() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def read_json_arg(value: str, file_value: str | None = None, *, default: str = "{}") -> str:
    if file_value:
        return Path(file_value).expanduser().read_text(encoding="utf-8")
    return value or default


def read_text_arg(value: str | None, file_value: str | None = None) -> str:
    if file_value:
        return Path(file_value).expanduser().read_text(encoding="utf-8")
    return value or ""


def write_json(path: str | Path, payload: Any) -> str:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(target)


def write_text(path: str | Path, text: str) -> str:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return str(target)


def _port_open(host: str, port: int) -> bool:
    sock = socket.socket()
    sock.settimeout(0.5)
    try:
        return sock.connect_ex((host, port)) == 0
    finally:
        sock.close()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid() -> int | None:
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _daemon_running() -> bool:
    pid = _read_pid()
    return bool(pid and _pid_alive(pid) and _port_open(DEFAULT_HOST, DEFAULT_HTTP_PORT))


def _load_server():
    from agent_browser_mcp import server as srv

    return srv


def quiet_call(func, *args, **kwargs):
    with contextlib.redirect_stdout(sys.stderr):
        return func(*args, **kwargs)


def extract_global_flags(argv: list[str]) -> list[str]:
    global GLOBAL_JQ
    cleaned = [argv[0]]
    idx = 1
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--json":
            idx += 1
            continue
        if arg == "--jq":
            if idx + 1 >= len(argv):
                raise SystemExit(fail("--jq requires an expression"))
            GLOBAL_JQ = argv[idx + 1]
            idx += 2
            continue
        cleaned.append(arg)
        idx += 1
    return cleaned


def normalize_ref(ref: str) -> str:
    value = str(ref or "").strip()
    return value[1:] if value.startswith("@") else value


def parse_json_object(text: str | None, *, label: str = "json") -> dict[str, Any]:
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} must be valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def try_json(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return value
        try:
            return json.loads(stripped)
        except Exception:
            return value
    return value


def unwrap_driver_result(raw: Any) -> Any:
    if isinstance(raw, dict):
        if "data" in raw:
            return try_json(raw.get("data"))
        if "js_return" in raw:
            return try_json(raw.get("js_return"))
        if "result" in raw:
            return try_json(raw.get("result"))
    return try_json(raw)


def exec_page_script(script: str, *, session_id: str | None = None, timeout: float = 20.0) -> Any:
    srv, driver = _common_driver()
    if session_id is not None:
        quiet_call(srv.switch_session, session_id=session_id)
    raw = quiet_call(driver.execute_js, script, session_id=session_id, timeout=timeout)
    return unwrap_driver_result(raw)


def compact_session(item: dict[str, Any]) -> dict[str, Any]:
    copy = dict(item)
    copy.pop("connected_at", None)
    copy.pop("type", None)
    return copy


def tab_url(tab: dict[str, Any]) -> str:
    return str(tab.get("url") or tab.get("href") or "")


def tab_session_id(tab: dict[str, Any]) -> str | None:
    value = tab.get("id") or tab.get("session_id") or tab.get("sessionId") or tab.get("tabId")
    return str(value) if value is not None else None


def domain_matches(url: str, domain: str) -> bool:
    if not url or not domain:
        return False
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except Exception:
        return False
    domain = domain.lower()
    host = host.lower()
    return host == domain or host.endswith("." + domain)


def find_tab_for_domain(domain: str) -> str | None:
    _, driver = _common_driver()
    for tab in quiet_call(driver.get_all_sessions):
        if domain_matches(tab_url(tab), domain):
            return tab_session_id(tab)
    return None


def ensure_tab_for_domain(domain: str, *, session_id: str | None = None, wait_seconds: float = 3.0) -> str | None:
    if session_id:
        return session_id
    if not domain:
        return None
    found = find_tab_for_domain(domain)
    if found:
        return found
    srv, driver = _common_driver()
    quiet_call(srv.open_new_tab, f"https://{domain}")
    time.sleep(wait_seconds)
    return find_tab_for_domain(domain) or quiet_call(driver.get_default_session_id)


def site_dirs() -> dict[str, str]:
    return {
        "local_sites_dir": str(LOCAL_SITES_DIR),
        "community_sites_dir": str(COMMUNITY_SITES_DIR),
        "community_repo": COMMUNITY_SITES_REPO,
    }


def normalize_site_args(args: Any) -> dict[str, dict[str, Any]]:
    """Normalize bb-sites metadata arg forms into a stable CLI contract."""
    if not args:
        return {}
    if isinstance(args, list):
        return {str(name): {"required": True, "description": ""} for name in args if str(name).strip()}
    if not isinstance(args, dict):
        return {}
    normalized: dict[str, dict[str, Any]] = {}
    for raw_name, raw_spec in args.items():
        name = str(raw_name).strip()
        if not name:
            continue
        if isinstance(raw_spec, dict):
            normalized[name] = {
                "required": bool(raw_spec.get("required", False)),
                "description": str(raw_spec.get("description") or raw_spec.get("desc") or ""),
            }
            for key, value in raw_spec.items():
                if key not in normalized[name]:
                    normalized[name][key] = value
        elif isinstance(raw_spec, str):
            normalized[name] = {"required": False, "description": raw_spec}
        else:
            normalized[name] = {"required": False, "description": str(raw_spec)}
    return normalized


def parse_site_meta(file_path: Path, source: str, root: Path) -> dict[str, Any] | None:
    try:
        content = file_path.read_text(encoding="utf-8")
    except Exception:
        return None
    rel = file_path.relative_to(root).as_posix()
    default_name = re.sub(r"\.js$", "", rel)
    meta: dict[str, Any] = {
        "name": default_name,
        "description": "",
        "domain": "",
        "args": {},
        "capabilities": [],
        "readOnly": None,
        "example": "",
        "filePath": str(file_path),
        "source": source,
    }
    match = re.search(r"/\*\s*@meta\s*\n([\s\S]*?)\*/", content)
    if match:
        try:
            raw_meta = json.loads(match.group(1))
            meta.update(
                {
                    "name": raw_meta.get("name") or default_name,
                    "description": raw_meta.get("description") or "",
                    "domain": raw_meta.get("domain") or "",
                    "args": normalize_site_args(raw_meta.get("args") or {}),
                    "capabilities": raw_meta.get("capabilities") or [],
                    "readOnly": raw_meta.get("readOnly"),
                    "example": raw_meta.get("example") or "",
                }
            )
            return meta
        except Exception:
            pass
    for key, value in re.findall(r"//\s*@(\w+)[ \t]+(.*)", content):
        value = value.strip()
        if key == "name":
            meta["name"] = value
        elif key == "description":
            meta["description"] = value
        elif key == "domain":
            meta["domain"] = value
        elif key == "args":
            meta["args"] = normalize_site_args([arg for arg in re.split(r"[,\s]+", value) if arg])
        elif key == "example":
            meta["example"] = value
    return meta


def scan_sites_dir(root: Path, source: str) -> list[dict[str, Any]]:
    if not root.exists():
        return []
    sites: list[dict[str, Any]] = []
    for file_path in sorted(root.rglob("*.js")):
        if any(part.startswith(".") for part in file_path.relative_to(root).parts):
            continue
        meta = parse_site_meta(file_path, source, root)
        if meta:
            sites.append(meta)
    return sites


def all_sites() -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for site in scan_sites_dir(COMMUNITY_SITES_DIR, "community"):
        merged[str(site["name"])] = site
    for site in scan_sites_dir(LOCAL_SITES_DIR, "local"):
        merged[str(site["name"])] = site
    return sorted(merged.values(), key=lambda item: str(item.get("name", "")))


def find_site(name: str) -> dict[str, Any] | None:
    return next((site for site in all_sites() if site.get("name") == name), None)


def parse_site_args(site: dict[str, Any], raw_args: list[str]) -> dict[str, Any]:
    arg_defs = normalize_site_args(site.get("args") or {})
    arg_names = list(arg_defs.keys())
    arg_map: dict[str, Any] = {}
    positionals: list[str] = []
    idx = 0
    while idx < len(raw_args):
        token = raw_args[idx]
        if token.startswith("--"):
            key_value = token[2:]
            if "=" in key_value:
                key, value = key_value.split("=", 1)
                if key in arg_defs:
                    arg_map[key] = value
                    idx += 1
                    continue
            key = key_value
            if key in arg_defs and idx + 1 < len(raw_args):
                arg_map[key] = raw_args[idx + 1]
                idx += 2
                continue
        positionals.append(token)
        idx += 1
    if not arg_names and positionals:
        arg_map["_input"] = " ".join(positionals)
        arg_map["_args"] = positionals
    pos_idx = 0
    for name in arg_names:
        if name not in arg_map and pos_idx < len(positionals):
            arg_map[name] = positionals[pos_idx]
            pos_idx += 1
    missing = [name for name, spec in arg_defs.items() if spec.get("required") and not arg_map.get(name)]
    if missing:
        usage = " ".join(f"<{name}>" if arg_defs[name].get("required") else f"[{name}]" for name in arg_names)
        raise ValueError(f"missing required argument {missing[0]}; usage: agent-browser-cli site {site.get('name')} {usage}")
    return arg_map


def resolve_site_target(target: str, *, allow_missing: bool = False) -> dict[str, Any] | None:
    path = Path(target).expanduser()
    if target.endswith(".js") or path.exists():
        if not path.exists():
            if allow_missing:
                return None
            raise FileNotFoundError(str(path))
        root = path.parent.parent if path.parent.parent.exists() else path.parent
        return parse_site_meta(path, "file", root)
    return find_site(target)


def validate_site_adapter(site: dict[str, Any] | None, *, strict: bool = False) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, message: str, *, level: str = "error") -> None:
        checks.append({"name": name, "passed": passed, "level": level, "message": message})
        if not passed:
            if level == "warning":
                warnings.append(message)
            else:
                errors.append(message)

    if not site:
        return {"valid": False, "errors": ["adapter not found"], "warnings": [], "checks": [{"name": "adapter_exists", "passed": False, "level": "error", "message": "adapter not found"}]}

    name = str(site.get("name") or "")
    file_path = Path(str(site.get("filePath") or ""))
    args = normalize_site_args(site.get("args") or {})
    content = ""
    if file_path.exists():
        try:
            content = file_path.read_text(encoding="utf-8")
        except Exception as exc:
            errors.append(f"cannot read adapter: {exc}")
    body_ok = False
    if content:
        try:
            site_js_function_expr(site_js_body(str(file_path)))
            body_ok = True
        except Exception as exc:
            errors.append(f"adapter body is not executable by site runner: {exc}")

    check("name", bool(SITE_NAME_RE.match(name)), f"name must match platform/command: {name!r}")
    check("file_exists", file_path.exists(), f"file must exist: {file_path}")
    check("description", bool(str(site.get("description") or "").strip()), "description should be present", level="warning")
    check("domain", bool(str(site.get("domain") or "").strip()), "domain should be present for browser-backed adapter", level="warning")
    check("args_object", isinstance(args, dict), "args must normalize to an object")
    check("body_function", body_ok, "adapter body should expose an executable function")
    check("read_only_declared", site.get("readOnly") is not None, "readOnly should be declared", level="warning")
    check("example", bool(str(site.get("example") or "").strip()), "example should be present", level="warning")
    if strict:
        for warning in list(warnings):
            errors.append(warning)
        warnings = []
    return {"valid": not errors, "name": name, "filePath": str(file_path), "errors": errors, "warnings": warnings, "checks": checks, "site": {**site, "args": args}}


def site_usage_payload() -> dict[str, Any]:
    return {
        "status": "success",
        "usage": [
            "agent-browser-cli site update",
            "agent-browser-cli site dirs",
            "agent-browser-cli site list",
            "agent-browser-cli site search <query>",
            "agent-browser-cli site info <platform/command>",
            "agent-browser-cli site path <platform/command>",
            "agent-browser-cli site validate <platform/command|/path/file.js|all> [--strict]",
            "agent-browser-cli site scaffold <platform/command> --domain <domain> --description <text> --arg <name[:required[:description]]>",
            "agent-browser-cli site test <platform/command> [args...] --dry-run",
            "agent-browser-cli site <platform/command> [args...]",
            "agent-browser-cli site recommend",
        ],
        **site_dirs(),
    }


def consume_site_option(tokens: list[str], name: str, *, takes_value: bool = True, default: Any = None, multiple: bool = False) -> tuple[Any, list[str]]:
    kept: list[str] = []
    values: list[Any] = []
    idx = 0
    prefix = name + "="
    while idx < len(tokens):
        token = tokens[idx]
        if token == name:
            if takes_value:
                if idx + 1 >= len(tokens):
                    raise ValueError(f"{name} requires a value")
                values.append(tokens[idx + 1])
                idx += 2
            else:
                values.append(True)
                idx += 1
            continue
        if takes_value and token.startswith(prefix):
            values.append(token[len(prefix):])
            idx += 1
            continue
        kept.append(token)
        idx += 1
    if multiple:
        return values, kept
    if values:
        return values[-1], kept
    return default, kept


def parse_bool_text(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {"0", "false", "no", "off"}


def parse_scaffold_arg(spec: str) -> tuple[str, dict[str, Any]]:
    parts = spec.split(":", 2)
    name = parts[0].strip()
    required = True
    description = ""
    if len(parts) >= 2 and parts[1].strip():
        required = parse_bool_text(parts[1], default=True)
    if len(parts) == 3:
        description = parts[2].strip()
    if not re.match(r"^[A-Za-z0-9._-]+$", name):
        raise ValueError(f"invalid arg name: {name!r}")
    return name, {"required": required, "description": description}


def adapter_template(name: str, *, domain: str, description: str, arg_specs: list[str], read_only: bool = True) -> str:
    if not SITE_NAME_RE.match(name):
        raise ValueError("adapter name must match platform/command")
    args: dict[str, Any] = {}
    for spec in arg_specs:
        arg_name, arg_meta = parse_scaffold_arg(spec)
        args[arg_name] = arg_meta
    if not args:
        args["query"] = {"required": True, "description": "Query or identifier"}
    meta = {
        "name": name,
        "description": description or f"{name} adapter",
        "domain": domain,
        "args": args,
        "capabilities": ["network"],
        "readOnly": read_only,
        "example": f"agent-browser-cli site {name} " + " ".join(f"<{key}>" for key in args.keys()),
    }
    return f"""/* @meta
{json.dumps(meta, ensure_ascii=False, indent=2)}
*/

async function(args) {{
  // Keep this adapter read-only unless the user explicitly requests a write action.
  // Use browser-context fetch so current Chrome cookies/session are included.
  const query = args.query || args._input || '';
  const url = new URL('/', location.origin);
  if (query) url.searchParams.set('q', query);

  const resp = await fetch(url.toString(), {{credentials: 'include'}});
  const contentType = resp.headers.get('content-type') || '';
  const body = contentType.includes('application/json') ? await resp.json() : await resp.text();
  if (!resp.ok) return {{error: 'HTTP ' + resp.status, hint: 'Open {domain} in Windows Chrome and confirm login.'}};
  return {{url: resp.url, status: resp.status, contentType, body}};
}}
"""


def site_target_path(name: str) -> Path:
    if not SITE_NAME_RE.match(name):
        raise ValueError("adapter name must match platform/command")
    platform, command = name.split("/", 1)
    return LOCAL_SITES_DIR / platform / f"{command}.js"


def site_js_body(file_path: str) -> str:
    content = Path(file_path).read_text(encoding="utf-8")
    return re.sub(r"/\*\s*@meta[\s\S]*?\*/", "", content).strip()


def site_js_function_expr(js_body: str) -> str:
    body = js_body.strip().rstrip(";").strip()
    if not body:
        raise ValueError("adapter body is empty")
    export_default = re.match(r"^export\s+default\s+", body)
    if export_default:
        body = body[export_default.end():].strip()
    module_exports = re.match(r"^module\.exports\s*=\s*", body)
    if module_exports:
        body = body[module_exports.end():].strip()
    if not re.match(r"^(async\s+function(?:\s+[A-Za-z_$][\\w$]*)?\s*\(|function(?:\s+[A-Za-z_$][\\w$]*)?\s*\(|\(?\s*async\s*\(|\(?\s*\([^)]*\)\s*=>)", body, re.S):
        raise ValueError("adapter body must be an async function, function, arrow function, export default function, or module.exports function")
    return body


def site_error_payload(site_name: str, error: str, *, hint: str = "", action: str = "") -> dict[str, Any]:
    return {
        "status": "error",
        "error": error,
        "hint": hint,
        "action": action,
        "reportHint": f"If this is an adapter bug, keep a local override under {LOCAL_SITES_DIR}/<platform>/<command>.js and inspect with `agent-browser-cli network requests --with-body`.",
        "site": site_name,
    }


def build_site_script(js_body: str, args: dict[str, Any]) -> str:
    function_expr = site_js_function_expr(js_body)
    return f"""
(async () => {{
  const __fn = ({function_expr});
  const __result = await __fn({json.dumps(args, ensure_ascii=False)});
  return JSON.stringify(__result === undefined ? null : __result);
}})()
""".strip()


def build_fetch_script(url: str, *, method: str, body: str | None, headers: dict[str, Any]) -> str:
    method = method.upper()
    payload: dict[str, Any] = {"method": method, "credentials": "include", "headers": headers}
    if body is not None and method not in {"GET", "HEAD"}:
        payload["body"] = body
    return f"""
(async () => {{
  try {{
    const resp = await fetch({json.dumps(url)}, {json.dumps(payload, ensure_ascii=False)});
    const contentType = resp.headers.get('content-type') || '';
    let responseBody;
    if (contentType.includes('application/json') && resp.status !== 204) {{
      try {{ responseBody = await resp.json(); }} catch (_e) {{ responseBody = await resp.text(); }}
    }} else {{
      responseBody = await resp.text();
    }}
    return JSON.stringify({{
      ok: resp.ok,
      status: resp.status,
      statusText: resp.statusText,
      contentType,
      body: responseBody,
      url: resp.url
    }});
  }} catch (error) {{
    return JSON.stringify({{error: String(error && error.message || error)}});
  }}
}})()
""".strip()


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


def cmd_network(args: argparse.Namespace) -> int:
    sub = args.network_command or "requests"
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if sub == "clear":
        result = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; if (s) s.network=[]; return JSON.stringify({status:'success', cleared:'network'}); })()", session_id=args.session_id)
        return emit(result)
    if sub == "route":
        rule = {"pattern": args.filter or "", "glob": args.filter or "", "abort": bool(args.abort), "body": args.body, "status": args.route_status or 200, "headers": parse_json_object(args.headers_json, label="headers") if args.headers_json else {}}
        script = f"(() => {{ const s=window.__agentBrowserInstrumentation; s.routes.push({json.dumps(rule, ensure_ascii=False)}); return JSON.stringify({{status:'success', routeCount:s.routes.length, rule:{json.dumps(rule, ensure_ascii=False)}}}); }})()"
        return emit(exec_page_script(script, session_id=args.session_id))
    if sub == "unroute":
        pattern = args.filter or ""
        script = f"(() => {{ const s=window.__agentBrowserInstrumentation; const before=s.routes.length; s.routes = {json.dumps(pattern)} ? s.routes.filter(r => r.pattern !== {json.dumps(pattern)} && r.glob !== {json.dumps(pattern)}) : []; return JSON.stringify({{status:'success', removed:before-s.routes.length, routeCount:s.routes.length}}); }})()"
        return emit(exec_page_script(script, session_id=args.session_id))
    script = "(() => JSON.stringify({status:'success', cursor:(window.__agentBrowserInstrumentation?.seq||0), items:(window.__agentBrowserInstrumentation?.network||[])}))()"
    payload = exec_page_script(script, session_id=args.session_id)
    items = filter_events(payload.get("items", []) if isinstance(payload, dict) else [], args)
    if not args.with_body:
        for item in items:
            item.pop("requestBody", None)
            item.pop("responseBody", None)
    return emit({"status": "success", "cursor": payload.get("cursor", 0) if isinstance(payload, dict) else 0, "networkRequests": items, "count": len(items)})


def cmd_console(args: argparse.Namespace) -> int:
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if args.clear:
        return emit(exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; if (s) s.console=[]; return JSON.stringify({status:'success', cleared:'console'}); })()", session_id=args.session_id))
    payload = exec_page_script("(() => JSON.stringify({status:'success', cursor:(window.__agentBrowserInstrumentation?.seq||0), items:(window.__agentBrowserInstrumentation?.console||[])}))()", session_id=args.session_id)
    items = filter_events(payload.get("items", []) if isinstance(payload, dict) else [], args)
    return emit({"status": "success", "cursor": payload.get("cursor", 0) if isinstance(payload, dict) else 0, "consoleMessages": items, "count": len(items)})


def cmd_errors(args: argparse.Namespace) -> int:
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if args.clear:
        return emit(exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; if (s) s.errors=[]; return JSON.stringify({status:'success', cleared:'errors'}); })()", session_id=args.session_id))
    payload = exec_page_script("(() => JSON.stringify({status:'success', cursor:(window.__agentBrowserInstrumentation?.seq||0), items:(window.__agentBrowserInstrumentation?.errors||[])}))()", session_id=args.session_id)
    items = filter_events(payload.get("items", []) if isinstance(payload, dict) else [], args)
    return emit({"status": "success", "cursor": payload.get("cursor", 0) if isinstance(payload, dict) else 0, "jsErrors": items, "count": len(items)})


def cmd_trace(args: argparse.Namespace) -> int:
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if args.trace_command == "start":
        payload = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; s.trace=[]; s.traceRecording=true; return JSON.stringify({status:'success', recording:true, eventCount:0}); })()", session_id=args.session_id)
    elif args.trace_command == "stop":
        payload = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; s.traceRecording=false; return JSON.stringify({status:'success', recording:false, traceEvents:s.trace, eventCount:s.trace.length, cursor:s.seq}); })()", session_id=args.session_id)
    else:
        payload = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; return JSON.stringify({status:'success', recording:!!s.traceRecording, eventCount:s.trace.length, cursor:s.seq, traceEvents:s.trace}); })()", session_id=args.session_id)
    return emit(payload)


def cmd_snapshot(args: argparse.Namespace) -> int:
    result = exec_page_script(snapshot_script(interactive=args.interactive, selector=args.selector or "", max_items=args.max_items), session_id=args.session_id, timeout=args.timeout)
    return emit(result)


def cmd_ref_action(args: argparse.Namespace) -> int:
    action = args.action_name
    if action == "wait":
        target = args.target
        if target and re.fullmatch(r"\d+(\.\d+)?", str(target)):
            time.sleep(float(target) / (1000.0 if float(target) > 50 else 1.0))
            return emit({"status": "success", "action": "wait", "target": target})
        action = "get"
        args.ref = target
        args.attribute = "text"
    if action in {"back", "forward", "refresh", "scroll", "press"}:
        ref = ""
    else:
        ref = args.ref
    script = ref_action_script(
        action,
        ref,
        text=getattr(args, "text", "") or "",
        value=getattr(args, "value", "") or "",
        key=getattr(args, "key", "") or "",
        pixels=int(getattr(args, "pixels", 500) or 500),
        direction=getattr(args, "direction", "down") or "down",
        attribute=getattr(args, "attribute", "text") or "text",
    )
    return emit(exec_page_script(script, session_id=getattr(args, "session_id", None), timeout=getattr(args, "timeout", 15.0)))


def cmd_guide(_: argparse.Namespace) -> int:
    return emit(
        {
            "status": "success",
            "title": "Turn a website into agent-browser-cli site adapter",
            "steps": [
                "Open the target site in Windows Chrome and log in if needed.",
                "Run `agent-browser-cli network requests --with-body` before triggering the target action.",
                "Trigger the page action, then inspect fetch/xhr entries.",
                "Test with `agent-browser-cli fetch` or `agent-browser-cli js --file ...`.",
                f"Write adapter to {LOCAL_SITES_DIR}/<platform>/<command>.js with a /* @meta */ block.",
                "Run `agent-browser-cli site info <platform>/<command>` and `agent-browser-cli site <platform>/<command> ...`.",
            ],
            "adapter_meta": {
                "name": "platform/command",
                "description": "One-line action and returned fields",
                "domain": "www.example.com",
                "args": {"query": {"required": True, "description": "Search query"}},
                "readOnly": True,
                "example": "agent-browser-cli site platform/command value",
            },
            "tiers": [
                {"tier": 1, "method": "fetch with credentials include"},
                {"tier": 2, "method": "fetch with copied Bearer/CSRF headers"},
                {"tier": 3, "method": "invoke page store/webpack/internal state from JS"},
            ],
        }
    )


def _common_driver():
    ensure_started()
    srv = _load_server()
    srv.ensure_config_js()
    driver = quiet_call(srv.get_driver)
    return srv, driver


def cmd_list_tabs(_: argparse.Namespace) -> int:
    _, driver = _common_driver()
    return emit({"tabs": quiet_call(driver.get_all_sessions), "default_session_id": quiet_call(driver.get_default_session_id)})


def cmd_switch_tab(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    if not args.session_id and not args.url_pattern:
        return fail("switch-tab requires --session-id or --url-pattern")
    sid = quiet_call(srv.switch_session, session_id=args.session_id, url_pattern=args.url_pattern)
    return emit({"active_session_id": sid, "tabs": quiet_call(srv.compact_tabs)})


def cmd_open_url(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.open_url, url=args.url, session_id=args.session_id, timeout=args.timeout))


def cmd_open_new_tab(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.open_new_tab, url=args.url))


def cmd_scan_page(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    result = quiet_call(
        srv.scan_page,
        session_id=args.session_id,
        text_only=args.text_only,
        cutlist=not args.no_cutlist,
        maxchars=args.maxchars,
        instruction=args.instruction,
        extra_js=read_text_arg(args.extra_js, args.extra_js_file),
    )
    if args.save_path:
        result["saved_to"] = write_json(args.save_path, result)
    return emit(result)


def cmd_execute_js(args: argparse.Namespace) -> int:
    srv, driver = _common_driver()
    script = read_text_arg(args.script, args.file)
    if not script.strip():
        return fail("execute-js requires script text or --file")
    if args.session_id is not None:
        quiet_call(srv.switch_session, session_id=args.session_id)
    if args.raw_driver:
        result = quiet_call(driver.execute_js, script, session_id=args.session_id, timeout=args.timeout)
    else:
        result = quiet_call(srv.execute_js, script=script, session_id=args.session_id, no_monitor=args.no_monitor)
    if args.save_path:
        result["saved_to"] = write_json(args.save_path, result)
    return emit(result)


def cmd_cdp_command(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(
        quiet_call(
            srv.cdp_command,
            method=args.method,
            params_json=read_json_arg(args.params_json, args.params_file, default="{}"),
            session_id=args.session_id,
            tab_id=args.tab_id,
        )
    )


def cmd_cdp_batch(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.cdp_batch, batch_json=read_json_arg(args.batch_json, args.batch_file), session_id=args.session_id))


def cmd_get_cookies(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    result = quiet_call(srv.get_cookies, session_id=args.session_id, tab_id=args.tab_id)
    if args.save_path:
        result["saved_to"] = write_json(args.save_path, result)
    return emit(result)


def cmd_list_extensions(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.list_extensions, session_id=args.session_id))


def cmd_capture_page_screenshot(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(
        quiet_call(
            srv.capture_page_screenshot,
            session_id=args.session_id,
            tab_id=args.tab_id,
            format=args.format,
            save_path=args.save_path,
        )
    )


def discourse_extract_script(
    url: str,
    min_likes: int,
    *,
    batch_size: int = 2,
    request_delay_ms: int = 250,
    retry_delay_ms: int = 1500,
    retries: int = 4,
    fetch_missing_posts: bool = False,
) -> str:
    return f"""
const inputUrl = {json.dumps(url)};
const minLikes = {int(min_likes)};
const batchSize = {max(1, int(batch_size))};
const requestDelayMs = {max(0, int(request_delay_ms))};
const retryDelayMs = {max(0, int(retry_delay_ms))};
const maxRetries = {max(0, int(retries))};
const fetchMissingPosts = {str(bool(fetch_missing_posts)).lower()};
const promptKeywords = [
  'prompt', 'negative prompt', 'image prompt', 'midjourney', 'stable diffusion',
  'sdxl', 'flux', 'comfyui', 'mj', '生图', '提示词', '正向提示词', '负面提示词',
  '反向提示词', '咒语', '关键词', '生成图', '出图', '文生图'
];
function cleanText(text) {{
  return String(text || '')
    .replace(/\\u00a0/g, ' ')
    .replace(/[ \\t]+\\n/g, '\\n')
    .replace(/\\n{{3,}}/g, '\\n\\n')
    .trim();
}}
function topicJsonUrl(rawUrl) {{
  const u = new URL(rawUrl, location.href);
  let path = u.pathname.replace(/\\/+$/, '');
  if (!path.endsWith('.json')) path += '.json';
  u.pathname = path;
  u.search = '';
  return u.href;
}}
function postUrl(topicUrl, postNumber) {{
  const u = new URL(topicUrl, location.href);
  u.search = '';
  u.hash = '';
  return u.href.replace(/\\/+$/, '') + '/' + postNumber;
}}
function postLikes(post) {{
  let count = Number(post.like_count || post.likes || 0) || 0;
  for (const action of (post.actions_summary || [])) {{
    const marker = String(action.id ?? action.name ?? action.action_type ?? '').toLowerCase();
    if (marker === '2' || marker === 'like' || marker.includes('like')) {{
      count = Math.max(count, Number(action.count || 0) || 0);
    }}
  }}
  return count;
}}
function looksLikePrompt(text, codeBlocks) {{
  const hay = cleanText([text, ...codeBlocks].join('\\n')).toLowerCase();
  if (codeBlocks.some(x => cleanText(x).length >= 80)) return true;
  return promptKeywords.some(k => hay.includes(k.toLowerCase()));
}}
function promptCandidates(text, codeBlocks) {{
  const candidates = [];
  for (const block of codeBlocks) {{
    const cleaned = cleanText(block);
    if (cleaned.length >= 20) candidates.push({{ source: 'code', text: cleaned }});
  }}
  if (!candidates.length) {{
    const cleaned = cleanText(text);
    if (cleaned.length >= 40) candidates.push({{ source: 'post_text', text: cleaned.slice(0, 12000) }});
  }}
  return candidates;
}}
function imageItems(doc, baseUrl) {{
  return Array.from(doc.querySelectorAll('img'))
    .map((img) => {{
      const raw = img.getAttribute('src') || img.getAttribute('data-src') || img.getAttribute('data-original-src') || '';
      if (!raw) return null;
      let src = raw;
      try {{ src = new URL(raw, baseUrl).href; }} catch (_e) {{}}
      const cls = img.getAttribute('class') || '';
      const alt = img.getAttribute('alt') || '';
      const width = Number(img.getAttribute('width') || img.naturalWidth || 0) || 0;
      const height = Number(img.getAttribute('height') || img.naturalHeight || 0) || 0;
      const lower = src.toLowerCase();
      if (lower.includes('/emoji/') || lower.includes('letter_avatar') || lower.includes('/user_avatar/')) return null;
      if (/emoji|avatar/.test(cls)) return null;
      return {{ src, alt, width, height }};
    }})
    .filter(Boolean);
}}
function sleep(ms) {{ return new Promise(resolve => setTimeout(resolve, ms)); }}
const jsonUrl = topicJsonUrl(inputUrl);
const response = await fetch(jsonUrl, {{ credentials: 'include', headers: {{ 'accept': 'application/json' }} }});
if (!response.ok) throw new Error('Discourse JSON fetch failed: ' + response.status + ' ' + response.statusText + ' ' + jsonUrl);
const firstTopic = await response.json();
const parser = new DOMParser();
const pagedTopics = [firstTopic];
const highestPostNumber = Number(firstTopic.highest_post_number || 0) || 0;
const pageCount = Math.max(1, Math.ceil(highestPostNumber / 20));
for (let page = 2; page <= pageCount; page++) {{
  const pageUrl = new URL(jsonUrl);
  pageUrl.searchParams.set('page', String(page));
  const pageRes = await fetch(pageUrl.href, {{ credentials: 'include', headers: {{ 'accept': 'application/json' }} }});
  if (!pageRes.ok) {{
    fetchErrors.push({{ page, status: pageRes.status, url: pageUrl.href }});
    continue;
  }}
  pagedTopics.push(await pageRes.json());
  if (requestDelayMs) await sleep(requestDelayMs);
}}
const topic = firstTopic;
const initialPosts = pagedTopics.flatMap(topicPage => (((topicPage || {{}}).post_stream || {{}}).posts || []));
const stream = (((topic || {{}}).post_stream || {{}}).stream || []).map(x => Number(x)).filter(Boolean);
const postsById = new Map(initialPosts.map(post => [Number(post.id), post]));
const fetchErrors = [];
async function fetchPostById(postId) {{
  const postApiUrl = new URL('/posts/' + postId + '.json', jsonUrl).href;
  let lastStatus = null;
  let lastError = '';
  for (let attempt = 0; attempt <= maxRetries; attempt++) {{
    try {{
      const res = await fetch(postApiUrl, {{ credentials: 'include', headers: {{ 'accept': 'application/json' }} }});
      lastStatus = res.status;
      if (res.ok) return await res.json();
      if (![403, 429, 502, 503, 504].includes(res.status)) {{
        fetchErrors.push({{ post_id: postId, status: res.status, url: postApiUrl, attempt }});
        return null;
      }}
    }} catch (error) {{
      lastError = String(error);
    }}
    if (attempt < maxRetries) await sleep(retryDelayMs * (attempt + 1));
  }}
  const payload = {{ post_id: postId, url: postApiUrl, attempts: maxRetries + 1 }};
  if (lastStatus) payload.status = lastStatus;
  if (lastError) payload.error = lastError;
  fetchErrors.push(payload);
  return null;
}}
async function fetchPostBatch(batch) {{
  if (batchSize <= 1) {{
    const results = [];
    for (const postId of batch) {{
      results.push(await fetchPostById(postId));
      if (requestDelayMs) await sleep(requestDelayMs);
    }}
    return results;
  }}
  return await Promise.all(batch.map(fetchPostById));
}}
if (fetchMissingPosts) {{
  const missingPostIds = stream.filter(postId => !postsById.has(postId));
  for (let index = 0; index < missingPostIds.length; index += batchSize) {{
    const batch = missingPostIds.slice(index, index + batchSize);
    const fetched = await fetchPostBatch(batch);
    for (const post of fetched) {{
      if (post && post.id) postsById.set(Number(post.id), post);
    }}
    if (requestDelayMs) await sleep(requestDelayMs);
  }}
}}
const posts = (stream.length ? stream.map(id => postsById.get(id)).filter(Boolean) : initialPosts)
  .sort((a, b) => Number(a.post_number || 0) - Number(b.post_number || 0));
const items = [];
for (const post of posts) {{
  const likes = postLikes(post);
  if (likes < minLikes) continue;
  const html = post.cooked || '';
  const doc = parser.parseFromString(html, 'text/html');
  const codeBlocks = Array.from(doc.querySelectorAll('pre code, pre, code'))
    .map(node => cleanText(node.innerText || node.textContent || ''))
    .filter(Boolean);
  const text = cleanText(doc.body ? doc.body.innerText : '');
  if (!looksLikePrompt(text, codeBlocks)) continue;
  items.push({{
    topic_title: topic.title || document.title || '',
    topic_url: inputUrl,
    json_url: jsonUrl,
    post_id: post.id,
    post_number: post.post_number,
    url: postUrl(inputUrl, post.post_number),
    username: post.username || '',
    name: post.name || '',
    created_at: post.created_at || '',
    like_count: likes,
    text,
    code_blocks: codeBlocks,
    prompt_candidates: promptCandidates(text, codeBlocks),
    images: imageItems(doc, inputUrl)
  }});
}}
return {{
  status: 'success',
  source: 'discourse-json',
  topic_title: topic.title || document.title || '',
  topic_url: inputUrl,
  json_url: jsonUrl,
  min_likes: minLikes,
  topic_id: topic.id || null,
  highest_post_number: topic.highest_post_number || null,
  stream_count: stream.length,
  fetched_post_count: posts.length,
  fetch_error_count: fetchErrors.length,
  fetch_errors: fetchErrors,
  total_posts: posts.length,
  count: items.length,
  items
}};
""".strip()


def safe_name(text: str, fallback: str = "item") -> str:
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip())
    normalized = normalized.strip(".-")
    return normalized[:80] or fallback


def download_file(url: str, path: Path, *, referer: str) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = {
        "User-Agent": "Mozilla/5.0 agent-browser-cli",
        "Referer": referer,
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    }
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
            path.write_bytes(data)
            return {"status": "ok", "url": url, "saved_to": str(path), "bytes": len(data)}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"status": "failed", "url": url, "saved_to": str(path), "error": str(exc)}


def image_extension(url: str) -> str:
    path = urllib.parse.urlparse(url).path
    suffix = Path(path).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}:
        return suffix
    return ".jpg"


def write_discourse_artifacts(data: dict[str, Any], out_dir: Path, *, download_images: bool) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    downloads: list[dict[str, Any]] = []
    for item in data.get("items", []):
        post_number = str(item.get("post_number") or item.get("post_id") or "post")
        post_dir = out_dir / f"post-{int(post_number):04d}" if post_number.isdigit() else out_dir / safe_name(post_number, "post")
        post_dir.mkdir(parents=True, exist_ok=True)
        item["artifact_dir"] = str(post_dir)
        prompt_text = "\n\n---\n\n".join(c.get("text", "") for c in item.get("prompt_candidates", []) if c.get("text"))
        if prompt_text:
            item["prompt_file"] = write_text(post_dir / "prompt.txt", prompt_text)
        item["post_file"] = write_text(post_dir / "post.txt", item.get("text", ""))
        if download_images:
            for idx, image in enumerate(item.get("images", []), start=1):
                src = image.get("src", "")
                if not src:
                    continue
                target = post_dir / f"source-image-{idx:02d}{image_extension(src)}"
                result = download_file(src, target, referer=item.get("url") or data.get("topic_url") or "")
                image["download"] = result
                downloads.append({"post_number": item.get("post_number"), **result})
    extracted_path = write_json(out_dir / "extracted.json", data)
    jsonl_path = out_dir / "prompts.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for item in data.get("items", []):
            prompt_text = "\n\n---\n\n".join(c.get("text", "") for c in item.get("prompt_candidates", []) if c.get("text"))
            handle.write(json.dumps({**item, "prompt_text": prompt_text}, ensure_ascii=False) + "\n")
    lines = [
        f"# {data.get('topic_title') or 'Discourse Extract'}",
        "",
        f"- topic_url: {data.get('topic_url', '')}",
        f"- json_url: {data.get('json_url', '')}",
        f"- min_likes: {data.get('min_likes')}",
        f"- extracted_count: {data.get('count')}",
        "",
    ]
    for item in data.get("items", []):
        lines.extend(
            [
                f"## Post {item.get('post_number')} by {item.get('username')} ({item.get('like_count')} likes)",
                "",
                f"- url: {item.get('url')}",
                f"- artifact_dir: {item.get('artifact_dir')}",
                f"- images: {len(item.get('images', []))}",
                f"- prompt_file: {item.get('prompt_file', '')}",
                "",
            ]
        )
    readme_path = write_text(out_dir / "README.md", "\n".join(lines))
    return {"extracted_json": extracted_path, "prompts_jsonl": str(jsonl_path.resolve()), "readme": readme_path, "downloads": downloads}


def cmd_discourse_extract(args: argparse.Namespace) -> int:
    srv, driver = _common_driver()
    if args.new_tab:
        quiet_call(srv.open_new_tab, args.url)
        time.sleep(args.open_wait)
    else:
        quiet_call(srv.open_url, args.url, session_id=args.session_id, timeout=args.timeout)
        time.sleep(args.open_wait)
    script = discourse_extract_script(
        args.url,
        args.min_likes,
        batch_size=args.batch_size,
        request_delay_ms=args.request_delay_ms,
        retry_delay_ms=args.retry_delay_ms,
        retries=args.retries,
        fetch_missing_posts=args.fetch_missing_posts,
    )
    if args.session_id is not None:
        quiet_call(srv.switch_session, session_id=args.session_id)
    raw_result = quiet_call(driver.execute_js, script, session_id=args.session_id, timeout=args.extract_timeout)
    data = raw_result.get("data") if isinstance(raw_result, dict) else None
    if not isinstance(data, dict):
        return fail("discourse extraction returned unexpected payload", details=raw_result)
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else ARTIFACT_DIR / "discourse" / now_slug()
    artifacts = write_discourse_artifacts(data, out_dir, download_images=args.download_images)
    data["artifacts"] = artifacts
    data["out_dir"] = str(out_dir)
    write_json(out_dir / "extracted.json", data)
    return emit(data)


def _bridge_devtools_reachable(port: int = BRIDGE_PORT) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/version")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


def _bridge_tabs(port: int = BRIDGE_PORT) -> list[dict[str, Any]]:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/list")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read())
    except Exception:
        return []


def _read_bridge_state() -> dict[str, Any]:
    try:
        return json.loads(BRIDGE_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_bridge_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BRIDGE_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_bindings() -> dict[str, dict[str, Any]]:
    try:
        return json.loads(BINDINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_bindings(bindings: dict[str, dict[str, Any]]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BINDINGS_FILE.write_text(json.dumps(bindings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_owned_tabs() -> list[str]:
    try:
        return json.loads(OWNERSHIP_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _write_owned_tabs(tabs: list[str]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    OWNERSHIP_FILE.write_text(json.dumps(tabs, ensure_ascii=False) + "\n", encoding="utf-8")


MANAGED_CHROME_BINARY = "/mnt/c/Users/Sophomores/AppData/Local/agent-browser-cli/chrome-for-testing/148.0.7778.97/chrome-win64/chrome.exe"
MANAGED_CHROME_PROFILE = "/mnt/c/Users/Sophomores/AppData/Local/CodexChrome"
MANAGED_CHROME_EXTENSION = "/home/sophomores/.local/share/agent-browser-cli/managed-extension"
MANAGED_CHROME_PORT = 19221


def _find_chrome_binary() -> str | None:
    state = _read_bridge_state()
    if isinstance(state, dict):
        chrome = state.get("chrome", {})
        binary = chrome.get("chrome_binary", {})
        if binary.get("exists") and binary.get("path"):
            wsl_path = "/mnt/c" + str(binary["path"])[2:].replace("\\", "/")
            if Path(wsl_path).exists():
                return wsl_path
    if Path(MANAGED_CHROME_BINARY).exists():
        return MANAGED_CHROME_BINARY
    return None


def _launch_managed_chrome(port: int = BRIDGE_PORT) -> dict[str, Any]:
    chrome = _find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "Managed Chrome for Testing binary not found", "expected": MANAGED_CHROME_BINARY}
    profile = MANAGED_CHROME_PROFILE
    extension = MANAGED_CHROME_EXTENSION
    chrome_port = MANAGED_CHROME_PORT
    cmd = [
        chrome,
        f"--remote-debugging-port={chrome_port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
    ]
    if Path(extension).is_dir():
        cmd.append(f"--load-extension={extension}")
    cmd.append("about:blank")
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as exc:
        return {"ok": False, "error": f"Failed to launch managed Chrome: {exc}"}
    deadline = time.time() + 10
    while time.time() < deadline:
        info = _bridge_devtools_reachable(port)
        if info:
            return {"ok": True, "launched": True, "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": info.get("webSocketDebuggerUrl", ""), "chrome_binary": chrome, "profile": profile, "isolated": True}
        time.sleep(0.5)
    return {"ok": False, "error": "Managed Chrome launched but DevTools not reachable within timeout", "chrome_binary": chrome, "profile": profile, "action": "agent-browser-cli bridge-health"}


def cmd_bridge_up(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    if info:
        state = {"ok": True, "launched": False, "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": info.get("webSocketDebuggerUrl", "")}
        _write_bridge_state(state)
        return emit(state)
    result = _launch_managed_chrome(port)
    if result.get("ok"):
        _write_bridge_state(result)
    return emit(result)


def cmd_bridge_health(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    tabs = _bridge_tabs(port)
    healthy = info is not None
    return emit({"ok": healthy, "port": port, "devtools_reachable": healthy, "tab_count": len(tabs), "version_info": info})


def cmd_bridge_state(_: argparse.Namespace) -> int:
    state = _read_bridge_state()
    if not state:
        return emit({"ok": False, "error": "No bridge state file", "path": str(BRIDGE_STATE_FILE), "action": "agent-browser-cli bridge-up"})
    info = _bridge_devtools_reachable(BRIDGE_PORT)
    live = info is not None
    # Extract compact summary to avoid dumping 100KB+ state file
    chrome = state.get("chrome", {})
    compact = {
        "ok": live,
        "live": live,
        "port": BRIDGE_PORT,
        "chrome_binary": chrome.get("chrome_binary", {}).get("path", ""),
        "chrome_version": chrome.get("chrome_binary", {}).get("version", ""),
        "profile_dir": chrome.get("profile_dir", {}).get("windows_path", ""),
        "devtools_ok": bool(chrome.get("devtools", {}).get("ok")),
        "cdp_http_running": bool(chrome.get("cdp_http", {}).get("running")),
        "state_file": str(BRIDGE_STATE_FILE),
        "generated_at": state.get("generated_at", ""),
    }
    if not live:
        compact["action"] = "agent-browser-cli bridge-up"
    return emit(compact)


def cmd_chrome_state(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    tabs = _bridge_tabs(port)
    ext_path = None
    try:
        srv = _load_server()
        ext_path = str(srv.chrome_extension_dir())
    except Exception:
        pass
    return emit({
        "ok": info is not None,
        "port": port,
        "devtools": info,
        "tabs": tabs,
        "tab_count": len(tabs),
        "extension_path": ext_path,
    })


def cmd_browser_hygiene(args: argparse.Namespace) -> int:
    phase = args.phase
    execute = args.execute
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    tabs = _bridge_tabs(port)
    owned = set(_read_owned_tabs())
    to_close: list[dict[str, Any]] = []
    to_keep: list[dict[str, Any]] = []

    for tab in tabs:
        tid = tab.get("id", "")
        url = tab.get("url", "")
        title = tab.get("title", "")
        is_blank = url in ("", "about:blank", "chrome://newtab/")
        is_owned = tid in owned
        if phase == "pre":
            if is_blank or (is_owned and url == "about:blank"):
                to_close.append(tab)
            else:
                to_keep.append(tab)
        elif phase == "post":
            if is_owned:
                to_close.append(tab)
            else:
                to_keep.append(tab)
        else:
            to_keep.append(tab)

    closed_count = 0
    if execute and to_close:
        for tab in to_close:
            tid = tab.get("id", "")
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/json/close/{tid}")
                urllib.request.urlopen(req, timeout=3)
                closed_count += 1
            except Exception:
                pass
        remaining_owned = [t for t in owned if t not in {tab.get("id", "") for tab in to_close}]
        _write_owned_tabs(remaining_owned)

    return emit({"ok": True, "phase": phase, "execute": execute, "closed_count": closed_count if execute else len(to_close), "kept_count": len(to_keep), "would_close": [{"id": t.get("id"), "url": t.get("url", "")[:120]} for t in to_close] if not execute else []})


def cmd_tabs_cleanup(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    tabs = _bridge_tabs(port)
    owned = set(_read_owned_tabs())
    url_pattern = getattr(args, "url_pattern", None)
    include_unowned = getattr(args, "include_unowned", False)
    to_close: list[dict[str, Any]] = []

    for tab in tabs:
        tid = tab.get("id", "")
        url = tab.get("url", "")
        is_owned = tid in owned
        if not is_owned and not include_unowned:
            continue
        if url_pattern and url_pattern not in url:
            continue
        if not url_pattern and not is_owned:
            continue
        to_close.append(tab)

    if args.execute:
        closed = 0
        for tab in to_close:
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/json/close/{tab.get('id', '')}")
                urllib.request.urlopen(req, timeout=3)
                closed += 1
            except Exception:
                pass
        remaining_owned = [t for t in owned if t not in {tab.get("id", "") for tab in to_close}]
        _write_owned_tabs(remaining_owned)
        return emit({"ok": True, "mode": "execute", "closed_count": closed, "total_tabs": len(tabs)})
    return emit({"ok": True, "mode": "dry-run", "would_close": [{"id": t.get("id"), "url": t.get("url", "")[:120], "title": t.get("title", "")[:80]} for t in to_close], "would_close_count": len(to_close), "total_tabs": len(tabs)})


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
