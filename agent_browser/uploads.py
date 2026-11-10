from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import cdp
from .bridge import _wsl_to_windows_path, windows_to_wsl_path
from .config import IS_DARWIN, WINDOWS_HOME


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_drive_path(value: str) -> bool:
    return len(value) >= 3 and value[1] == ":" and value[2] in {"/", "\\"}


def _source_paths(raw_files: list[str]) -> tuple[list[Path], list[dict[str, Any]]]:
    paths: list[Path] = []
    errors: list[dict[str, Any]] = []
    for raw in raw_files:
        if _is_drive_path(raw):
            wsl = windows_to_wsl_path(raw)
            if wsl is None:
                errors.append({"file": raw, "error": "windows_path_not_accessible_from_wsl"})
                continue
            path = wsl
        else:
            path = Path(raw).expanduser()
        if not path.is_file():
            errors.append({"file": raw, "path": str(path), "error": "file_not_found"})
            continue
        paths.append(path)
    return paths, errors


def prepare_upload_files(raw_files: list[str]) -> dict[str, Any]:
    if not raw_files:
        return {"ok": False, "error": "no_files", "files": []}
    source_paths, errors = _source_paths(raw_files)
    if errors:
        return {"ok": False, "error": "upload_file_unavailable", "errors": errors, "files": []}
    if IS_DARWIN:
        prepared = []
        for source in source_paths:
            native = str(source.resolve())
            prepared.append(
                {
                    "sourcePath": str(source),
                    "stagedPath": None,
                    "windowsPath": native,
                    "name": source.name,
                    "size": source.stat().st_size,
                    "sha256": _sha256(source),
                    "staged": False,
                }
            )
        return {"ok": True, "files": prepared, "windowsPaths": [item["windowsPath"] for item in prepared]}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    staging_root = WINDOWS_HOME / "AppData/Local/agent-browser-cli/uploads" / stamp
    prepared: list[dict[str, Any]] = []
    for source in source_paths:
        win_path = _wsl_to_windows_path(source)
        staged = False
        final_wsl = source
        if not win_path:
            staging_root.mkdir(parents=True, exist_ok=True)
            target = staging_root / source.name
            if target.exists():
                target = (
                    staging_root / f"{source.stem}-{hashlib.sha1(str(source).encode()).hexdigest()[:8]}{source.suffix}"
                )
            shutil.copy2(source, target)
            final_wsl = target
            win_path = _wsl_to_windows_path(target)
            staged = True
        if not win_path:
            return {"ok": False, "error": "file_not_windows_loadable", "file": str(source), "files": prepared}
        prepared.append(
            {
                "sourcePath": str(source),
                "stagedPath": str(final_wsl) if staged else None,
                "windowsPath": win_path,
                "name": source.name,
                "size": source.stat().st_size,
                "sha256": _sha256(source),
                "staged": staged,
            }
        )
    return {"ok": True, "files": prepared, "windowsPaths": [item["windowsPath"] for item in prepared]}


def _tab_ws_url(port: int, target_id: str) -> str | None:
    tab = next((t for t in cdp.tabs(port) if t.get("id") == target_id), None)
    return str(tab.get("webSocketDebuggerUrl")) if tab and tab.get("webSocketDebuggerUrl") else None


