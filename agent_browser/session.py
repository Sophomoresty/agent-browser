"""Session manager — multi-profile Chrome isolation with per-session state."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_SESSION_DIR = Path(os.environ.get("AB_SESSION_DIR", os.path.expanduser("~/.local/share/agent-browser/sessions")))
_MAX_SESSIONS = int(os.environ.get("AB_MAX_SESSIONS", "4"))
_BASE_PORT = 19221


@dataclass
class Session:
    name: str
    port: int
    profile_dir: str
    pid: int | None = None
    proxy: str | None = None
    created_at: float = field(default_factory=time.time)

    def is_alive(self) -> bool:
        if not self.pid:
            return False
        try:
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    f"Get-Process -Id {self.pid} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return str(self.pid) in result.stdout
        except Exception:
            return False

    def health_check(self) -> bool:
        import urllib.request

        try:
            resp = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=3)
            return resp.status == 200
        except Exception:
            return False


class SessionManager:
    """Manages multiple Chrome sessions with isolated profiles."""

    def __init__(self):
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()
        _SESSION_DIR.mkdir(parents=True, exist_ok=True)
        self._load_persisted()

    def _load_persisted(self):
        state_file = _SESSION_DIR / "sessions.json"
        if state_file.exists():
            try:
                data = json.loads(state_file.read_text())
                for s in data.get("sessions", []):
                    session = Session(**s)
                    if session.health_check():
                        self._sessions[session.name] = session
            except Exception:
                pass

    def _persist(self):
        state_file = _SESSION_DIR / "sessions.json"
        data = {"sessions": [asdict(s) for s in self._sessions.values()]}
        state_file.write_text(json.dumps(data, indent=2))

    def create(self, name: str, *, proxy: str | None = None, profile_dir: str | None = None) -> Session:
        with self._lock:
            if name in self._sessions:
                return self._sessions[name]
            if len(self._sessions) >= _MAX_SESSIONS:
                raise RuntimeError(f"Max sessions ({_MAX_SESSIONS}) reached. Destroy one first.")

            port = self._next_port()
            if not profile_dir:
                from agent_browser.config import WINDOWS_HOME

                profile_dir = str(WINDOWS_HOME / "AppData" / "Local" / f"CodexChrome-{name}")

            chrome_exe = self._find_chrome()
            args = [
                chrome_exe,
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--remote-allow-origins=*",
                "--disable-blink-features=AutomationControlled",
                "--window-size=1920,1080",
                "--window-position=100,100",
            ]
            if proxy is None:
                from agent_browser.proxy import DEFAULT_PROXY

                proxy = DEFAULT_PROXY
            if proxy:
                args.append(f"--proxy-server={proxy}")
            args.append("about:blank")

            subprocess.run(["cmd.exe", "/c", "start", "/b", "", *args], capture_output=True, text=True, timeout=10)

            pid = self._find_chrome_pid(port)
            session = Session(name=name, port=port, profile_dir=profile_dir, pid=pid, proxy=proxy)

            deadline = time.time() + 10
            while time.time() < deadline:
                if session.health_check():
                    break
                time.sleep(0.5)

            self._sessions[name] = session
            self._persist()
            return session

    def get(self, name: str) -> Session | None:
        return self._sessions.get(name)

    def get_default(self) -> Session:
        if "default" not in self._sessions:
            return Session(name="default", port=_BASE_PORT, profile_dir="", pid=None)
        return self._sessions["default"]

    def destroy(self, name: str) -> bool:
        with self._lock:
            session = self._sessions.pop(name, None)
            if not session:
                return False
            if session.pid and session.is_alive():
                try:
                    subprocess.run(
                        [
                            "powershell.exe",
                            "-NoProfile",
                            "-Command",
                            f"Stop-Process -Id {session.pid} -Force -ErrorAction SilentlyContinue",
                        ],
                        capture_output=True,
                        timeout=5,
                    )
                except Exception:
                    pass
            self._persist()
            return True

    def list_sessions(self) -> list[dict[str, Any]]:
        result = []
        for s in self._sessions.values():
            d = asdict(s)
            d["alive"] = s.is_alive()
            d["healthy"] = s.health_check()
            result.append(d)
        return result

    def _next_port(self) -> int:
        used = {s.port for s in self._sessions.values()}
        port = _BASE_PORT + 2
        while port in used:
            port += 2
        return port

    def _find_chrome(self) -> str:
        candidates = [
            os.path.expanduser("~/.local/share/agent-browser-cli/chrome-for-testing/chrome-win64/chrome.exe"),
            "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
        ]
        import glob

        cft = glob.glob(
            os.path.expanduser("~/.local/share/agent-browser-cli/chrome-for-testing/*/chrome-win64/chrome.exe")
        )
        if cft:
            candidates = cft + candidates
        for path in candidates:
            wsl_path = path
            if path.startswith("C:"):
                wsl_path = "/mnt/c" + path[2:].replace("\\", "/")
            if os.path.exists(wsl_path):
                return path
        return "chrome.exe"

    def _find_chrome_pid(self, port: int) -> int | None:
        try:
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    f"(Get-Process chrome -ErrorAction SilentlyContinue | Where-Object {{$_.CommandLine -like '*--remote-debugging-port={port}*'}}).Id",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            pid_str = result.stdout.strip()
            if pid_str and pid_str.isdigit():
                return int(pid_str)
        except Exception:
            pass
        return None


_manager: SessionManager | None = None


def get_session_manager() -> SessionManager:
    global _manager
    if _manager is None:
        _manager = SessionManager()
    return _manager
