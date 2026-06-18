from __future__ import annotations

import json
from typing import Any

from .windows_ps import run_pwsh


def chrome_visibility_state(*, port: int, visible: bool) -> dict[str, Any]:
    sw = 5 if visible else 0
    x = 0 if visible else -32000
    y = 0 if visible else -32000
    w = 1920
    h = 1080
    visible_literal = "True" if visible else "False"
    ok_expr = (
        "($vis -and $r.Left -ge 0 -and $r.Top -ge 0)" if visible else "(-not $vis) -or ($r.Left -le -30000 -and $r.Top -le -30000)"
    )
    ps = f"""
$src=@'
using System;
using System.Runtime.InteropServices;
public static class W {{
  [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd,int nCmdShow);
  [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr hWnd,int X,int Y,int nWidth,int nHeight,bool bRepaint);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
  public struct RECT {{ public int Left; public int Top; public int Right; public int Bottom; }}
}}
'@
Add-Type -TypeDefinition $src -ErrorAction SilentlyContinue
$p=Get-CimInstance Win32_Process | Where-Object {{$_.Name -eq 'chrome.exe' -and $_.CommandLine -like '*remote-debugging-port={port}*' -and $_.CommandLine -like '*chrome-for-testing*'}} | Select-Object -First 1
if($null -eq $p){{[Console]::Out.Write('{{"ok":false,"error":"managed Chrome process not found"}}'); exit 0}}
$proc=Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
if($null -eq $proc){{[Console]::Out.Write('{{"ok":false,"error":"managed Chrome process vanished"}}'); exit 0}}
$hwnd = $proc.MainWindowHandle
if($hwnd -eq 0) {{
  $script:found=[IntPtr]::Zero
  $cb=[W+EnumProc]{{ param($h,$l) $wpid=0; [W]::GetWindowThreadProcessId($h,[ref]$wpid)|Out-Null; if($wpid -eq [uint32]$p.ProcessId){{ $script:found=$h; return $false }}; return $true }}
  [W]::EnumWindows($cb,[IntPtr]::Zero) | Out-Null
  $hwnd=$script:found
}}
if($hwnd -eq 0 -or $hwnd -eq [IntPtr]::Zero){{[Console]::Out.Write('{{"ok":false,"error":"window handle not found"}}'); exit 0}}
[W]::ShowWindowAsync($hwnd,{sw}) | Out-Null
Start-Sleep -Milliseconds 200
$move = [W]::MoveWindow($hwnd,{x},{y},{w},{h},$true)
if ({visible_literal}) {{
  Start-Sleep -Milliseconds 150
  [W]::SetForegroundWindow($hwnd) | Out-Null
}}
$r = New-Object W+RECT
[W]::GetWindowRect($hwnd,[ref]$r) | Out-Null
$vis = [W]::IsWindowVisible($hwnd)
$ok = {ok_expr}
[Console]::Out.Write((@{{
  ok=$ok;
  pid=$p.ProcessId;
  visible={visible_literal};
  actualVisible=$vis;
  hwnd=('0x{{0:X}}' -f $hwnd.ToInt64());
  move=$move;
  rect=@{{
    left=$r.Left;
    top=$r.Top;
    right=$r.Right;
    bottom=$r.Bottom;
    width=($r.Right-$r.Left);
    height=($r.Bottom-$r.Top);
  }}
}} | ConvertTo-Json -Compress))
"""
    transport = run_pwsh(ps, timeout=15)
    stdout = str(transport.get("stdout") or "").strip()
    try:
        window = json.loads(stdout) if stdout else {}
    except Exception:
        window = {"ok": False, "error": "visibility command returned non-json", "stdout": stdout[:500]}
    ok = bool(transport.get("ok")) and bool(window.get("ok"))
    return {
        "ok": ok,
        "visible": window.get("visible"),
        "pid": window.get("pid"),
        "window": window,
        "transport": transport,
        "error": None
        if ok
        else (
            window.get("error")
            or transport.get("error")
            or transport.get("stderr")
            or "chrome visibility change failed"
        ),
    }