def _set_files_in_single_cdp_session(ws_url: str, *, selector: str, files: list[str], timeout: float) -> dict[str, Any]:
    script = r"""
const WebSocket = require('ws');
const wsUrl = process.argv[1];
const selector = JSON.parse(process.argv[2]);
const files = JSON.parse(process.argv[3]);
const timeoutMs = Number(process.argv[4] || 15000);
let id = 0;
const pending = new Map();
function call(method, params = {}) {
  const callId = ++id;
  ws.send(JSON.stringify({id: callId, method, params}));
  return new Promise((resolve, reject) => {
    pending.set(callId, {resolve, reject});
    setTimeout(() => {
      if (pending.has(callId)) { pending.delete(callId); reject(new Error(method + ' timeout')); }
    }, timeoutMs);
  });
}
function out(payload, code = 0) { console.log(JSON.stringify(payload)); process.exit(code); }
const ws = new WebSocket(wsUrl);
ws.on('message', data => {
  let msg;
  try { msg = JSON.parse(String(data)); } catch { return; }
  if (!msg.id || !pending.has(msg.id)) return;
  const {resolve, reject} = pending.get(msg.id);
  pending.delete(msg.id);
  if (msg.error) reject(new Error(JSON.stringify(msg.error)));
  else resolve(msg.result || {});
});
ws.on('error', error => out({ok:false, error:'websocket_error', detail:String(error)}, 1));
ws.on('open', async () => {
  try {
    const probe = await call('Runtime.evaluate', {
      expression: `(() => { const e = document.querySelector(${JSON.stringify(selector)}); if (!e) return {ok:false,error:'file_input_not_found'}; window.__agent_browser_upload_target=e; return {ok:true,selector:${JSON.stringify(selector)},disabled:Boolean(e.disabled),multiple:Boolean(e.multiple),tag:e.tagName.toLowerCase(),type:e.type||''}; })()`,
      awaitPromise: true,
      returnByValue: true,
    });
    const probeValue = probe.result && probe.result.value;
    if (!probeValue || !probeValue.ok) out({ok:false, error:'file_input_not_found', selector, probe: probeValue || probe}, 0);
    const ref = await call('Runtime.evaluate', {expression:'window.__agent_browser_upload_target', objectGroup:'agent-browser-upload', returnByValue:false});
    const objectId = ref.result && ref.result.objectId;
    if (!objectId) out({ok:false, error:'file_input_object_unavailable', selector, ref}, 0);
    let setResult;
    let attachMode = 'objectId';
    let backendNodeId = null;
    try {
      setResult = await call('DOM.setFileInputFiles', {objectId, files});
    } catch (firstError) {
      const desc = await call('DOM.describeNode', {objectId});
      backendNodeId = desc.node && desc.node.backendNodeId;
      if (!backendNodeId) throw firstError;
      attachMode = 'backendNodeId';
      setResult = await call('DOM.setFileInputFiles', {backendNodeId, files});
    }
    const verify = await call('Runtime.evaluate', {
      expression: `(() => { const e = document.querySelector(${JSON.stringify(selector)}); if (!e) return {ok:false,error:'file_input_not_found'}; e.dispatchEvent(new Event('input',{bubbles:true})); e.dispatchEvent(new Event('change',{bubbles:true})); const files = Array.from(e.files || []).map(f => ({name:f.name,size:f.size,type:f.type,lastModified:f.lastModified})); return {ok:true,selector:${JSON.stringify(selector)},fileCount:files.length,files,multiple:Boolean(e.multiple),disabled:Boolean(e.disabled),value:e.value}; })()`,
      awaitPromise: true,
      returnByValue: true,
    });
    out({ok:true, selector, objectId, backendNodeId, attachMode, probe: probeValue, setResult, verify: verify.result && verify.result.value});
  } catch (error) {
    out({ok:false, error:'cdp_upload_failed', detail:String(error)}, 0);
  }
});
setTimeout(() => out({ok:false, error:'upload_timeout'}, 1), timeoutMs + 5000);
"""
    from .node_runtime import node_env

    proc = subprocess.run(
        ["node", "-e", script, ws_url, json.dumps(selector), json.dumps(files), str(int(timeout * 1000))],
        capture_output=True,
        text=True,
        timeout=timeout + 8,
        env=node_env(),
    )
    raw = (proc.stdout or "").strip()
    try:
        data = json.loads(raw.splitlines()[-1]) if raw else {}
    except Exception as exc:
        return {
            "ok": False,
            "error": "upload_node_non_json",
            "detail": str(exc),
            "stdout": raw[:1000],
            "stderr": proc.stderr[:1000],
        }
    if proc.returncode != 0 and data.get("ok") is not False:
        data = {
            "ok": False,
            "error": "upload_node_failed",
            "returncode": proc.returncode,
            "stdout": raw[:1000],
            "stderr": proc.stderr[:1000],
        }
    return data


def set_file_input_files(
    port: int, target_id: str, raw_files: list[str], *, selector: str = "input[type=file]", timeout: float = 15.0
) -> dict[str, Any]:
    prepared = prepare_upload_files(raw_files)
    if not prepared.get("ok"):
        return prepared
    ws_url = _tab_ws_url(port, target_id)
    if not ws_url:
        return {"ok": False, "error": "tab_websocket_unavailable", "targetId": target_id, "prepared": prepared}
    upload = _set_files_in_single_cdp_session(
        ws_url, selector=selector, files=prepared["windowsPaths"], timeout=timeout
    )
    verify = upload.get("verify") if isinstance(upload.get("verify"), dict) else {}
    expected_meta = [{"name": item.get("name"), "size": item.get("size")} for item in prepared.get("files", [])]
    actual_meta = [
        {"name": item.get("name"), "size": item.get("size")}
        for item in (verify.get("files") if isinstance(verify.get("files"), list) else [])
    ]
    metadata_match = actual_meta == expected_meta
    ok = (
        bool(upload.get("ok")) and int(verify.get("fileCount") or 0) == len(prepared["windowsPaths"]) and metadata_match
    )
    return {
        "ok": ok,
        "selector": selector,
        "targetId": target_id,
        "objectIdPresent": bool(upload.get("objectId")),
        "backendNodeId": upload.get("backendNodeId"),
        "attachMode": upload.get("attachMode"),
        "prepared": prepared,
        "setResult": {"ok": bool(upload.get("ok")), "raw": upload.get("setResult")},
        "verify": {**verify, "expectedFiles": expected_meta, "metadataMatch": metadata_match},
        "error": None if ok else upload.get("error") or "upload_verify_failed",
        "details": None if ok else upload,
    }
