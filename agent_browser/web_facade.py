"""One Agent Browser interface for user Chrome with verified leases."""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import shlex
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from . import state_db
from . import user_chrome as chrome
from .config import ARTIFACT_DIR, SESSION_ID, STATE_DIR
from .context_store import session_guard
from .envelope import emit, make
from .user_chrome import UserError
from .user_chrome_bundle.install import user_chrome_home

_OPTIONS = {
    "doctor": ["--windows"],
    "go": ["--tab", "--active", "--allow-user-navigation", "--new-tab", "--limit", "--task"],
    "look": ["--tab", "--limit", "--text"],
    "do": ["--tab", "--value"],
    "eval": ["--tab", "--timeout"],
    "fetch": ["--tab", "--max-chars"],
    "browser-cdp-command": ["--tab", "--params-json"],
    "screenshot": ["--tab", "--output", "-o", "--no-annotate"],
    "release": ["--tab", "--all", "--keep", "--close-created"],
    "web": ["--tag", "--trusted", "--out", "--chars", "--task"],
}
_CDP = {
    "Accessibility.getFullAXTree",
    "DOM.getDocument",
    "DOM.querySelector",
    "DOM.querySelectorAll",
    "DOM.getOuterHTML",
    "DOM.getBoxModel",
    "CSS.getComputedStyleForNode",
    "Page.getLayoutMetrics",
}
_COMMON = {"--user", "--profile", "--session-id", "--allow-domains", "--max-output", "--content-boundaries", "--jq"}
_GROUP_HINT = "For go --user, choose --task from the user's goal (1-32 non-sensitive characters). Reuse it across pages. Verify groupStatus and groupTitle."
_SENSITIVE_HOSTS = ("binance.com", "bnbstatic.com", "binance.cc")


def user_schema(command: str) -> dict:
    schema = {
        "transport": "agent-browser-user-chrome",
        "options": ["--user", "--profile", "--session-id", *_OPTIONS.get(command, [])],
    }
    if command in {"doctor", "list-tabs", "tabs", "go"}:
        from .native_chrome import NATIVE_OPTIONS

        schema["native"] = {
            "transport": "chrome-apple-events",
            "options": ["--user", "--native", *NATIVE_OPTIONS[command]],
        }
    if command == "go":
        schema["task"] = _GROUP_HINT
    if command == "do":
        schema["actions"] = ["click", "fill"]
    if command == "release":
        schema["cleanup"] = "Return borrowed tabs and close untouched session-created pages. --keep leaves pages open."
        schema["partial"] = (
            "On release_partial inspect failures and remainingIds with tabs before continuing. Never replay a submission."
        )
        schema["conflicts"] = [["--tab", "--all"], ["--all", "--close-created"], ["--keep", "--close-created"]]
    if command == "browser-cdp-command":
        schema["methods"] = sorted(_CDP)
    return schema


def validate_user_args(args, argv: list[str]) -> str:
    from .parser import USER_COMMANDS

    cmd = args.command
    if cmd not in USER_COMMANDS and cmd != "web" or args.label is not None:
        return "unsupported --user command or mixed Chrome routes"
    if args.profile is not None and not args.profile.strip():
        return "empty --profile"
    if args.tab is not None and not re.fullmatch(r"[1-9][0-9]{0,9}", args.tab):
        return "--user requires a positive numeric tab ID"
    if cmd == "release" and args.all and (args.tab or args.close_created):
        return "use --all without --tab or --close-created"
    allowed = _COMMON.union(_OPTIONS.get(cmd, []))
    if getattr(args, "legacy_user_label", False):
        allowed.add("--label")
    for token in argv:
        if token == "--":
            break
        if token.startswith("--") and token.partition("=")[0] not in allowed:
            return "unsupported --user option, see agent-browser schema " + cmd
    if cmd == "go" or cmd == "web" and args.web_command == "open":
        if args.task_name is not None:
            from .user_chrome_bundle.runtime.bridge import normalize_task_name

            try:
                args.task_name = normalize_task_name(args.task_name)
            except ValueError as exc:
                return str(exc)
        if not chrome.valid_url(args.url):
            return "expected http(s) URL without credentials"
        if (args.active or getattr(args, "allow_user_navigation", False)) and not args.tab:
            return "confirm an explicit --tab for --active or --allow-user-navigation"
    if cmd == "look" and (args.selector is not None or args.depth):
        return "--user look supports --text or interactive refs"
    if cmd == "do":
        count = (args.positional_value is not None) + (args.value is not None)
        if (
            not re.fullmatch("@e[0-9]+", args.ref or "")
            or args.action not in {"click", "fill"}
            or count != int(args.action == "fill")
        ):
            return "use @eN click or @eN fill with one value"
    if cmd == "fetch" and (not chrome.valid_url(args.url) or not 1 <= args.max_chars <= 200000):
        return "use a same-origin http(s) URL and 1-200000 characters"
    if cmd == "eval" and not 0.1 <= args.timeout <= 30:
        return "--user eval timeout must be between 0.1 and 30 seconds"
    if cmd == "browser-cdp-command" and args.method not in _CDP:
        return "unsupported --user CDP method, see agent-browser schema browser-cdp-command"
    if cmd == "web" and (
        args.web_command == "read"
        and args.chars < 1
        or args.web_command == "click"
        and not args.text.strip()
        or args.web_command == "fill"
        and not args.match.strip()
    ):
        return "invalid web arguments"
    return ""


