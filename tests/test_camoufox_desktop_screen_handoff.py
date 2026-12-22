"""camoufox-desktop's screen_handoff module (moved from the standalone screen-handoff plugin): the tool, the
automatic take-back hook, and the guard that keeps both registered exactly once while the standalone plugin
is still mounted and enabled. Driven against the stand-ins in test_camoufox_desktop_plugin."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_camoufox_desktop_plugin import PLUGIN, load_plugin  # noqa: E402


class Ctx:
    def __init__(self):
        self.tools, self.hooks = {}, {}

    def register_tool(self, **kw):
        self.tools[kw["name"]] = kw

    def register_hook(self, name, fn):
        self.hooks[name] = fn


class ScreenHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"HERMES_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CAMOFOX_URL", None)
        self.plugin, self.lease, self.runtime, patcher = load_plugin(Path(self.tmp.name))
        self.addCleanup(patcher.stop)
        self.mod = self.plugin.screen_handoff
        self.cfg = {"webapp": {"public_url": "https://agent.example.com"}}
        p = mock.patch.object(self.mod, "_config", lambda: self.cfg)
        p.start()
        self.addCleanup(p.stop)

    def call(self, **args):
        return json.loads(self.mod.handle_tool(args))

    def test_camoufox_desktop_registers_the_tool_and_hook_once_the_standalone_plugin_is_gone(self):
        ctx = Ctx()
        with mock.patch.object(self.mod, "standalone_plugin_active", return_value=False):
            self.plugin.register(ctx)
        self.assertEqual(ctx.tools["screen_handoff"]["toolset"], "browser")
        self.assertIs(ctx.tools["screen_handoff"]["handler"], self.mod.handle_tool)
        self.assertIs(ctx.hooks["post_gateway_admission"], self.mod.on_post_gateway_admission)

    def test_camoufox_desktop_leaves_both_to_a_mounted_enabled_standalone_plugin(self):
        ctx = Ctx()
        with mock.patch.object(self.mod, "standalone_plugin_active", return_value=True):
            self.plugin.register(ctx)
        self.assertNotIn("screen_handoff", ctx.tools)
        self.assertNotIn("post_gateway_admission", ctx.hooks)
        self.assertIn("browser_tabs", ctx.tools)

    def test_standalone_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            mounted, absent = Path(tmp) / "screen-handoff", Path(tmp) / "missing"
            mounted.mkdir()
            (mounted / "plugin.yaml").write_text("name: screen-handoff\n")
            on = {"plugins": {"enabled": ["camoufox-desktop", "screen-handoff"]}}
            self.assertTrue(self.mod.standalone_plugin_active(on, mounted))
            self.assertFalse(self.mod.standalone_plugin_active(on, absent))  # enabled but no longer mounted
            self.assertFalse(self.mod.standalone_plugin_active({"plugins": {"enabled": ["camoufox-desktop"]}}, mounted))
            self.assertFalse(self.mod.standalone_plugin_active(
                {"plugins": {"enabled": ["screen-handoff"], "disabled": ["screen-handoff"]}}, mounted))
            self.assertTrue(self.mod.standalone_plugin_active({}, mounted))  # unreadable config: never twice
        self.assertEqual(self.mod.STANDALONE_DIR, PLUGIN.resolve().parent / "screen-handoff")

    def test_link_starts_screen_and_returns_url(self):
        out = self.call(action="link", reason="Sign in")
        self.assertTrue(out["ok"])
        self.assertEqual(out["url"], "https://agent.example.com/")
        self.assertTrue(out["started"])
        self.assertTrue(self.runtime.is_running())
        self.assertIn("Take over to Sign in", out["instructions"])
        self.assertIn("Bots, then the bot", out["instructions"])

    def test_link_does_not_restart_a_running_screen(self):
        self.runtime.start()
        self.assertFalse(self.call(action="link")["started"])

    def test_screen_page_url_and_the_same_config_key(self):
        self.cfg["plugins"] = {"config": {"screen-handoff": {"url": "https://agent.example.com/screen"}}}
        out = self.call(action="link")
        self.assertEqual(out["url"], "https://agent.example.com/screen/")
        self.assertNotIn("Bots, then", out["instructions"])

    def test_link_without_https_url_fails_cleanly(self):
        for cfg in ({}, {"webapp": {"public_url": "http://agent.example.com"}}):
            self.cfg = cfg
            out = self.call(action="link")
            self.assertFalse(out["ok"])
            self.assertIn("webapp.public_url", out["error"])
        self.assertFalse(self.runtime.is_running())

    def test_status_take_back_and_unknown_action(self):
        out = self.call(action="status")
        self.assertEqual(out["lease"]["holder"], self.lease.AGENT)
        self.assertFalse(self.call(action="take_back")["changed"])
        self.lease.holder = self.lease.HUMAN
        self.assertTrue(self.call(action="take_back")["changed"])
        self.assertEqual(self.lease.get().holder, self.lease.AGENT)
        self.assertFalse(self.call(action="bogus")["ok"])

    def test_admission_hook_takes_control_back_respects_opt_out_and_never_raises(self):
        self.lease.holder = self.lease.HUMAN
        self.assertIsNone(self.mod.on_post_gateway_admission(platform="chat", message_id="1"))
        self.assertEqual(self.lease.get().holder, self.lease.AGENT)
        self.cfg["plugins"] = {"config": {"screen-handoff": {"auto_take_back": False}}}
        self.lease.holder = self.lease.HUMAN
        self.mod.on_post_gateway_admission()
        self.assertEqual(self.lease.get().holder, self.lease.HUMAN)
        with mock.patch.object(self.mod, "take_back", side_effect=RuntimeError("boom")):
            self.cfg = {}
            self.assertIsNone(self.mod.on_post_gateway_admission())

    def test_manifest_declares_the_tool_and_hook(self):
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("  - screen_handoff\n", manifest)
        self.assertIn("  - post_gateway_admission\n", manifest)

    def test_source_carries_no_deployment_identity(self):
        private = re.compile(r"pixsoul|kenthompson|westpac|deploy/screen-edge|sign in with google", re.I)
        self.assertIsNone(private.search((PLUGIN / "screen_handoff.py").read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
