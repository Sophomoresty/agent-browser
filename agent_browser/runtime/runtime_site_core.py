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

HOME = Path.home()

STATE_DIR = Path(os.environ.get("AGENT_BROWSER_STATE_DIR", str(HOME / ".local/share/agent-browser-cli")))

PID_FILE = STATE_DIR / "daemon.pid"

LOG_FILE = STATE_DIR / "daemon.log"

BRIDGE_STATE_FILE = STATE_DIR / "bridge-state.json"

BINDINGS_FILE = STATE_DIR / "bindings.json"

OWNERSHIP_FILE = STATE_DIR / "owned-tabs.json"

ARTIFACT_DIR = Path(os.environ.get("AGENT_BROWSER_ARTIFACT_DIR", str(HOME / ".local/share/codex-cli-artifacts/agent-browser")))

BRIDGE_PORT = int(os.environ.get("AGENT_BROWSER_BRIDGE_PORT", "19222"))

SOURCE_REPO = Path(os.environ.get("AGENT_BROWSER_SOURCE_REPO", str(HOME / "code/clis/agent-browser-cli")))

MCP_SOURCE_ROOT = Path(os.environ.get("AGENT_BROWSER_MCP_SOURCE_ROOT", str(HOME / ".local/opt/agent-browser-mcp-src/src")))

LOCAL_SITES_DIR = STATE_DIR / "sites"

COMMUNITY_SITES_DIR = STATE_DIR / "bb-sites"

COMMUNITY_SITES_REPO = "https://github.com/epiral/bb-sites.git"

DEFAULT_HOST = "127.0.0.1"

DEFAULT_WS_PORT = int(os.environ.get("AGENT_BROWSER_WS_PORT", "18765"))

DEFAULT_HTTP_PORT = int(os.environ.get("AGENT_BROWSER_HTTP_PORT", str(DEFAULT_WS_PORT + 1)))

PYTHON = os.environ.get("AGENT_BROWSER_PYTHON", str(HOME / ".local/opt/agent-browser-mcp-venv/bin/python"))

SELF = os.environ.get("AGENT_BROWSER_SELF", str(HOME / ".local/bin/agent-browser-cli"))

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
        if arg in {"--json", "--compact"}:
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