def _is_sensitive(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in _SENSITIVE_HOSTS)


def _find(els: list[dict], text: str, tag: str | None) -> dict | None:
    want = text.casefold().strip()
    matches = [
        e
        for e in els
        if (not tag or e.get("tag") == tag)
        and want
        and any(want in str(e.get(k) or "").casefold() for k in ("name", "placeholder", "ariaLabel"))
    ]
    if len(matches) > 1:
        raise UserError("ambiguous_element", "match")
    return matches[0] if matches else None


def _save_image(result: dict, output: str | None) -> dict:
    try:
        payload = base64.b64decode(result["image"], validate=True)
        if not payload.startswith(b"\x89PNG\r\n\x1a\n") or not payload.endswith(b"IEND\xaeB\x60\x82"):
            raise ValueError
    except (TypeError, ValueError, KeyError, binascii.Error) as exc:
        raise UserError("invalid_image", "screenshot") from exc
    path = (
        Path(output).expanduser().absolute()
        if output
        else ARTIFACT_DIR / SESSION_ID / f"user-{secrets.token_hex(6)}.png"
    )
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(payload)
            out.flush()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    return {"path": str(path), "bytes": len(payload)}


class UserPage:
    def __init__(self, pid: str, proof: dict):
        self.pid = pid
        self.proof = proof
        self.state = state_db.user_state()
        self.leases = self.state.setdefault("profiles", {}).setdefault(pid, {})
        self.tid = 0
        self.url = ""
        self.lease: dict = {}

    def save(self):
        state_db.write_session_state(state_db.USER_CHROME_STATE_KIND, self.state)

    def inventory(self):
        rows, live = chrome.inventory(self.pid)
        # A list of web pages alone cannot prove that a lease went away. A tab
        # could be on a non-web URL, or the extension could be an older build.
        if live is not None and (stale := set(self.leases) - {str(t) for t in live}):
            for tid in stale:
                del self.leases[tid]
            self.save()
        return rows

    def bind(self, tid: int):
        self.tid = tid
        self.lease = self.leases.get(str(tid), {})
        self.proof.update(tabId=tid, targetId=str(tid))

    def open(self, args):
        pinned = args.tab
        rows = self.inventory() if self.leases else {}
        if not pinned and not getattr(args, "new_tab", False):
            digest = chrome.url_digest(args.url)
            matches = [
                tid
                for tid, lease in self.leases.items()
                if lease.get("urlDigest") == digest
                and (not args.task_name or rows.get(int(tid), {}).get("taskName") == args.task_name)
            ]
            if len(matches) > 1:
                raise UserError("tab_required", "target")
            pinned = matches[0] if matches else None
        if pinned:
            self.proof.update(tabId=int(pinned), targetId=pinned)
        result = chrome.open_tab(self.pid, args, pinned, self.leases.get(pinned, {}))
        tid = chrome.record_lease(self.leases, result, pinned, args.active)
        self.bind(tid)
        self.url = result["expectedUrl"]
        self.save()
        self.proof.update(acquired=True, created=result["created"], url=self.url)
        self.proof.update(chrome.fields(result, "taskName", "groupTitle", "groupId", "groupStatus"))
        prefix = f"br --session-id {shlex.quote(SESSION_ID)} --user --profile {shlex.quote(self.pid)}"
        self.proof["cleanup"] = {
            "command": f"{prefix} release --tab {tid}",
            "finish": f"{prefix} release --all",
            "verify": f"{prefix} tabs",
        }
        if args.task_name or "taskName" in result:
            status = result.get("groupStatus")
            if (args.task_name and result.get("taskName") != args.task_name) or (
                status not in {"pinned", "user_group", "user_ungrouped"}
                and not (
                    status == "grouped"
                    and type(result.get("groupId")) is int
                    and result["groupId"] >= 0
                    and isinstance(result.get("groupTitle"), str)
                    and result["groupTitle"].strip()
                )
            ):
                raise UserError("group_unconfirmed", "open")

    def select(self, args, action: str):
        if not args.tab and len(self.leases) != 1:
            raise UserError("tab_required" if self.leases else "lease_required", "target")
        self.bind(int(args.tab or next(iter(self.leases))))
        if action == "release":
            return
        if not self.lease:
            raise UserError("lease_required", "target")
        if self.lease.get("pending") and action not in {"look", "read", "state", "shot", "screenshot"}:
            raise UserError("inspect_before_retry", "target")
        try:
            self.url = chrome.check_target(chrome.tabs(self.pid).get(self.tid), self.lease)
        except UserError:
            self.lease["refs"] = {}
            self.save()
            raise

    def release(self, close: bool | None):
        result = chrome.release_tab(self.pid, self.tid, self.lease, close)
        self.leases.pop(str(self.tid), None)
        self.save()
        self.proof.update(result)

    def op(self, method: str, **params) -> dict:
        url = self.url
        mutable = method in {"fill", "click", "evaluate"}
        if mutable or method == "snapshot":
            self.lease["refs"] = {}
            if mutable:
                self.lease["pending"] = method
            self.save()
        result = chrome.call(method, profileId=self.pid, tabId=self.tid, expectedUrl=url, **params)
        tab = result.get("tab")
        if not isinstance(tab, dict) or tab.get("id") != self.tid:
            raise UserError("target_unconfirmed", method)
        if result.get("expectedUrl") != url or tab.get("url") != url or result.get("url", url) != url:
            raise UserError("url_changed", method)
        return result

    def confirm(self, action: str):
        self.lease.pop("pending", None)
        self.proof["confirmed"] = action
        self.save()

    def snapshot(self, limit: int, *, text: bool = False):
        snap = self.op("snapshot", maxChars=max(100, min(40000, limit)) if text else 100)
        elements = snap.get("elements")
        if not isinstance(elements, list) or not isinstance(snap.get("text"), str):
            raise UserError("invalid_snapshot", "snapshot")
        self.proof.update(url=self.url, title=snap.get("title") or "")
        if text:
            self.proof.update(text=snap["text"][:limit], truncated=len(snap["text"]) >= min(40000, limit))
        else:
            refs = []
            seq = self.state.get("seq", 0)
            for item in elements[:limit]:
                if not isinstance(item, dict) or not isinstance(item.get("ref"), str) or not item["ref"]:
                    raise UserError("invalid_ref", "snapshot")
                seq += 1
                ref = f"@e{seq}"
                self.lease["refs"][ref] = item["ref"]
                refs.append(
                    {"ref": ref, **chrome.fields(item, "name", "tag", "role", "type", "href", "disabled", "checked")}
                )
            self.state["seq"] = seq
            self.proof.update(refs=refs, counts={"refs": len(elements), "returned": len(refs)})
            if len(elements) > limit or snap.get("truncated"):
                self.proof["truncated"] = True
        self.lease.pop("pending", None)
        self.save()

    def action(self, action: str, ref: str, value: str | None = None):
        if not ref:
            raise UserError("stale_ref", "resolve")
        result = self.op(action, ref=ref, **({"value": value} if action == "fill" else {}))
        if action == "click" and isinstance(result.get("openedTab"), dict):
            tid = chrome.record_lease(self.leases, result["openedTab"])
            self.proof["openedTab"] = {
                "tabId": tid,
                "targetId": str(tid),
                "url": result["openedTab"]["expectedUrl"],
                "created": result["openedTab"]["created"],
                **chrome.fields(result["openedTab"], "taskName", "groupTitle", "groupId", "groupStatus"),
            }
        elif result.get("clicked" if action == "click" else "filled") is not True:
            raise UserError(action + "_unconfirmed", action)
        self.confirm(action)

    def legacy_action(self, args):
        action = args.web_command
        if action == "click" and _is_sensitive(self.url) and not args.trusted:
            # Preserve the existing DOM-only policy for legacy web click. Reject ambiguous matches.
            self.proof["mode"] = "dom"
            expr = (
                "(()=>{const want=" + json.dumps(args.text.lower()) + ",tag=" + json.dumps(args.tag) + ";"
                "const matches=[...document.querySelectorAll('button,a,[role=button]')].filter(e=>"
                "(!tag||tag===e.localName)&&((e.innerText||'')+' '+(e.getAttribute('aria-label')||''))"
                ".toLowerCase().includes(want));if(matches.length!==1||matches[0].disabled)return false;"
                "matches[0].click();return true})()"
            )
            if self.op("evaluate", expression=expr).get("value") is not True:
                raise UserError("click_unconfirmed", "click")
            self.confirm(action)
            return
        snap = self.op("snapshot", maxChars=100)
        if not isinstance(snap.get("elements"), list) or snap.get("truncated"):
            raise UserError("incomplete_snapshot", "snapshot")
        name, tag = (args.text, args.tag) if action == "click" else (args.match, "input")
        match = _find(snap["elements"], name, tag)
        if not match:
            raise UserError("element_not_found", "match")
        self.action(action, match.get("ref", ""), getattr(args, "value", None))
        if action == "click":
            self.proof["mode"] = "trusted"

    def run(self, args, action: str):
        from .security import check_domain

        if action == "release" and getattr(args, "all", False):
            receipt = chrome.release_all(self.pid, keep=args.keep)
            self.proof.update(receipt)
            if not receipt["verified"]:
                for tid in receipt["releasedIds"]:
                    self.leases.pop(str(tid), None)
                self.save()
                raise UserError("release_partial", "release")
            self.leases.clear()
            self.save()
            return
        if action in {"go", "open"}:
            self.open(args)
        else:
            self.select(args, action)
        if action == "release":
            self.release(
                True if getattr(args, "close_created", False) else False if getattr(args, "keep", False) else None
            )
            return
        if args.allow_domains and not check_domain(self.url, args.allow_domains.split(","))["allowed"]:
            raise UserError("policy_violation", "domain")
        if action in {"open", "state"}:
            self.proof["url"] = self.url
        elif action in {"go", "look", "read"}:
            self.snapshot(
                args.chars if action == "read" else args.limit, text=action == "read" or getattr(args, "text", False)
            )
        elif action == "do":
            value = args.value if args.value is not None else args.positional_value
            self.action(args.action, self.lease["refs"].get(args.ref, ""), value)
        elif action in {"click", "fill"}:
            self.legacy_action(args)
        elif action == "eval":
            result = self.op("evaluate", expression=args.expression, timeoutMs=int(getattr(args, "timeout", 20) * 1000))
            if "value" not in result:
                raise UserError("eval_unconfirmed", "evaluate")
            self.proof["value"] = result["value"]
            self.confirm(action)
        elif action == "fetch":
            source, target = urlsplit(self.url), urlsplit(args.url)
            if (source.scheme, source.netloc.lower()) != (target.scheme, target.netloc.lower()):
                raise UserError("origin_mismatch", "fetch")
            expr = (
                "fetch(" + json.dumps(args.url) + ",{mode:'same-origin',credentials:'same-origin',redirect:'error'})"
                ".then(async r=>({ok:r.ok,status:r.status,url:r.url,text:(await r.text()).slice(0,"
                + str(args.max_chars)
                + ")}))"
            )
            response = self.op("evaluate", expression=expr, timeoutMs=20000).get("value")
            if not isinstance(response, dict) or response.get("ok") is not True:
                raise UserError("fetch_failed", "fetch")
            self.proof.update(response=response)
            self.confirm("fetch")
        elif action == "browser-cdp-command":
            from .commands.cdp_cmds import _load_params

            params = _load_params(args.params_json)
            if params is None:
                raise UserError("invalid_params", "cdp")
            result = self.op("cdp", cdpMethod=args.method, params=params)
            if result.get("exceptionDetails"):
                raise UserError("cdp_failed", "cdp")
            self.proof["result"] = {k: v for k, v in result.items() if k not in {"tab", "expectedUrl"}}
        elif action in {"screenshot", "shot"}:
            self.proof.update(_save_image(self.op("screenshot"), args.out if action == "shot" else args.output))
        else:
            raise UserError("unsupported_command", "routing")


