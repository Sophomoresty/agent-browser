"""Vault commands: add, remove, list, login, export, import."""

from __future__ import annotations

import argparse
from pathlib import Path

from agent_browser.envelope import emit, make
from agent_browser.security import AuthVault


def cmd_vault(args: argparse.Namespace) -> int:
    vault = AuthVault()
    cmd = getattr(args, "vault_command", "")

    if cmd == "add":
        result = vault.add(args.name, args.username, args.password)
        return emit(
            make(True, "vault", f"credential stored: {args.name}", data={"name": args.name, "stored": True}),
            compact=args.compact,
        )

    if cmd == "remove":
        result = vault.remove(args.name)
        return emit(
            make(
                result["ok"],
                "vault",
                f"credential {'removed' if result['ok'] else 'not found'}: {args.name}",
                data=result,
            ),
            compact=args.compact,
        )

    if cmd == "list":
        names = vault.list_names()
        return emit(
            make(True, "vault", f"{len(names)} credentials stored", data={"names": names, "count": len(names)}),
            compact=args.compact,
        )

    if cmd == "export":
        fmt = getattr(args, "format", "env")
        names = vault.list_names()
        lines = []
        for name in names:
            cred = vault.get(name)
            if cred:
                if fmt == "env":
                    safe_name = name.upper().replace("-", "_").replace(".", "_")
                    lines.append(f"{safe_name}_USER={cred['username']}")
                    lines.append(f"{safe_name}_PASS={cred['password']}")
                elif fmt == "json":
                    import json

                    lines.append(json.dumps({"name": name, **cred}))
        output = "\n".join(lines)
        out_file = getattr(args, "output", None)
        if out_file:
            Path(out_file).write_text(output + "\n")
            return emit(
                make(
                    True,
                    "vault.export",
                    f"exported {len(names)} credentials to {out_file}",
                    data={"path": out_file, "count": len(names)},
                ),
                compact=args.compact,
            )
        return emit(
            make(
                True, "vault.export", f"exported {len(names)} credentials", data={"output": output, "count": len(names)}
            ),
            compact=args.compact,
        )

    if cmd == "import":
        source = getattr(args, "source", "")
        if not source or not Path(source).exists():
            return emit(make(False, "vault.import", f"file not found: {source}"), compact=args.compact)
        content = Path(source).read_text()
        imported = 0
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip("'\"")
                if key.endswith("_PASS"):
                    name = key[:-5].lower().replace("_", "-")
                    vault.add(name, "", val)
                    imported += 1
                elif key.endswith("_USER"):
                    name = key[:-5].lower().replace("_", "-")
                    existing = vault.get(name) or {}
                    vault.add(name, val, existing.get("password", ""))
                    imported += 1
        return emit(
            make(
                True,
                "vault.import",
                f"imported {imported} entries from {source}",
                data={"source": source, "imported": imported},
            ),
            compact=args.compact,
        )

    if cmd == "login":
        cred = vault.get(args.name)
        if not cred:
            return emit(
                make(False, "vault", f"credential not found: {args.name}", data={"name": args.name}),
                compact=args.compact,
            )

        from agent_browser import cdp
        from agent_browser.commands.page import select_tab, wait_ready

        port = getattr(args, "port", 19222)
        url = getattr(args, "url", "")

        selected = select_tab(port, url=url, open_new=True)
        if not selected.get("ok"):
            return emit(make(False, "vault", "failed to open login page", data=selected), compact=args.compact)

        tab = selected["tab"]
        wait_ready(port, tab["id"], timeout=10.0, expected_url=url)

        import json

        fill_script = f"""
(() => {{
  const inputs = Array.from(document.querySelectorAll('input'));
  const user = inputs.find(i => i.type === 'text' || i.type === 'email' || i.name.match(/user|email|login/i));
  const pass = inputs.find(i => i.type === 'password');
  if (!user || !pass) return {{ok: false, error: 'login fields not found'}};
  user.focus(); user.value = {json.dumps(cred["username"])}; user.dispatchEvent(new Event('input', {{bubbles:true}}));
  pass.focus(); pass.value = {json.dumps(cred["password"])}; pass.dispatchEvent(new Event('input', {{bubbles:true}}));
  const btn = document.querySelector('button[type=submit],input[type=submit],[type=submit]');
  if (btn) btn.click();
  return {{ok: true, submitted: !!btn}};
}})()
"""
        result = cdp.eval_tab(port, tab["id"], fill_script, timeout=10)
        value = result.get("response", {}).get("result", {}).get("result", {}).get("value")
        ok = isinstance(value, dict) and value.get("ok")
        return emit(
            make(
                ok,
                "vault",
                "login attempted" if ok else "login failed",
                data={"name": args.name, "url": url, "result": value},
            ),
            compact=args.compact,
        )

    return emit(make(False, "vault", f"unknown vault command: {cmd}"), compact=args.compact)
