"""Match live Agent Browser profiles to macOS Chrome windows without exposing page content."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import user_chrome as chrome
from .envelope import emit, make
from .user_chrome import UserError

WINDOW_CHECK = "br doctor --user --windows"
# Apple Events and chrome.tabs use the same window IDs. Only metadata leaves this script.
# The preparation path never repurposes an existing website tab or touches incognito windows.
_CHROME = r"""
function run(argv) {
  const chrome = Application('com.google.Chrome');
  if (!chrome.running()) return JSON.stringify({error:'chrome_not_running'});
  const windows = chrome.windows();
  const normal = windows.filter(w => w.mode()==='normal');
  if (!argv.length) {
    const foreground=windows.length ? String(windows[0].id()) : '';
    return JSON.stringify({windows:normal.map(w => ({
      windowId:Number(w.id()), front:String(w.id())===foreground,
      hasWebTab:w.tabs().some(t => /^https?:\/\//i.test(t.url()))
    }))});
  }
  const ids=JSON.parse(argv[0]), prepared=[];
  const targets=ids.map(id => normal.find(w => Number(w.id())===id));
  if (targets.some(w=>!w)) return JSON.stringify({error:'chrome_window_changed'});
  const url='chrome://extensions/';
  for (const w of targets) {
    let index=w.tabs().findIndex(t=>t.url()===url);
    const opened=index<0;
    if (opened) {
      w.tabs.push(chrome.Tab({url}));
      for (let i=0; i<30 && index<0; i++) {
        delay(.1);
        index=w.tabs().findIndex(t=>t.url()===url);
      }
    }
    if (index<0) return JSON.stringify({error:'extension_page_unconfirmed',prepared});
    const id=Number(w.tabs[index].id());
    w.activeTabIndex=index+1;
    if (w.activeTab.url()!==url || Number(w.activeTab.id())!==id)
      return JSON.stringify({error:'chrome_window_changed',prepared});
    prepared.push({windowId:Number(w.id()),tabId:id,opened});
  }
  chrome.activate();
  delay(.25);
  targets[0].index=1;
  delay(.15);
  if (String(chrome.windows[0].id())!==String(targets[0].id()) ||
      String(chrome.windows[0].activeTab.id())!==String(prepared[0].tabId))
    return JSON.stringify({error:'chrome_window_changed',prepared});
  const finder=Application('com.apple.finder');
  try {
    finder.reveal(Path(argv[1]));
    finder.activate();
    delay(.2);
    const selected=finder.selection();
    if (selected.length!==1 || decodeURIComponent(selected[0].url())!=='file://'+argv[1]+'/')
      return JSON.stringify({error:'finder_unconfirmed',prepared});
  } catch (_) {return JSON.stringify({error:'finder_unavailable',prepared});}
  return JSON.stringify({prepared});
}
"""


def _apple_events(*args: str) -> dict:
    if sys.platform != "darwin":
        raise UserError("unsupported_platform", "chrome_windows")
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-", *args],
            input=_CHROME,
            capture_output=True,
            text=True,
            timeout=20,
        )
        if result.returncode:
            code = "automation_denied" if "-1743" in result.stderr else "chrome_window_unavailable"
            raise UserError(code, "chrome_windows")
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise ValueError
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise UserError("chrome_window_unconfirmed", "chrome_windows") from exc
    if data.get("error"):
        raise UserError(data["error"], "chrome_windows", prepared=data.get("prepared", []))
    return data


def _inventory(proof: dict, target: str | None) -> list[dict]:
    rows = _apple_events().get("windows", [])
    if (
        not isinstance(rows, list)
        or any(
            not isinstance(row, dict)
            or type(row.get("windowId")) is not int
            or row["windowId"] <= 0
            or type(row.get("front")) is not bool
            or type(row.get("hasWebTab")) is not bool
            for row in rows
        )
        or len({row["windowId"] for row in rows}) != len(rows)
        or sum(row["front"] for row in rows) > 1
    ):
        raise UserError("invalid_windows", "chrome_windows")
    if target and target != "all":
        rows = [w for w in rows if w["windowId"] == int(target)]
    if not rows:
        raise UserError("window_not_found" if target and target != "all" else "no_regular_window", "chrome_windows")
    try:
        profiles = chrome.profiles()
    except UserError as exc:
        if exc.code not in {"broker_offline", "bridge_missing"}:
            raise
        proof["bridge"] = exc.code
        profiles = []
    proof.update(profiles=profiles, registered=len(profiles), ready=sum(map(chrome.ready, profiles)))
    proof["profileRequired"] = proof["ready"] > 1
    matched: dict[int, str] = {}
    for profile in profiles:
        if not chrome.ready(profile):
            continue
        pid = profile["id"]
        for tab in chrome.tabs(pid).values():
            wid = tab.get("windowId")
            if type(wid) is not int or wid <= 0:
                raise UserError("invalid_window_id", "tabs")
            if matched.setdefault(wid, pid) != pid:
                raise UserError("ambiguous_window", "profiles")
    paused = any(p.get("connected") and p.get("paused") for p in profiles)
    for row in rows:
        wid = row["windowId"]
        if not row["hasWebTab"]:
            row["status"] = "no_web_tab"
        elif wid in matched:
            row.update(status="ready", profileId=matched[wid])
        elif paused:
            row["status"] = "check_paused_profile"
        else:
            row["status"] = "not_connected"
    proof.update(windows=rows, readyWindows=sum(w["status"] == "ready" for w in rows))
    return [w for w in rows if w["status"] != "ready"]


def check_windows(proof: dict, *, connect: str | None = None) -> int:
    phase = "setup" if connect else "doctor"
    if connect:
        proof["target"] = connect
    recovery: dict[str, str | bool] = {"command": WINDOW_CHECK}
    try:
        pending = _inventory(proof, connect)
        if not pending:
            return emit(make(True, phase, "Selected Chrome windows verified", data=proof))
        ids = [w["windowId"] for w in pending if w["status"] == "not_connected"]
        if ids and connect:
            extension = Path(proof["extension"])
            result = _apple_events(json.dumps(ids), str(extension))
            prepared = result.get("prepared")
            if (
                not isinstance(prepared, list)
                or len(prepared) != len(ids)
                or any(
                    not isinstance(w, dict)
                    or type(w.get("windowId")) is not int
                    or w["windowId"] != expected
                    or type(w.get("tabId")) is not int
                    or w["tabId"] <= 0
                    or type(w.get("opened")) is not bool
                    for w, expected in zip(prepared, ids, strict=True)
                )
            ):
                raise UserError("extension_page_unconfirmed", "prepare")
            proof["prepared"] = prepared
            recovery.update(
                action="check_extension",
                ifMissing="load_unpacked",
                settingsUrl="chrome://extensions/",
                extensionPath=str(extension),
            )
        elif ids:
            recovery["command"] = "br setup --connect " + (str(ids[0]) if len(ids) == 1 else "all")
            recovery["requiresConfirmation"] = True
        elif any(w["status"] == "check_paused_profile" for w in pending):
            recovery["action"] = "check_paused_profile"
        else:
            recovery["action"] = "open_http_or_https_tab"
        raise UserError("extension_load_required" if proof.get("prepared") else "unverified_windows", "verify")
    except UserError as exc:
        proof.update(exc.details)
        if exc.code == "unsupported_platform":
            recovery["command"] = "br doctor --user"
        elif exc.code == "automation_denied":
            recovery["action"] = "allow_chrome_automation"
        elif exc.code in {"chrome_not_running", "no_regular_window"}:
            recovery["action"] = "open_regular_chrome_window"
        elif exc.code in {"finder_unavailable", "finder_unconfirmed"}:
            recovery.update(
                action="check_extension", extensionPath=proof["extension"], settingsUrl="chrome://extensions/"
            )
        failure = {"error_class": exc.code, "stage": exc.stage, "recovery": recovery}
        if connect:
            failure["replay"] = False
        return emit(make(False, phase, exc.code, data=proof, failure=failure))
