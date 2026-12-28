"""camoufox-desktop loaded and called by the real Hermes. Needs an Agent that has hermes_sdk.

Every call goes through Hermes' own plugin loader (``plugins.isolation: in_process``, as the agents run
it) and tool dispatch, with a stand-in ``camofox`` plugin and Camofox service. The point is the password
scrub: when a wrapper raises after the tool ran, Hermes gives the model the tool's raw result, so the
plugin must withhold the page itself.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

if os.environ.get("HERMES_AGENT_SRC"):
    sys.path.insert(0, os.environ["HERMES_AGENT_SRC"])

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "camoufox-desktop"
PASSWORD = "hunter2-typed"
READERS = ("browser_navigate", "browser_snapshot", "browser_console", "browser_vision", "browser_get_images")
STUB = f'''
import json
from . import camofox_client
RESULT = {{}}
def register(ctx):
    for name in {(*READERS, "browser_click")!r}:
        def handler(args, name=name, **kw):
            camofox_client.get_session(kw.get("task_id"))
            return RESULT["value"]
        ctx.register_tool(name=name, toolset="camofox", handler=handler,
                          schema={{"name": name, "description": name, "parameters": {{"type": "object", "properties": {{}}}}}})
'''
STUB_CLIENT = '''
_sessions = {}
def get_session(task_id):
    return _sessions.setdefault(task_id, {"user_id": "hermes-agent", "tab_id": "t1", "session_key": "k"})
'''


class Camofox(BaseHTTPRequestHandler):
    """One tab, with one password field."""

    def log_message(self, *_args):
        pass

    def reply(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply({"ok": True, "tabs": [{"tabId": "t1", "url": "https://x.test/login", "title": "Sign in"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.reply({"ok": True, "result": json.dumps({"values": [PASSWORD], "opaque": False})})


@unittest.skipUnless(importlib.util.find_spec("hermes_sdk"), "needs an Agent with hermes_sdk")
class RealHermesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix="camoufox-sdk-"))
        cls.addClassCleanup(shutil.rmtree, tmp, ignore_errors=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Camofox)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        plugins, home = tmp / "plugins", tmp / "home"
        shutil.copytree(PLUGIN, plugins / "camoufox-desktop", ignore=shutil.ignore_patterns("__pycache__"))
        (plugins / "camofox").mkdir()
        (plugins / "camofox" / "__init__.py").write_text(STUB, encoding="utf-8")
        (plugins / "camofox" / "camofox_client.py").write_text(STUB_CLIENT, encoding="utf-8")
        (plugins / "camofox" / "plugin.yaml").write_text(
            "name: camofox\nversion: 0.0.1\ndescription: stand-in\nkind: standalone\nprovides_tools:\n"
            + "".join(f"  - {name}\n" for name in (*READERS, "browser_click")), encoding="utf-8")
        home.mkdir()
        (home / "config.yaml").write_text(
            "plugins:\n  enabled: [camofox, camoufox-desktop]\n  isolation: in_process\n"
            "bot_desktop:\n  auto_start: false\n", encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            "HOME": str(tmp), "HERMES_HOME": str(home), "HERMES_BUNDLED_PLUGINS": str(plugins),
            "CAMOFOX_URL": f"http://127.0.0.1:{server.server_address[1]}", "CAMOFOX_CHECKPOINT_SECONDS": "0",
            "CAMOFOX_KEEPALIVE_SECONDS": "0"})
        env.start()
        cls.addClassCleanup(env.stop)
        for name in ("CAMOFOX_API_KEY", "CAMOFOX_USER_ID", "DISPLAY"):
            os.environ.pop(name, None)

        import model_tools
        from hermes_cli import plugins as core
        from bots.desktop import lease
        core.discover_plugins()
        cls.dispatch, cls.manager, cls.lease = staticmethod(model_tools.handle_function_call), core.get_plugin_manager(), lease
        cls.desktop = next(m for m in list(sys.modules.values()) if getattr(m, "HANDBACK_NOTE", None))
        cls.stub = next(m for n, m in list(sys.modules.items()) if n.endswith("camofox") and hasattr(m, "RESULT"))
        cls.desktop.tabs.SETTLE_SECONDS = 0

    def call(self, tool, page=""):
        self.stub.RESULT["value"] = json.dumps(
            {"success": True, "element_count": 2, "snapshot": f'- textbox "Password": {PASSWORD}\n- text: Welcome{page}'})
        out = self.dispatch(tool, {}, task_id="task-1", session_id="session-1")
        return out if isinstance(out, str) else json.dumps(out)

    def test_hermes_loads_everything_the_plugin_declares(self):
        loaded = self.manager._plugins["camoufox-desktop"]
        self.assertTrue(loaded.enabled, loaded.error)
        self.assertEqual({k for k, v in self.manager._hooks.items() if v},
                         {"pre_tool_call", "pre_llm_call", "on_session_end", "on_session_finalize",
                          "post_gateway_admission"})
        self.assertEqual([k for k, v in self.manager._middleware.items() if v], ["tool_execution"])

    def test_a_typed_password_is_masked_in_every_page_reading_tool(self):
        for tool in READERS:
            with self.subTest(tool=tool):
                out = self.call(tool)
                self.assertNotIn(PASSWORD, out)
                self.assertIn("Welcome", out)

    def test_any_failure_after_the_tool_ran_withholds_the_page(self):
        desk = self.desktop
        for owner, name in ((desk.tabs, "after_action"), (desk.tabs, "remember"),
                            (desk.password_scrub, "scrub_tool_output")):
            for tool in READERS:
                with self.subTest(fails=name, tool=tool), \
                        mock.patch.object(owner, name, side_effect=RuntimeError("boom")), \
                        self.assertLogs(desk.logger.name, level="WARNING"):
                    out = self.call(tool)
                    self.assertNotIn(PASSWORD, out)
                    self.assertNotIn("Welcome", out)
                    self.assertIn("password_scrub_failed", out)

    def test_a_result_hermes_can_only_show_in_part_is_scrubbed_too(self):
        self.stub.RESULT["value"] = {"_multimodal": True, "ratio": float("nan"),
                                      "content": [{"type": "text", "text": f"Password: {PASSWORD}"}]}
        out = self.dispatch("browser_vision", {}, task_id="task-1", session_id="session-1")
        self.assertNotIn(PASSWORD, str(out))
        self.assertIn("redacted-password", str(out))

    def test_browser_tools_are_refused_while_a_person_holds_the_screen(self):
        self.lease.acquire("viewer-1", reason="test")
        try:
            for tool in (*READERS, "browser_click"):
                with self.subTest(tool=tool):
                    out = self.call(tool)
                    self.assertIn("human_has_control", out)
                    self.assertNotIn("Welcome", out)
        finally:
            self.lease.release("viewer-1")
        self.assertIn("Welcome", self.call("browser_snapshot"))


if __name__ == "__main__":
    unittest.main()
