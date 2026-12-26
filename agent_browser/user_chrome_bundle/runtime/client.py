"""Dependency-free adapter for any Python harness (preserves MCP content blocks)."""
import importlib.util
from pathlib import Path
import uuid

spec = importlib.util.spec_from_file_location("agent_browser_user_chrome_bridge", Path(__file__).with_name("bridge.py"))
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class BrowserClient:
    def __init__(self, session_id=None):
        self.session_id = session_id or "python-" + str(uuid.uuid4())

    @property
    def tools(self):
        return bridge.TOOLS

    def call(self, name, arguments=None):
        """Return MCP content/structuredContent. BridgeError is raised on failure."""
        return bridge.call_tool(name, arguments if arguments is not None else {}, self.session_id)

    def data(self, name, arguments=None):
        """Convenience for JSON tools; use call() for screenshot image blocks."""
        result = self.call(name, arguments)
        if "structuredContent" not in result:
            raise ValueError("This tool returned media; use call() to preserve content blocks.")
        return result["structuredContent"]
