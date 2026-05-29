from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
from typing import Any

from agent_browser import cdp
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, make
from agent_browser.readability import readability_asset_info


def _run_json(command: list[str], *, timeout: float = 8.0) -> dict[str, Any]:
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        parsed: Any = None
        try:
            parsed = json.loads(proc.stdout or "{}")
        except Exception:
            parsed = None
        summary = parsed.get("summary") if isinstance(parsed, dict) else None
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "summary": summary,
            "schema": parsed.get("schema") if isinstance(parsed, dict) else None,
        }
    except FileNotFoundError:
        return {"ok": False, "error": "command_not_found", "command": command[0]}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "command": command}


def _patchright_status() -> dict[str, Any]:
    binary = shutil.which("patchright")
    module = importlib.util.find_spec("patchright") is not None
    version = None
    if binary:
        probe = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=8)
        version = (probe.stdout or probe.stderr or "").strip().splitlines()[:2]
    return {
        "installed": bool(binary or module),
        "binary": binary,
        "pythonModule": module,
        "version": version,
        "role": "optional stealth launcher; default managed Chrome remains authoritative",
    }


def _camofox_status() -> dict[str, Any]:
    binary = shutil.which("camofox-start")
    status = _run_json([binary, "status"], timeout=8) if binary else {"ok": False, "error": "command_not_found"}
    doctor = _run_json([binary, "doctor"], timeout=12) if binary else {"ok": False, "error": "command_not_found"}
    return {
        "installed": bool(binary),
        "binary": binary,
        "status": status,
        "doctor": doctor,
        "role": "optional Firefox fallback; route only when Chrome path is blocked",
    }


def cmd_engine(args: argparse.Namespace) -> int:
    action = getattr(args, "engine_command", "doctor")
    if action != "doctor":
        return emit(
            make(
                False,
                "engine",
                f"unsupported engine action: {action}",
                failure={
                    "error_class": "invalid_args",
                    "symptoms": [action],
                    "recovery": {"command": "agent-browser-cli engine doctor --compact"},
                },
            ),
            compact=args.compact,
            exit_code=2,
        )
    port = getattr(args, "port", BRIDGE_PORT)
    devtools = cdp.version(port)
    chrome_state = _run_json(["agent-browser-cli", "chrome-state", "--compact"], timeout=12)
    audit = _run_json(["agent-browser-cli", "audit", "--compact"], timeout=12)
    readability = readability_asset_info()
    data = {
        "managedChrome": {
            "ok": bool(devtools),
            "port": port,
            "version": devtools,
            "authoritative": True,
            "chromeState": chrome_state,
        },
        "patchright": _patchright_status(),
        "camofox": _camofox_status(),
        "readability": readability,
        "audit": audit,
        "policy": {
            "defaultEngine": "managed-chrome",
            "optionalEnginesMissingIsFailure": False,
            "readabilityAssetRequired": True,
            "route": "managed Chrome first; Patchright/Camofox only on anti-bot or Chrome-blocked failure",
        },
    }
    optional_ready = {
        "patchright": bool(data["patchright"].get("installed")),
        "camofox": bool(data["camofox"].get("installed")),
        "readability": bool(data["readability"].get("exists")),
    }
    data["optionalReady"] = optional_ready
    score = 7.0 + sum(1.0 for ok in optional_ready.values() if ok)
    if not devtools:
        score -= 3.0
    data["score"] = round(max(0.0, min(10.0, score)), 2)
    ok = bool(devtools) and bool(readability.get("exists")) and bool(chrome_state.get("ok")) and bool(audit.get("ok"))
    symptoms = []
    recovery = "agent-browser-cli bridge-up --compact"
    if not devtools:
        symptoms.append("managed Chrome bridge unavailable")
    if not chrome_state.get("ok"):
        symptoms.append("chrome-state failed; extension or launch flags may be stale")
        recovery = "agent-browser-cli bridge-up --force-restart --compact"
    if not audit.get("ok"):
        symptoms.append("agent-browser audit failed")
    if not readability.get("exists"):
        symptoms.append("Readability.js package data missing")
        recovery = "reinstall agent-browser-cli package from source and verify pyproject package-data"
    failure = (
        None if ok else {"error_class": "engine_doctor_failed", "symptoms": symptoms, "recovery": {"command": recovery}}
    )
    return emit(
        make(
            ok,
            "engine.doctor",
            "engine doctor completed" if ok else "engine doctor found gaps",
            data=data,
            next_command=None if ok else recovery,
            failure=failure,
        ),
        compact=args.compact,
    )
