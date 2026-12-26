from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any

from . import cdp
from .bridge import _wsl_to_windows_path, windows_to_wsl_path
from .config import IS_DARWIN, WINDOWS_HOME
from .context_store import ContextError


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


def _set_files(port: int, target_id: str, binding: dict, files: list[str], timeout: float) -> dict[str, Any]:
    """Resolve, attach once and verify the same object on a single CDP connection."""
    attempted = False
    try:
        with cdp.page_connection(port, target_id) as client:
            expr = f"window.__ab_simphtml?.resolve?.({json.dumps(binding)})"
            result = client.call("Runtime.evaluate", expression=expr, returnByValue=False, _timeout=timeout)
            object_id = result.get("result", {}).get("objectId")
            if not object_id or result.get("exceptionDetails"):
                return {"ok": False, "error": "stale_ref"}
            probe = client.call(
                "Runtime.callFunctionOn",
                objectId=object_id,
                returnByValue=True,
                functionDeclaration="""function() {
                                  return this.isConnected && this.matches('input[type=file]:enabled')
                                    && !this.closest('[inert]') && (this.multiple || arguments[0] === 1);
                                }""",
                arguments=[{"value": len(files)}],
                _timeout=timeout,
            )
            if not probe.get("result", {}).get("value"):
                return {"ok": False, "error": "file_input_unavailable"}
            attempted = True
            client.call("DOM.setFileInputFiles", objectId=object_id, files=files, _timeout=timeout)
            verified = client.call(
                "Runtime.callFunctionOn",
                objectId=object_id,
                returnByValue=True,
                functionDeclaration="""function() {
                                     const files = Array.from(this.files || [], f => ({name:f.name,size:f.size,type:f.type}));
                                     return {fileCount:files.length,files};
                                   }""",
                _timeout=timeout,
            )
            return {"ok": True, "verify": verified.get("result", {}).get("value") or {}}
    except ContextError as exc:
        return {"ok": False, "error": "upload_unconfirmed" if attempted else exc.code, "dispatchAttempted": attempted}


def set_file_input_files(
    port: int, target_id: str, raw_files: list[str], *, binding: dict, timeout: float = 15.0
) -> dict[str, Any]:
    prepared = prepare_upload_files(raw_files)
    if not prepared.get("ok"):
        return prepared
    upload = _set_files(port, target_id, binding, prepared["windowsPaths"], timeout)
    verify = upload.get("verify")
    if not isinstance(verify, dict):
        verify = {}
    expected_meta = [{"name": item.get("name"), "size": item.get("size")} for item in prepared.get("files", [])]
    actual_meta = [
        {"name": item.get("name"), "size": item.get("size")}
        for item in (verify["files"] if isinstance(verify.get("files"), list) else [])
    ]
    metadata_match = actual_meta == expected_meta
    ok = (
        bool(upload.get("ok")) and int(verify.get("fileCount") or 0) == len(prepared["windowsPaths"]) and metadata_match
    )
    return {
        "ok": ok,
        "targetId": target_id,
        "dispatchAttempted": bool(upload.get("ok") or upload.get("dispatchAttempted")),
        "verify": {**verify, "expectedFiles": expected_meta, "metadataMatch": metadata_match},
        "error": None if ok else upload.get("error") or "upload_verify_failed",
        "details": None if ok else upload,
    }
