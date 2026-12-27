"""Explicit, extension-free window selection for an authorized macOS desktop client."""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import TypeGuard
from urllib.parse import urlsplit

from .config import STATE_DIR
from .context_store import session_guard
from .darwin_chrome import SRC_APP
from .envelope import emit, make
from .security import DomainAllowlist
from .user_chrome import UserError, valid_url
from .user_chrome_bundle.install import _publish
from .user_chrome_windows import _apple_events

NATIVE_OPTIONS = {
    "setup": [],
    "doctor": ["--windows"],
    "tabs": ["--window"],
    "list-tabs": ["--window"],
    "go": ["--window", "--tab", "--active", "--new-tab"],
}
_CHECK = "br doctor --user --native"
_DRIVER = Path(__file__).with_suffix(".js")
_CHROME = SRC_APP / "Contents/MacOS/Google Chrome"
_DEFAULT = STATE_DIR / "native-default.json"
_PROBE_TIMEOUT = 5


class _LoopbackServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        # HTTPServer resolves its host name through reverse DNS, even for 127.0.0.1.
        # Keep this one-use listener local and independent of the system resolver.
        TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = self.server_address[1]


def validate_native(args, argv: list[str]) -> str:
    cmd = args.command
    if not args.native or cmd != "setup" and not args.user:
        return "use --user --native for system Chrome windows"
    allowed = {
        "--native",
        "--user",
        "--session-id",
        "--max-output",
        "--content-boundaries",
        "--jq",
        *NATIVE_OPTIONS[cmd],
    }
    if cmd in {"tabs", "list-tabs", "go"}:
        allowed.add("--allow-domains")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", args.window or ""):
            return "select an exact --window from " + _CHECK
    for token in argv:
        if token == "--":
            break
        if token.startswith("--") and token.partition("=")[0] not in allowed:
            return "mixed routes or unsupported --native option, see br schema " + cmd
    if cmd == "go":
        if not valid_url(args.url) or any(ord(c) <= 32 or ord(c) == 127 for c in args.url):
            return "expected a complete http(s) URL without credentials"
        if args.new_tab:
            if args.tab is not None or args.active:
                return "use --new-tab alone to open a new page in this window"
        elif not args.active or not re.fullmatch(r"[1-9][0-9]{0,9}", args.tab or ""):
            return "use --tab ID --active to focus an exact existing URL or --new-tab to open one"
    return ""


def _events(action: str, **params) -> dict:
    return _apple_events(json.dumps({"action": action, **params}), script=_DRIVER.read_text())


def _identifier(value) -> TypeGuard[int]:
    return type(value) is int and 0 < value < 10**10


def _inventory(*, snapshot: bool = False) -> dict:
    result = _events("snapshot", executable=str(_CHROME)) if snapshot else _events("inventory")
    windows = result.get("windows")
    if (
        not isinstance(result.get("instance"), str)
        or not result["instance"]
        or not isinstance(windows, list)
        or any(
            not isinstance(row, dict)
            or not _identifier(row.get("windowId"))
            or not _identifier(row.get("activeTabId"))
            or type(row.get("front")) is not bool
            or type(row.get("minimized")) is not bool
            for row in windows
        )
        or len({row["windowId"] for row in windows}) != len(windows)
        or sum(row["front"] for row in windows) > 1
    ):
        raise UserError("invalid_windows", "inventory")
    if snapshot and (
        not isinstance(result.get("previousIds"), list)
        or not all(_identifier(t) for t in result["previousIds"])
        or not {w["activeTabId"] for w in windows}.issubset(result["previousIds"])
    ):
        raise UserError("invalid_tabs", "inventory")
    return result


def _cached_default(inventory: dict) -> int | None:
    try:
        record = json.loads(_DEFAULT.read_bytes())
    except (OSError, ValueError):
        return None
    if isinstance(record, dict) and record.get("instance") == inventory["instance"]:
        wid = record.get("windowId")
        if _identifier(wid) and any(row["windowId"] == wid for row in inventory["windows"]):
            return wid
    return None


