"""Match live Agent Browser profiles to macOS Chrome windows without exposing page content."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import user_chrome as chrome
from .envelope import emit, make
from .user_chrome import UserError
from .user_chrome_bundle.install import BUNDLE_ROOT, DEFAULT_EXTENSION_ID, _same_bundle

WINDOW_CHECK = "br doctor --user --windows"
DESKTOP_DRIVER = Path(__file__).with_name("extension_desktop.js")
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
      windowId:Number(w.id()), front:!w.minimized() && String(w.id())===foreground, minimized:w.minimized(),
      hasWebTab:w.tabs().some(t => /^https?:\/\//i.test(t.url()))
    }))});
  }
  const ids=JSON.parse(argv[0]), prepared=[], openedWindowIds=[];
  const failure=error=>JSON.stringify({error,prepared,openedWindowIds});
  const targets=ids.map(id => normal.find(w => Number(w.id())===id));
  if (targets.some(w=>!w || w.minimized())) return failure('chrome_window_changed');
  const url='chrome://extensions/';
  const desktop=argv[2]==='desktop';
  // A native desktop client identifies Chrome's focused page, not a tab ID.
  const ambiguous=()=>chrome.windows().some(w=>w.mode()==='normal' &&
    Number(w.id())!==ids[0] && /^chrome:\/\/extensions\/?(?:[?#]|$)/.test(w.activeTab.url()));
  if (desktop && (ids.length!==1 || ambiguous())) return failure('ambiguous_extension_pages');
  try {
    for (const [n,w] of targets.entries()) {
      if (Number(w.id())!==ids[n] || w.minimized()) return failure('chrome_window_changed');
      let index=w.tabs().findIndex(t=>t.url()===url);
      const opened=index<0;
      const previous=desktop && opened ? Number(w.activeTab.id()) : 0;
      if (opened) {
        w.tabs.push(chrome.Tab({url}));
        openedWindowIds.push(ids[n]);
        for (let i=0; i<30 && index<0; i++) {
          delay(.1);
          index=w.tabs().findIndex(t=>t.url()===url);
        }
      }
      if (index<0) return failure('extension_page_unconfirmed');
      if (w.minimized() || Number(w.id())!==ids[n]) return failure('chrome_window_changed');
      const id=Number(w.tabs[index].id());
      w.activeTabIndex=index+1;
      if (w.activeTab.url()!==url || Number(w.activeTab.id())!==id)
        return failure('chrome_window_changed');
      const item={windowId:ids[n],tabId:id,opened};
      if (previous) item.previousTabId=previous;
      prepared.push(item);
    }
    const first=targets[0];
    const stillSelected=()=>!first.minimized() && first.mode()==='normal' &&
      Number(first.id())===ids[0] && Number(first.activeTab.id())===prepared[0].tabId &&
      first.activeTab.url()===url;
    // Activation and macOS Space transitions finish asynchronously. Only repeat reads.
    const waitFor=check=>{
      for (let i=0; i<15; i++) {
        if (!stillSelected()) return false;
        if (check()) return true;
        delay(.1);
      }
      return false;
    };
    if (!stillSelected()) return failure('chrome_window_changed');
    if (desktop && Number(chrome.windows[0].id())!==ids[0]) first.index=1;
    chrome.activate();
    if (!waitFor(()=>chrome.frontmost())) return failure('chrome_window_changed');
    const onTop=()=>Number(chrome.windows[0].id())===ids[0];
    if (!desktop && !onTop()) first.index=1;
    if (!waitFor(onTop) || !chrome.frontmost() || Number(chrome.windows[0].activeTab.id())!==prepared[0].tabId)
      return failure('chrome_window_changed');
    if (desktop) {
      if (ambiguous()) return failure('ambiguous_extension_pages');
      return JSON.stringify({prepared});
    }
  } catch (e) {return failure(e.errorNumber===-1743 ? 'automation_denied' : 'chrome_window_changed');}
  const finder=Application('com.apple.finder');
  try {
    finder.reveal(Path(argv[1]));
    finder.activate();
    delay(.2);
    const selected=finder.selection();
    if (selected.length!==1 || decodeURIComponent(selected[0].url())!=='file://'+argv[1]+'/')
      return failure('finder_unconfirmed');
  } catch (_) {return failure('finder_unavailable');}
  return JSON.stringify({prepared});
}
"""


