"""Snapshot diff: compare two snapshots or two URLs."""

from __future__ import annotations

import argparse
from typing import Any

from agent_browser.commands.interaction import _build_filter_opts
from agent_browser.commands.page import page_snapshot, select_tab
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, make
from agent_browser.state import events_since


def _snapshot_for_url(port: int, url: str, args: argparse.Namespace) -> dict[str, Any]:
    selected = select_tab(port, url=url, open_new=True)
    if not selected.get("ok"):
        return {"ok": False, "error": selected.get("error")}
    import time

    time.sleep(1.0)
    tab = selected["tab"]
    filter_opts = _build_filter_opts(args)
    snap = page_snapshot(port, tab["id"], mode="all", limit=160, filter_opts=filter_opts)
    return snap


def _diff_snapshots(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    b_snap = before.get("snapshot", {})
    a_snap = after.get("snapshot", {})

    b_refs = {r.get("ref"): r for r in (b_snap.get("refs") or []) if isinstance(r, dict)}
    a_refs = {r.get("ref"): r for r in (a_snap.get("refs") or []) if isinstance(r, dict)}

    added = [r for ref, r in a_refs.items() if ref not in b_refs]
    removed = [r for ref, r in b_refs.items() if ref not in a_refs]
    changed = []
    for ref in set(b_refs) & set(a_refs):
        if b_refs[ref].get("text") != a_refs[ref].get("text"):
            changed.append(
                {"ref": ref, "before": b_refs[ref].get("text", "")[:80], "after": a_refs[ref].get("text", "")[:80]}
            )

    b_counts = b_snap.get("counts", {})
    a_counts = a_snap.get("counts", {})

    return {
        "url_before": b_snap.get("url"),
        "url_after": a_snap.get("url"),
        "url_changed": b_snap.get("url") != a_snap.get("url"),
        "refs_added": len(added),
        "refs_removed": len(removed),
        "refs_text_changed": len(changed),
        "element_delta": int(a_counts.get("refs", 0)) - int(b_counts.get("refs", 0)),
        "text_length_delta": int(a_counts.get("textLength", 0)) - int(b_counts.get("textLength", 0)),
        "added": added[:20],
        "removed": removed[:20],
        "changed": changed[:20],
    }


def cmd_diff(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    before_seq = getattr(args, "before_seq", 0)
    after_seq = getattr(args, "after_seq", 0)
    url1 = getattr(args, "url1", None)
    url2 = getattr(args, "url2", None)

    if url1 and url2:
        snap1 = _snapshot_for_url(port, url1, args)
        snap2 = _snapshot_for_url(port, url2, args)
        if not snap1.get("ok"):
            return emit(make(False, "diff", f"failed to snapshot url1: {url1}", data=snap1), compact=args.compact)
        if not snap2.get("ok"):
            return emit(make(False, "diff", f"failed to snapshot url2: {url2}", data=snap2), compact=args.compact)
        diff_result = _diff_snapshots(snap1, snap2)
        return emit(make(True, "diff", "cross-URL diff completed", data=diff_result), compact=args.compact)

    if before_seq and after_seq:
        events = events_since(0)
        before_event = next((e for e in events if e.get("seq") == before_seq), None)
        after_event = next((e for e in events if e.get("seq") == after_seq), None)
        if not before_event or not after_event:
            return emit(
                make(
                    False,
                    "diff",
                    "seq events not found",
                    data={"before_seq": before_seq, "after_seq": after_seq, "total_events": len(events)},
                ),
                compact=args.compact,
            )
        diff_result = {
            "before_seq": before_seq,
            "after_seq": after_seq,
            "before_url": (before_event.get("data") or {}).get("url"),
            "after_url": (after_event.get("data") or {}).get("url"),
            "note": "seq-based diff compares event metadata only; use --url1/--url2 for full snapshot diff",
        }
        return emit(make(True, "diff", "seq diff completed", data=diff_result), compact=args.compact)

    return emit(make(False, "diff", "provide --url1/--url2 or --before-seq/--after-seq", data={}), compact=args.compact)
