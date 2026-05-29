"""Minimal jq-like JSON path filter for --jq flag on all commands."""

from __future__ import annotations

import json
import re
from typing import Any


class JqFilterError(Exception):
    pass


def apply_filter(data: Any, expr: str) -> Any:
    expr = expr.strip()
    if not expr or expr == ".":
        return data

    parts = _parse_pipe(expr)
    result = data
    for part in parts:
        result = _eval_part(result, part.strip())
    return result


def _parse_pipe(expr: str) -> list[str]:
    parts = []
    depth = 0
    current = ""
    for ch in expr:
        if ch == "(" or ch == "[":
            depth += 1
            current += ch
        elif ch == ")" or ch == "]":
            depth -= 1
            current += ch
        elif ch == "|" and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current:
        parts.append(current)
    return parts


def _eval_part(data: Any, part: str) -> Any:
    part = part.strip()

    if part == ".":
        return data

    if part == ".[]":
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return list(data.values())
        raise JqFilterError(f"Cannot iterate over {type(data).__name__}")

    select_match = re.match(r"^select\((.+)\)$", part)
    if select_match:
        return _eval_select(data, select_match.group(1))

    if part.startswith("."):
        return _eval_path(data, part)

    if part.startswith("[") and part.endswith("]"):
        return _eval_index(data, part)

    raise JqFilterError(f"Unsupported jq expression: {part}")


def _eval_path(data: Any, path: str) -> Any:
    tokens = _tokenize_path(path)
    result = data
    for token in tokens:
        if token == "[]":
            if isinstance(result, list):
                continue
            elif isinstance(result, dict):
                result = list(result.values())
            else:
                raise JqFilterError(f"Cannot iterate over {type(result).__name__}")
        elif token.startswith("[") and token.endswith("]"):
            idx_str = token[1:-1]
            if idx_str.isdigit() or (idx_str.startswith("-") and idx_str[1:].isdigit()):
                idx = int(idx_str)
                if isinstance(result, list):
                    result = result[idx]
                else:
                    raise JqFilterError(f"Cannot index {type(result).__name__}")
            else:
                raise JqFilterError(f"Invalid index: {token}")
        else:
            if isinstance(result, list):
                result = [item.get(token) if isinstance(item, dict) else None for item in result]
            elif isinstance(result, dict):
                result = result.get(token)
            else:
                return None
    return result


def _tokenize_path(path: str) -> list[str]:
    tokens = []
    i = 1 if path.startswith(".") else 0
    current = ""
    while i < len(path):
        ch = path[i]
        if ch == ".":
            if current:
                tokens.append(current)
                current = ""
        elif ch == "[":
            if current:
                tokens.append(current)
                current = ""
            try:
                bracket_end = path.index("]", i)
            except ValueError:
                raise JqFilterError(f"Unclosed bracket in path: {path}")
            tokens.append(path[i : bracket_end + 1])
            i = bracket_end
        else:
            current += ch
        i += 1
    if current:
        tokens.append(current)
    return tokens


def _eval_index(data: Any, part: str) -> Any:
    idx_str = part[1:-1]
    if isinstance(data, list):
        if idx_str.isdigit() or (idx_str.startswith("-") and idx_str[1:].isdigit()):
            return data[int(idx_str)]
    raise JqFilterError(f"Cannot apply {part} to {type(data).__name__}")


def _eval_select(data: Any, condition: str) -> Any:
    if not isinstance(data, list):
        raise JqFilterError("select() requires array input")

    match = re.match(r"(.+?)\s*(==|!=|>|<|>=|<=)\s*(.+)", condition)
    if not match:
        raise JqFilterError(f"Unsupported select condition: {condition}")

    field_expr, op, value_expr = match.group(1).strip(), match.group(2), match.group(3).strip()

    try:
        target_value = json.loads(value_expr)
    except json.JSONDecodeError:
        target_value = value_expr.strip('"').strip("'")

    results = []
    for item in data:
        item_value = _eval_path(item, field_expr) if field_expr.startswith(".") else item.get(field_expr)
        if _compare(item_value, op, target_value):
            results.append(item)
    return results


def _compare(a: Any, op: str, b: Any) -> bool:
    try:
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        if op == ">":
            return a > b
        if op == "<":
            return a < b
        if op == ">=":
            return a >= b
        if op == "<=":
            return a <= b
    except TypeError:
        return False
    return False


def format_output(data: Any) -> str:
    if isinstance(data, str):
        return data
    return json.dumps(data, ensure_ascii=False, indent=2)