def _apple_events(*args: str, script: str = _CHROME) -> dict:
    if sys.platform != "darwin":
        raise UserError("unsupported_platform", "chrome_windows")
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-", *args],
            input=script,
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
        details = {k: data[k] for k in ("prepared", "openedWindowIds", "observedTab") if data.get(k)}
        raise UserError(data["error"], "chrome_windows", **details)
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
            or type(row.get("minimized")) is not bool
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
        if row["hasWebTab"] and wid in matched:
            row.update(status="ready", profileId=matched[wid])
        elif row["minimized"]:
            row["status"] = "window_minimized"
        elif paused and wid not in matched:
            row["status"] = "check_paused_profile"
        elif not row["hasWebTab"]:
            row["status"] = "no_web_tab"
        else:
            row["status"] = "not_connected"
    proof.update(windows=rows, readyWindows=sum(w["status"] == "ready" for w in rows))
    return [w for w in rows if w["status"] != "ready"]


def _desktop_plan(proof: dict, prepared: dict) -> dict:
    return {
        "app": "com.google.Chrome",
        **{k: prepared[k] for k in ("windowId", "tabId", "opened", "previousTabId") if k in prepared},
        "extension": proof["extension"],
        "extensionId": DEFAULT_EXTENSION_ID,
        "driver": str(DESKTOP_DRIVER),
    }


def check_windows(proof: dict, *, connect: str | None = None, desktop: bool = False) -> int:
    phase = "setup" if connect else "doctor"
    if connect:
        proof["target"] = connect
    recovery: dict[str, str | bool] = {"command": WINDOW_CHECK}
    try:
        pending = _inventory(proof, connect)
        # The files may already be up to date even if the previous setup
        # stopped before Chrome reloaded one or more of its profiles.
        ready_ids = {w["profileId"] for w in proof["windows"] if w["status"] == "ready"}
        installed = proof.get("extensionVersion")
        stale = {
            p["id"] for p in proof["profiles"] if p["id"] in ready_ids and installed and p.get("version") != installed
        }
        reload_ids = ready_ids if proof.get("reloadRequired") else stale
        if connect and reload_ids:
            proof["reloadProfileIds"] = sorted(reload_ids)
            recovery.update(ifConnected="reload_extension", settingsUrl="chrome://extensions/")
            if not pending:
                recovery["action"] = "reload_extension"
                raise UserError("extension_reload_required", "verify")
        if not pending:
            return emit(make(True, phase, "Selected Chrome windows verified", data=proof))
        ids = [w["windowId"] for w in pending if w["status"] == "not_connected"]
        if ids and connect:
            extension = Path(proof["extension"])
            if desktop:
                # A single load can connect several windows of the same Chrome profile.
                # Resolve the next target only after the current connection is verified.
                ids = ids[:1]
                if not DESKTOP_DRIVER.is_file():
                    raise UserError("desktop_driver_missing", "prepare")
                try:
                    verified = (
                        extension.is_absolute()
                        and extension.name == "extension"
                        and proof.get("extensionId") == DEFAULT_EXTENSION_ID
                        and _same_bundle(BUNDLE_ROOT / "extension", extension)
                    )
                except OSError:
                    verified = False
                if not verified:
                    raise UserError("extension_unverified", "prepare")
                result = _apple_events(json.dumps(ids), str(extension), "desktop")
            else:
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
            if desktop:
                if prepared[0]["opened"]:
                    previous = prepared[0].get("previousTabId")
                    if type(previous) is not int or previous <= 0 or previous == prepared[0]["tabId"]:
                        raise UserError("extension_page_unconfirmed", "prepare")
                proof["desktop"] = _desktop_plan(proof, prepared[0])
                recovery.update(
                    action="run_desktop_installer", entrypoint="agentBrowserInstaller", requiresConfirmation=True
                )
                raise UserError("desktop_action_required", "native_ui")
            recovery.update(
                action="check_extension",
                ifMissing="load_unpacked",
                desktopCommand=f"br setup --connect {connect} --desktop",
                settingsUrl="chrome://extensions/",
                extensionPath=str(extension),
            )
        elif ids:
            recovery["command"] = "br setup --connect " + (str(ids[0]) if len(ids) == 1 else "all")
            recovery["desktopCommand"] = recovery["command"] + " --desktop"
            recovery["requiresConfirmation"] = True
        elif any(w["status"] == "check_paused_profile" for w in pending):
            recovery["action"] = "check_paused_profile"
        elif any(w["status"] == "window_minimized" for w in pending):
            recovery["action"] = "restore_target_window"
        else:
            recovery["action"] = "open_http_or_https_tab"
        raise UserError("extension_load_required" if proof.get("prepared") else "unverified_windows", "verify")
    except UserError as exc:
        proof.update(exc.details)
        if exc.code == "unsupported_platform":
            recovery["command"] = "br doctor --user"
        elif exc.code == "automation_denied":
            recovery["action"] = "allow_chrome_automation"
        elif exc.code == "ambiguous_extension_pages":
            recovery["action"] = "identify_unique_extension_page"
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