def _failure(phase: str, proof: dict, exc: UserError) -> int:
    recovery = "br --user doctor"
    if "profileId" in proof:
        prefix = f"br --session-id {SESSION_ID} --user --profile {shlex.quote(proof['profileId'])}"
        recovery = prefix + " tabs"
        if "tabId" in proof and exc.code in {
            "stale_ref",
            "inspect_before_retry",
            "invalid_snapshot",
            "fill_unconfirmed",
            "click_unconfirmed",
            "element_not_found",
            "element_unavailable",
            "ambiguous_element",
        }:
            recovery = f"{prefix} look --tab {proof['tabId']}"
    steps = {"command": recovery}
    if exc.code == "bridge_missing":
        steps["command"] = "agent-browser setup"
    elif exc.code == "extension_reload_required":
        steps.update(
            command="br setup", action="reload_extension", settingsUrl="chrome://extensions/", verify="br doctor --user"
        )
    elif exc.code in {"no_profile", "profile_offline", "profile_paused", "broker_offline"}:
        steps.update(
            action="check_extension",
            settingsUrl="chrome://extensions",
            extensionPath=str(user_chrome_home() / "extension"),
        )
    failure = {"error_class": exc.code, "stage": exc.stage, "recovery": steps}
    if exc.stage in {"click", "fill", "evaluate", "open", "release", "verify_release"}:
        failure["replay"] = False
    return emit(make(False, phase, exc.code, data={**proof, **exc.details}, failure=failure))


