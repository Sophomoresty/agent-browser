"""Batch execution: run multiple commands with conditional logic, parallel fork, and variable passing."""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from agent_browser.envelope import emit, make


def cmd_batch(args: argparse.Namespace) -> int:
    commands_json = getattr(args, "commands", None)
    stop_on_error = getattr(args, "stop_on_error", True)

    commands: list[dict[str, Any]] = []
    if commands_json:
        try:
            commands = json.loads(commands_json)
        except json.JSONDecodeError as exc:
            return emit(
                make(False, "batch", f"invalid JSON: {exc}", data={"input": commands_json[:500]}), compact=args.compact
            )
    else:
        stdin_data = sys.stdin.read()
        if stdin_data.strip():
            try:
                commands = json.loads(stdin_data)
            except json.JSONDecodeError as exc:
                return emit(make(False, "batch", f"invalid stdin JSON: {exc}"), compact=args.compact)

    if not isinstance(commands, list) or not commands:
        return emit(
            make(False, "batch", "commands must be a non-empty JSON array", data={"type": type(commands).__name__}),
            compact=args.compact,
        )

    from agent_browser.cli import NEW_COMMANDS

    # Top-level --parallel runs every command concurrently (vs the per-spec
    # "parallel":[...] key which parallelizes one step's sub-commands).
    if getattr(args, "parallel", False):
        norm = [c if isinstance(c, dict) else {"cmd": c[0], "args": c[1:]} for c in commands]
        par_results = _run_parallel(norm, NEW_COMMANDS, {}, args)
        ok = all(r.get("ok") for r in par_results)
        return emit(
            make(
                ok,
                "batch",
                f"parallel batch: {sum(1 for r in par_results if r.get('ok'))}/{len(par_results)} ok",
                data={"parallel": True, "count": len(par_results), "results": par_results},
            ),
            compact=args.compact,
        )

    results: list[dict[str, Any]] = []
    variables: dict[str, Any] = {}
    failed = False
    start_time = time.time()

    for i, cmd_spec in enumerate(commands):
        if not isinstance(cmd_spec, dict):
            results.append({"index": i, "ok": False, "error": "command must be an object"})
            if stop_on_error:
                failed = True
                break
            continue

        if_prev_ok = cmd_spec.get("if_prev_ok")
        if if_prev_ok is not None:
            prev_ok = results[-1].get("ok", False) if results else True
            if if_prev_ok and not prev_ok:
                results.append({"index": i, "ok": True, "skipped": True, "reason": "if_prev_ok=true but prev failed"})
                continue
            if not if_prev_ok and prev_ok:
                results.append(
                    {"index": i, "ok": True, "skipped": True, "reason": "if_prev_ok=false but prev succeeded"}
                )
                continue

        if_var = cmd_spec.get("if_var")
        if if_var:
            var_name = if_var.get("name", "")
            var_op = if_var.get("op", "==")
            var_val = if_var.get("value")
            actual = variables.get(var_name)
            if not _check_condition(actual, var_op, var_val):
                results.append(
                    {"index": i, "ok": True, "skipped": True, "reason": f"if_var {var_name} {var_op} {var_val} not met"}
                )
                continue

        parallel_cmds = cmd_spec.get("parallel")
        if parallel_cmds and isinstance(parallel_cmds, list):
            parallel_results = _run_parallel(parallel_cmds, NEW_COMMANDS, variables, args)
            results.append(
                {
                    "index": i,
                    "ok": all(r.get("ok") for r in parallel_results),
                    "parallel": True,
                    "results": parallel_results,
                }
            )
            if not results[-1]["ok"] and stop_on_error:
                failed = True
                break
            continue

        cmd_name = cmd_spec.get("cmd") or cmd_spec.get("command") or ""
        cmd_args = cmd_spec.get("args", {})
        store_as = cmd_spec.get("store_as")

        cmd_args = _interpolate_vars(cmd_args, variables)

        if cmd_name not in NEW_COMMANDS:
            results.append({"index": i, "ok": False, "error": f"unknown command: {cmd_name}"})
            if stop_on_error:
                failed = True
                break
            continue

        result_data = _execute_single(i, cmd_name, cmd_args, NEW_COMMANDS, args)
        results.append(result_data)

        if store_as and result_data.get("ok"):
            envelope = result_data.get("envelope", {})
            variables[store_as] = envelope.get("data", envelope)

        if not result_data.get("ok") and stop_on_error:
            failed = True
            break

    elapsed = round(time.time() - start_time, 3)
    all_ok = not failed and all(r.get("ok") for r in results)
    data = {
        "total": len(commands),
        "executed": len(results),
        "passed": sum(1 for r in results if r.get("ok")),
        "failed": sum(1 for r in results if not r.get("ok")),
        "skipped": sum(1 for r in results if r.get("skipped")),
        "elapsed_sec": elapsed,
        "variables": {k: str(v)[:200] for k, v in variables.items()} if variables else None,
        "results": results,
    }
    return emit(
        make(
            all_ok,
            "batch",
            f"batch {'completed' if all_ok else 'failed'}: {data['passed']}/{data['total']} passed",
            data=data,
        ),
        compact=args.compact,
    )