def _launch_probe(url: str) -> None:
    # The running system browser routes this invocation through its process singleton.
    # Do not set a user data directory, change keychain flags or launch a test browser.
    if not _CHROME.is_file():
        raise UserError("chrome_not_installed", "launch")
    try:
        subprocess.Popen(
            [str(_CHROME), "--profile-directory=Default", url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise UserError("chrome_launch_failed", "launch") from exc


def _probe(before: dict, proof: dict) -> int:
    path = "/agent-browser/" + secrets.token_hex(20)
    seen = threading.Event()

    class Marker(BaseHTTPRequestHandler):
        timeout = _PROBE_TIMEOUT

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != path or self.headers.get("Host") != host:
                self.send_error(404)
                return
            body = b"Agent Browser - verifying the Default Chrome window."
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            seen.set()

    with _LoopbackServer(("127.0.0.1", 0), Marker) as server:
        host = f"127.0.0.1:{server.server_port}"
        url = f"http://{host}{path}"
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            _launch_probe(url)
            proof["probeIssued"] = True
            proof["probeReceived"] = seen.wait(_PROBE_TIMEOUT)
            deadline = time.monotonic() + 2
            while True:
                try:
                    match = _events("marker", instance=before["instance"], url=url)
                    break
                except UserError as exc:
                    if exc.code != "probe_missing" or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            wid, tid = match.get("windowId"), match.get("tabId")
            if not _identifier(wid) or not _identifier(tid) or tid in before["previousIds"]:
                raise UserError("probe_unverified", "match")
            proof.update(probeWindowId=wid, probeTabId=tid)
            previous = next((w["activeTabId"] for w in before["windows"] if w["windowId"] == wid), 0)
            cleared = _events(
                "cleanup", instance=before["instance"], url=url, windowId=wid, tabId=tid, previous=previous
            )
            if cleared.get("cleared") is not True or cleared.get("windowId") != wid:
                raise UserError("cleanup_unconfirmed", "cleanup")
            proof["probeCleared"] = True
            if not seen.is_set():
                raise UserError("probe_not_received", "verify")
            proof["probeReceived"] = True
            return wid
        finally:
            server.shutdown()
            worker.join()


def _setup(proof: dict) -> None:
    proof["profileDirectory"] = "Default"
    _DEFAULT.parent.mkdir(parents=True, exist_ok=True)
    with session_guard("chrome-apple-events:Default"):
        _bind_default(proof)


def _bind_default(proof: dict) -> None:
    before = _inventory(snapshot=True)
    wid = _cached_default(before)
    proof["reused"] = wid is not None
    if wid is None:
        wid = _probe(before, proof)
        after = _inventory()
        if after["instance"] != before["instance"] or not any(w["windowId"] == wid for w in after["windows"]):
            raise UserError("chrome_window_changed", "verify")
        _publish(_DEFAULT, json.dumps({"instance": after["instance"], "windowId": wid}), 0o600)
        if _cached_default(after) != wid:
            raise UserError("binding_unconfirmed", "verify")
    proof.update(defaultWindowId=wid, verified=True, evidencePath=str(_DEFAULT), check=_CHECK)


def _tabs(wid: int, domains: DomainAllowlist) -> list[dict]:
    result = _events("tabs", windowId=wid)
    rows = result.get("tabs")
    if result.get("windowId") != wid or not isinstance(rows, list):
        raise UserError("invalid_tabs", "tabs")
    tabs, found = [], set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or not _identifier(row.get("tabId"))
            or row["tabId"] in found
            or row.get("windowId") != wid
            or not isinstance(row.get("url"), str)
            or type(row.get("active")) is not bool
        ):
            raise UserError("invalid_tabs", "tabs")
        found.add(row["tabId"])
        if valid_url(row["url"]) and domains.check(row["url"])["allowed"]:
            tab = {k: row[k] for k in ("windowId", "tabId", "url", "active")}
            if isinstance(row.get("title"), str):
                tab["title"] = row["title"]
            tabs.append({**tab, "targetId": str(tab["tabId"])})
    return tabs


def _go(args, wid: int, proof: dict, domains: DomainAllowlist) -> None:
    if not domains.check(args.url)["allowed"]:
        raise UserError("policy_violation", "domain")
    url = args.url
    target = int(args.tab) if args.tab else 0
    if args.new_tab:
        parts = urlsplit(url)
        if not parts.path:
            url = parts._replace(path="/").geturl()
    proof.update(action="open" if args.new_tab else "focus")
    if target:
        proof["tabId"] = target
    result = _events(proof["action"], windowId=wid, tabId=target, url=url)
    if (
        not _identifier(result.get("tabId"))
        or target
        and result["tabId"] != target
        or result.get("windowId") != wid
        or result.get("front") is not True
        or result.get("opened") is not args.new_tab
    ):
        raise UserError("focus_unconfirmed", "verify")
    proof.update(tabId=result["tabId"], targetId=str(result["tabId"]), front=True, opened=args.new_tab)
    proof["desktop"] = {"app": "com.google.Chrome", "windowId": wid, "tabId": result["tabId"]}


def cmd_native(args) -> int:
    cmd = args.command
    proof = {"transport": "chrome-apple-events", "extensionRequired": False}
    try:
        if cmd == "setup":
            _setup(proof)
        elif cmd == "doctor":
            inventory = _inventory()
            proof["windows"] = inventory["windows"]
            if not proof["windows"]:
                raise UserError("no_regular_window", "inventory")
            if wid := _cached_default(inventory):
                proof["defaultWindowId"] = wid
        else:
            wid = int(args.window)
            proof["windowId"] = wid
            domains = DomainAllowlist(args.allow_domains.split(","))
            if cmd == "go":
                _go(args, wid, proof, domains)
            else:
                proof["tabs"] = _tabs(wid, domains)
        return emit(make(True, cmd, "System Chrome window verified", data=proof))
    except (UserError, OSError) as exc:
        error = (
            exc
            if isinstance(exc, UserError)
            else UserError("native_io_failed", "setup" if cmd == "setup" else "driver")
        )
        recovery: dict = {"command": _CHECK}
        if error.code == "automation_denied":
            recovery["action"] = "allow_chrome_automation"
        elif error.code in {"chrome_not_running", "no_regular_window"}:
            recovery["action"] = "open_regular_chrome_window"
        elif error.code == "unsupported_platform":
            recovery["action"] = "requires_macos"
        if proof.get("probeIssued") and not proof.get("probeCleared"):
            recovery["inspectProbe"] = True
        failure = {"error_class": error.code, "stage": error.stage, "recovery": recovery, "replay": False}
        return emit(make(False, cmd, error.code, data=proof, failure=failure))