def cmd_web(args) -> int:
    action = getattr(args, "web_command", None) or args.command
    phase = f"web.{action}" if args.command == "web" else args.command
    proof: dict = {"scope": "user", "transport": "agent-browser-user-chrome", "sessionId": SESSION_ID}
    if action == "doctor":
        from .user_chrome_windows import WINDOW_CHECK, check_windows

        if getattr(args, "windows", False):
            return check_windows(proof)
        if sys.platform == "darwin":
            proof["windowCheck"] = WINDOW_CHECK
            proof["nativeWindowCheck"] = "br doctor --user --native"
    try:
        rows = chrome.profiles()
        if action in {"doctor", "bridge-health"}:
            proof.update(profiles=rows, registered=len(rows), ready=sum(chrome.ready(p) for p in rows))
            if args.profile is not None or not proof["ready"]:
                proof["profileId"] = chrome.select_profile(rows, args.profile)
            proof["profileRequired"] = proof["ready"] > 1
            proof["tabGroups"] = _GROUP_HINT
        else:
            pid = chrome.select_profile(rows, args.profile)
            proof["profileId"] = pid
            if getattr(args, "task_name", None):
                version = next(p.get("version", "") for p in rows if p["id"] == pid)
                if re.match(r"^3\.[01]\.", version):
                    raise UserError("extension_reload_required", "open")
            STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            with session_guard():
                page = UserPage(pid, proof)
                if action in {"tabs", "list-tabs"}:
                    proof["tabs"] = chrome.public_tabs(page.inventory())
                    proof["leases"] = list(page.leases)
                else:
                    page.run(args, action)
    except UserError as exc:
        return _failure(phase, proof, exc)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        return _failure(phase, proof, UserError("state_or_protocol_error", "local", cause=type(exc).__name__))
    return emit(make(True, phase, "ok", data=proof))