def _execute_single(
    index: int, cmd_name: str, cmd_args: Any, new_commands: set, args: argparse.Namespace
) -> dict[str, Any]:
    from agent_browser.cli import build_parser

    argv = [cmd_name]
    if isinstance(cmd_args, dict):
        # Facade/positional commands take their main arg positionally, not as a flag.
        # Map the conventional first positional from a dict key so the natural
        # {"expression": "..."} / {"url": "..."} form works, not just list form.
        positional_key = {
            "eval": "expression",
            "go": "url",
            "fetch": "url",
            "do": "ref",
            "wait": "condition",
            "hook": "pattern",
            "look": None,
        }.get(cmd_name)
        remaining = dict(cmd_args)
        if positional_key and positional_key in remaining:
            argv.append(str(remaining.pop(positional_key)))
        for k, v in remaining.items():
            key = f"--{k.replace('_', '-')}"
            if isinstance(v, bool):
                if v:
                    argv.append(key)
            elif v is not None:
                argv.append(key)
                argv.append(str(v))
    elif isinstance(cmd_args, list):
        argv.extend(str(a) for a in cmd_args)

    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    try:
        # Redirect covers parse_args too: an argparse error otherwise writes its
        # error envelope straight to the real stdout and corrupts the batch JSON.
        with redirect_stdout(buf):
            parser = build_parser()
            parsed = parser.parse_args(["--compact", *argv])
            parsed.compact = True
            ret = int(parsed.func(parsed) or 0)
        output = buf.getvalue().strip()

        result_data: dict[str, Any] = {"index": index, "cmd": cmd_name, "exit_code": ret, "ok": ret == 0}
        if output:
            try:
                result_data["envelope"] = json.loads(output)
            except json.JSONDecodeError:
                result_data["raw_output"] = output[:2000]
        return result_data
    except SystemExit:
        return {"index": index, "cmd": cmd_name, "ok": False, "error": "command raised SystemExit"}
    except Exception as exc:
        return {"index": index, "cmd": cmd_name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _run_parallel(cmds: list[dict], new_commands: set, variables: dict, args: argparse.Namespace) -> list[dict]:
    results = [None] * len(cmds)

    def run_one(idx: int, spec: dict) -> dict:
        cmd_name = spec.get("cmd") or spec.get("command") or ""
        cmd_args = _interpolate_vars(spec.get("args", {}), variables)
        if cmd_name not in new_commands:
            return {"index": idx, "ok": False, "error": f"unknown command: {cmd_name}"}
        return _execute_single(idx, cmd_name, cmd_args, new_commands, args)

    with ThreadPoolExecutor(max_workers=min(len(cmds), 4)) as pool:
        futures = {pool.submit(run_one, i, spec): i for i, spec in enumerate(cmds)}
        for future in as_completed(futures):
            idx = futures[future]
            try:
                results[idx] = future.result()
            except Exception as exc:
                results[idx] = {"index": idx, "ok": False, "error": str(exc)}

    return [r for r in results if r is not None]


def _interpolate_vars(args: Any, variables: dict[str, Any]) -> Any:
    if not variables:
        return args
    if isinstance(args, str):
        for name, val in variables.items():
            placeholder = f"${{{name}}}"
            if placeholder in args:
                if isinstance(val, dict):
                    args = args.replace(placeholder, json.dumps(val))
                else:
                    args = args.replace(placeholder, str(val))
        return args
    if isinstance(args, dict):
        return {k: _interpolate_vars(v, variables) for k, v in args.items()}
    if isinstance(args, list):
        return [_interpolate_vars(item, variables) for item in args]
    return args


def _check_condition(actual: Any, op: str, expected: Any) -> bool:
    if op == "==":
        return actual == expected
    if op == "!=":
        return actual != expected
    if op == "exists":
        return actual is not None
    if op == "truthy":
        return bool(actual)
    return False
