"""camoufox-desktop: the Bot Desktop glue around the official camofox plugin (HF-773).

The plugin is driven through its real hooks against small stand-ins for Hermes' lease, runtime and
registry modules, so these tests need no Hermes checkout: Take over blocks the camofox tools and
vault writes (and nothing else), a camofox call starts the screen and stamps activity, the first
turn after hand-back is told once, steering is registered, and the dock edit is idempotent.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "camoufox-desktop"
CORE_PANEL = """<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-panel" version="1.0">
  <property name="configver" type="int" value="2"/>
  <property name="panels" type="array">
    <value type="int" value="1"/>
    <value type="int" value="2"/>
    <property name="panel-2" type="empty">
      <property name="size" type="uint" value="44"/>
      <property name="plugin-ids" type="array"><value type="int" value="21"/><value type="int" value="22"/></property>
    </property>
  </property>
  <property name="plugins" type="empty">
    <property name="plugin-1" type="string" value="applicationsmenu"/>
    <property name="plugin-21" type="string" value="launcher"><property name="items" type="array"><value type="string" value="hermes.desktop"/></property></property>
  </property>
</channel>
"""


class FakeLease:
    AGENT = "agent"
    HUMAN = "human"

    class HumanHasControl(RuntimeError):
        pass

    def __init__(self):
        self.holder, self.epoch = self.AGENT, 1

    def get(self):
        return types.SimpleNamespace(holder=self.holder, epoch=self.epoch, since=None, reason=None)

    def release(self, who, unless_human=True):  # screen_handoff's take_back
        if self.holder == self.HUMAN and not unless_human:
            self.holder, self.epoch = self.AGENT, self.epoch + 1
        return self.get()

    def take_over(self):
        self.holder, self.epoch = self.HUMAN, self.epoch + 1

    def hand_back(self):
        self.holder, self.epoch = self.AGENT, self.epoch + 1

    def assert_agent_may_act(self):
        if self.holder == self.HUMAN:
            raise self.HumanHasControl("A human has taken over this desktop.")
        return self.get()


class FakeRuntime:
    def __init__(self):
        self.started = 0
        self.touched = 0
        self.env: dict[str, str] = {}

    def ensure_started_for_tool(self):
        self.started += 1

    def touch_activity(self):
        self.touched += 1

    def published_env(self):
        return dict(self.env)

    def is_running(self):  # screen_handoff's status and link
        return self.started > 0

    def start(self):
        self.started += 1


class FakeRegistry:
    TOOLSETS = {"browser_navigate": "camofox", "browser_click": "camofox", "browser_exec": "browser-use",
                "terminal": "terminal", "screen_handoff": "browser", "browser_vault": "browser"}

    def get_toolset_for_tool(self, name):
        return self.TOOLSETS.get(name)


def load_plugin(home: Path):
    lease, runtime = FakeLease(), FakeRuntime()
    bot_desktop = types.ModuleType("tools.bot_desktop")
    bot_desktop.lease, bot_desktop.runtime = lease, runtime
    tools_pkg = types.ModuleType("tools")
    tools_pkg.bot_desktop = bot_desktop
    registry_mod = types.ModuleType("tools.registry")
    registry_mod.registry = FakeRegistry()
    constants = types.ModuleType("hermes_constants")
    constants.get_hermes_home = lambda: str(home)
    modules = {"tools": tools_pkg, "tools.bot_desktop": bot_desktop, "tools.bot_desktop.lease": lease,
               "tools.bot_desktop.runtime": runtime, "tools.registry": registry_mod,
               "hermes_constants": constants}
    patcher = mock.patch.dict(sys.modules, modules)
    patcher.start()
    name = f"camoufox_desktop_under_test_{id(home)}"
    spec = importlib.util.spec_from_file_location(name, PLUGIN / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module, lease, runtime, patcher


class Ctx:
    def __init__(self):
        self.hooks: dict[str, object] = {}
        self.sections: list[tuple[str, str, str]] = []

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_system_prompt_section(self, id, content, *, position="after_memory", max_chars=4000):  # noqa: A002
        self.sections.append((id, content, position))


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home),
                                                "CAMOFOX_URL": "http://127.0.0.1:9377",
                                                "CAMOFOX_CHECKPOINT_SECONDS": "0"}, clear=False)
        self.env.start()
        for name in ("CAMOFOX_API_KEY", "CAMOFOX_USER_ID"):
            os.environ.pop(name, None)
        self.plugin, self.lease, self.runtime, self.patcher = load_plugin(self.home)

    def tearDown(self):
        self.patcher.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_register_wires_hooks_steering_key_and_identity(self):
        ctx = Ctx()
        self.plugin.register(ctx)
        # No tool_execution middleware on this stand-in core: the password scrub falls back to the hook.
        self.assertEqual(set(ctx.hooks), {"pre_tool_call", "pre_llm_call", "on_session_end", "on_session_finalize",
                                          "transform_tool_result"})
        (section_id, text, position), = ctx.sections
        self.assertEqual(section_id, "camoufox-desktop.browsers")
        self.assertEqual(position, "after_memory")
        for phrase in ("Camoufox is the primary browser", "browser_exec is the backup", "CAPTCHA",
                       "yourself", "challenge not cleared after up to 2 tries", "vision_analyze on the screenshot_path", "puzzle challenge: vision model would not locate the pieces", "paid or third-party", "browser_vault"):
            self.assertIn(phrase, text)
        key_file = self.home / "camofox-browser" / "access-key"
        self.assertEqual(os.environ["CAMOFOX_API_KEY"], key_file.read_text().strip())
        self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
        self.assertGreaterEqual(len(os.environ["CAMOFOX_API_KEY"]), 32)
        self.assertEqual(os.environ["CAMOFOX_USER_ID"], "hermes-agent")

    def shared_warnings(self, *, env=None, config=None):
        if env is None:
            os.environ.pop("CAMOFOX_USER_ID", None)
        else:
            os.environ["CAMOFOX_USER_ID"] = env
        cfg = {} if config is None else {"user_id": config}
        with mock.patch.object(self.plugin, "_camofox_cfg", return_value=cfg), \
                self.assertLogs(self.plugin.logger.name, level="INFO") as logs:
            self.plugin.logger.info("probe")
            self.plugin.warn_if_shared_identity()
        return len([line for line in logs.output if "shared default" in line])

    def test_the_shared_default_identity_is_reported_in_the_browser_tools_order(self):
        # Env or secret scope first, then browser.camofox.user_id, else the default (the camofox plugin's order).
        cases = ((None, None, 1), (None, "hermes-agent", 1), (None, "ops-main", 0), ("ops-main", "hermes-agent", 0),
                 ("hermes-agent", "ops-main", 1), ("ops-main", None, 0))
        for env, config, expected in cases:
            with self.subTest(env=env, config=config):
                self.assertEqual(self.shared_warnings(env=env, config=config), expected)
        os.environ.pop("CAMOFOX_URL")
        self.assertEqual(self.shared_warnings(), 0)  # no local service: nothing to share

    def test_the_warning_is_once_at_start_and_changes_nothing(self):
        os.environ.pop("CAMOFOX_USER_ID", None)
        os.environ.pop("CAMOFOX_API_KEY", None)
        with mock.patch.object(self.plugin, "_camofox_cfg", return_value={}), \
                self.assertLogs(self.plugin.logger.name, level="INFO") as logs:
            self.plugin.logger.info("probe")
            self.plugin.register(HandoffCtx())
            self.plugin.configure_environment(self.home)  # the access-key retry path re-runs this
            self.plugin.configure_environment(self.home)
        self.assertEqual(len([line for line in logs.output if "shared default" in line]), 1)
        self.assertEqual(os.environ["CAMOFOX_USER_ID"], "hermes-agent")  # detect only: the profile is unchanged

    def test_existing_key_and_explicit_identity_are_kept(self):
        key_file = self.home / "camofox-browser" / "access-key"
        key_file.parent.mkdir(parents=True)
        key_file.write_text("k" * 64 + "\n")
        os.environ["CAMOFOX_USER_ID"] = "ops-main"
        self.plugin.configure_environment(self.home)
        self.assertEqual(os.environ["CAMOFOX_API_KEY"], "k" * 64)
        self.assertEqual(os.environ["CAMOFOX_USER_ID"], "ops-main")
        self.assertEqual(self.plugin.user_id(), "ops-main")

    def test_no_local_service_means_no_wiring(self):
        os.environ.pop("CAMOFOX_URL")
        self.plugin.configure_environment(self.home)
        self.assertNotIn("CAMOFOX_API_KEY", os.environ)
        self.assertFalse((self.home / "camofox-browser").exists())

    def test_take_over_blocks_camofox_tools_and_vault_writes_only(self):
        hook = self.plugin.pre_tool_call
        self.assertIsNone(hook("browser_navigate", {"url": "https://example.com"}, session_id="s1"))
        self.assertEqual(self.runtime.started, 1)
        self.assertEqual(self.runtime.touched, 1)
        self.lease.take_over()
        blocked = hook("browser_click", {"ref": "e1"}, session_id="s1")
        self.assertEqual(blocked["action"], "block")
        self.assertEqual(json.loads(blocked["message"])["code"], "human_has_control")
        vault = hook("browser_vault", {"action": "fill"}, session_id="s1")
        self.assertEqual(vault["action"], "block")
        self.assertIsNone(hook("browser_vault", {"action": "list"}, session_id="s1"))
        self.assertIsNone(hook("browser_exec", {"code": "print(1)"}, session_id="s1"))
        self.assertIsNone(hook("terminal", {"command": "ls"}, session_id="s1"))
        self.lease.hand_back()
        self.assertIsNone(hook("browser_click", {"ref": "e1"}, session_id="s1"))

    def test_hand_back_note_is_sent_once_to_the_waiting_session(self):
        self.lease.take_over()
        self.plugin.pre_tool_call("browser_type", {"ref": "e1", "text": "x"}, session_id="s1")
        self.assertIsNone(self.plugin.pre_llm_call(session_id="s1"))  # human still holds it
        self.assertIsNone(self.plugin.pre_llm_call(session_id="other"))
        self.lease.hand_back()
        with mock.patch.object(self.plugin, "_checkpoint_async") as checkpoint:
            note = self.plugin.pre_llm_call(session_id="s1")
        self.assertIn("handed control back", note["context"])
        checkpoint.assert_called_once()
        self.assertIsNone(self.plugin.pre_llm_call(session_id="s1"))

    def test_screen_handoff_link_waits_for_hand_back_too(self):
        self.assertIsNone(self.plugin.pre_tool_call("screen_handoff", {"action": "link"}, session_id="s2"))
        self.lease.take_over()
        self.lease.hand_back()
        with mock.patch.object(self.plugin, "_checkpoint_async"):
            self.assertIn("context", self.plugin.pre_llm_call(session_id="s2"))

    def test_a_slow_desktop_start_does_not_hold_the_hook_past_its_bound(self):
        release = __import__("threading").Event()
        self.runtime.ensure_started_for_tool = lambda: release.wait(10)
        self.plugin.DESKTOP_START_WAIT_SECONDS = 0.2
        started = __import__("time").monotonic()
        self.assertIsNone(self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1"))
        self.assertLess(__import__("time").monotonic() - started, 2)
        self.assertEqual(self.runtime.touched, 1)
        release.set()

    def test_a_broken_runtime_never_takes_the_browser_away(self):
        self.runtime.ensure_started_for_tool = mock.Mock(side_effect=RuntimeError("no display"))
        self.assertIsNone(self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1"))
        self.lease.take_over()
        self.assertEqual(self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1")["action"], "block")

    def test_an_unreadable_lease_fails_closed(self):
        self.lease.assert_agent_may_act = mock.Mock(side_effect=OSError("lease.json: permission denied"))
        blocked = self.plugin.pre_tool_call("browser_click", {"ref": "e1"}, session_id="s1")
        self.assertEqual(blocked["action"], "block")
        message = json.loads(blocked["message"])
        self.assertEqual(message["code"], "screen_control_unknown")
        self.assertIn("browser_exec", message["error"])
        self.assertEqual(self.runtime.touched, 0)
        self.assertIsNone(self.plugin.pre_tool_call("terminal", {"command": "ls"}, session_id="s1"))

    def test_an_unimportable_lease_fails_closed(self):
        with mock.patch.dict(sys.modules, {"bots": None, "bots.desktop.lease": None, "tools.bot_desktop.lease": None}):
            with self.assertLogs(level="ERROR"):
                blocked = self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1")
            self.assertEqual(blocked["action"], "block")
            self.assertEqual(json.loads(blocked["message"])["code"], "screen_control_unknown")
            self.assertIsNone(self.plugin.pre_tool_call("terminal", {"command": "ls"}, session_id="s1"))
            self.assertIsNone(self.plugin.pre_tool_call("browser_exec", {}, session_id="s1"))

    def test_a_broken_fence_check_blocks_browser_tools_and_never_escapes(self):
        with mock.patch.object(self.plugin, "_is_fenced", side_effect=RuntimeError("registry moved")):
            with self.assertLogs(level="ERROR"):
                blocked = self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1", task_id="t1")
            self.assertEqual(json.loads(blocked["message"])["code"], "screen_control_unknown")
            for name in ("browser_vault", "browser_some_new_camofox_tool"):
                with self.assertLogs(level="ERROR"):
                    self.assertEqual(self.plugin.pre_tool_call(name, {"action": "fill"})["action"], "block")
            with self.assertLogs(level="WARNING"):
                self.assertIsNone(self.plugin.pre_tool_call("terminal", {"command": "ls"}, session_id="s1"))
                self.assertIsNone(self.plugin.pre_tool_call("browser_exec", {}, session_id="s1"))
        self.assertEqual(self.runtime.touched, 0)

    def test_broken_bookkeeping_blocks_browser_tools_and_never_escapes(self):
        class BrokenLock:
            def __enter__(self):
                raise RuntimeError("lock broken")

            def __exit__(self, *exc):
                return False
        with mock.patch.object(self.plugin, "_lock", BrokenLock()):
            with self.assertLogs(level="ERROR"):
                blocked = self.plugin.pre_tool_call("browser_click", {"ref": "e1"}, session_id="s1", task_id="t1")
            self.assertEqual(json.loads(blocked["message"])["code"], "screen_control_unknown")
            with self.assertLogs(level="WARNING"):
                self.assertIsNone(self.plugin.pre_tool_call("terminal", {}, session_id="s1", task_id="t1"))

    def test_the_fence_reads_the_lease_at_its_current_core_path(self):
        with mock.patch.dict(sys.modules, {
                "bots": types.ModuleType("bots"), "bots.desktop": types.ModuleType("bots.desktop"),
                "bots.desktop.lease": self.lease, "bots.desktop.runtime": self.runtime,
                "tools.bot_desktop": None, "tools.bot_desktop.lease": None, "tools.bot_desktop.runtime": None}):
            self.assertEqual(self.plugin._lease_epoch(), self.lease.get().epoch)
            self.assertIsNone(self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1"))
            self.lease.take_over()
            blocked = self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1")
        self.assertEqual(json.loads(blocked["message"])["code"], "human_has_control")

    def test_a_key_unreadable_at_register_is_picked_up_on_the_next_call(self):
        key_file = self.home / "camofox-browser" / "access-key"
        key_file.parent.mkdir(parents=True)
        key_file.write_text("short\n")
        self.plugin.configure_environment(self.home)
        self.assertNotIn("CAMOFOX_API_KEY", os.environ)
        key_file.write_text("r" * 64 + "\n")  # the service replaced the unusable key
        self.assertIsNone(self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1"))
        self.assertEqual(os.environ["CAMOFOX_API_KEY"], "r" * 64)

    def test_after_starting_the_screen_the_hook_waits_for_the_service(self):
        def start():
            self.runtime.env = {"DISPLAY": ":20"}
        self.runtime.ensure_started_for_tool = start
        answers = iter([False, False, True])
        with mock.patch.object(self.plugin.camoufox_local.Client, "healthy", lambda _self: next(answers)), \
                mock.patch.object(self.plugin.time, "sleep"):
            self.assertIsNone(self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1"))
        self.assertIsNone(next(answers, None))  # all three answers consumed
        # Screen already up: no health probe at all.
        with mock.patch.object(self.plugin.camoufox_local.Client, "healthy", side_effect=AssertionError):
            self.assertIsNone(self.plugin.pre_tool_call("browser_navigate", {}, session_id="s1"))

    def test_the_service_wait_is_bounded(self):
        self.runtime.env = {"DISPLAY": ":20"}
        with mock.patch.object(self.plugin.camoufox_local.Client, "healthy", return_value=False):
            started = __import__("time").monotonic()
            self.assertFalse(self.plugin._wait_for_service(started + 0.6))
            self.assertLess(__import__("time").monotonic() - started, 3)


class PeriodicCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home), "CAMOFOX_URL": "http://127.0.0.1:9377",
                                                "CAMOFOX_API_KEY": "k" * 64, "CAMOFOX_USER_ID": "ops-main"})
        self.env.start()
        self.plugin, self.lease, self.runtime, self.patcher = load_plugin(self.home)
        self.activity = self.home / "bot-desktop" / "activity"
        self.activity.parent.mkdir(parents=True)

    def tearDown(self):
        self.patcher.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_due_for_two_intervals_after_the_last_use(self):
        due = self.plugin.checkpoint_due
        self.assertFalse(due(None, 1000.0, 300.0))
        self.assertTrue(due(1000.0, 1000.0, 300.0))
        self.assertTrue(due(1000.0, 1600.0, 300.0))
        self.assertFalse(due(1000.0, 1601.0, 300.0))

    def test_a_tick_checkpoints_only_a_recently_used_screen(self):
        tick = self.plugin.periodic_checkpoint_once
        with mock.patch.object(self.plugin.camoufox_local.Client, "checkpoint") as checkpoint:
            self.assertEqual(tick(self.home), "screen_down")
            self.runtime.env = {"DISPLAY": ":20"}
            self.assertEqual(tick(self.home), "idle")  # never used
            self.activity.write_text("")
            self.assertEqual(tick(self.home), "checkpointed")
            checkpoint.assert_called_once_with("ops-main")
            stamp = self.activity.stat().st_mtime
            self.assertEqual(tick(self.home, now=stamp + 3 * self.plugin.CHECKPOINT_SECONDS), "idle")
            self.assertEqual(checkpoint.call_count, 1)

    def test_no_open_session_is_not_an_error(self):
        import urllib.error
        self.runtime.env = {"DISPLAY": ":20"}
        self.activity.write_text("")
        gone = urllib.error.HTTPError("u", 404, "no session", None, None)  # type: ignore[arg-type]
        with mock.patch.object(self.plugin.camoufox_local.Client, "checkpoint", side_effect=gone):
            self.assertEqual(self.plugin.periodic_checkpoint_once(self.home), "no_session")

    def test_one_checkpointer_per_profile(self):
        os.environ["CAMOFOX_CHECKPOINT_SECONDS"] = "3600"
        threads = []
        with mock.patch.object(self.plugin.threading, "Thread") as thread:
            thread.side_effect = lambda **kw: threads.append(kw) or mock.Mock()
            self.plugin._start_checkpointer(self.home)
            second, _, _, patcher = load_plugin(self.home)  # another process of the profile (own lock fd)
            try:
                with mock.patch.object(second.threading, "Thread", side_effect=AssertionError("second")):
                    second._start_checkpointer(self.home)
            finally:
                patcher.stop()  # before tearDown's, so sys.modules unwinds in order
            self.plugin._start_checkpointer(self.home)  # and never twice in one process
        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0]["name"], "camoufox-checkpointer")
        lock = self.home / "camofox-browser" / ".checkpointer.lock"
        self.assertEqual(lock.stat().st_mode & 0o777, 0o600)

    def test_zero_interval_turns_it_off(self):
        os.environ["CAMOFOX_CHECKPOINT_SECONDS"] = "0"
        with mock.patch.object(self.plugin.threading, "Thread", side_effect=AssertionError("started")):
            self.plugin._start_checkpointer(self.home)
        self.assertFalse((self.home / "camofox-browser" / ".checkpointer.lock").exists())


class DockTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("camoufox_dock_under_test", PLUGIN / "dock.py")
        self.dock = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.dock)
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    @mock.patch.dict(sys.modules, {"bots": None})
    def test_unseeded_panel_is_left_for_core(self):
        self.assertEqual(self.dock.ensure_dock_icon(self.home, "ops-main"), "not_seeded")

    def seed_modules(self, panel=CORE_PANEL):
        launcher = self.home / "launcher.sh"
        launcher.write_text(
            'set -eu\n'
            '[[ -z "${EXAMPLE_PRIVATE_VALUE:-}" && "$HERMES_BD_BROWSER_EXEC_LINE" == "browser --profile" ]]\n'
            'dir="$HERMES_BD_CONFIG_HOME/xfce4/xfconf/xfce-perchannel-xml"\n'
            'mkdir -p "$dir"\n'
            'cat > "$dir/xfce4-panel.xml" <<\'EOF\'\n' + panel + '\nEOF\n'
            '[[ -n "${HERMES_BD_SEED_ONLY:-}" ]] && exit 0\nexit 1\n'
        )
        desktop = types.SimpleNamespace(__file__=str(self.home / "__init__.py"))
        browser = types.SimpleNamespace(dock_launch=lambda: ("browser", ["--profile"]),
                                        dock_exec_line=lambda *args: "browser --profile")
        return mock.patch.dict(sys.modules, {"bots": types.SimpleNamespace(desktop=desktop),
                                              "browser.desktop_profile": browser})

    def test_seed_first_dock_only_once(self):
        with self.seed_modules(), mock.patch.dict(os.environ, {"EXAMPLE_PRIVATE_VALUE": "ignored"}):
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "ops-main"), "added")
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "ops-main"), "present")
        xml = self.dock.panel_xml(self.home).read_text()
        self.assertIn('value="22"', xml)
        for number in (21, 23):
            self.assertEqual(xml.count(f'name="plugin-{number}"'), 1)
        entry = self.dock.launcher_dir(self.home) / "camoufox.desktop"
        self.assertIn("camoufox-open --user ops-main", entry.read_text())

    def test_seed_defers_to_startup_and_existing_settings(self):
        state = self.home / "bot-desktop"
        state.mkdir()
        with self.seed_modules(), (state / "start.lock").open("a") as lock:
            self.dock.fcntl.flock(lock, self.dock.fcntl.LOCK_EX)
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "demo"), "not_seeded")
        target = state / "xdg"
        target.mkdir()
        with self.seed_modules():
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "demo", {"DISPLAY": ":20"}), "not_seeded")
            (target / "custom").touch()
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "demo"), "not_seeded")
        self.assertEqual(list(target.iterdir()), [target / "custom"])

    def test_incompatible_seed_is_discarded(self):
        with self.seed_modules(CORE_PANEL.replace("plugin-21", "plugin-23")):
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "demo"), "not_seeded")
            (self.home / "launcher.sh").write_text("# no seed-only mode\nexit 1\n")
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "demo"), "not_seeded")
        self.assertFalse((self.home / "bot-desktop" / "xdg").exists())

    def test_stopped_screen_panel_gets_one_launcher_idempotently(self):
        xml = self.dock.panel_xml(self.home)
        xml.parent.mkdir(parents=True)
        xml.write_text(CORE_PANEL)
        self.assertEqual(self.dock.ensure_dock_icon(self.home, "ops-main"), "added")
        text = xml.read_text()
        self.assertIn('<value type="int" value="21"/><value type="int" value="22"/><value type="int" value="23"/>', text)
        self.assertEqual(text.count('name="plugin-23"'), 1)
        self.assertIn('value="camoufox.desktop"', text)
        self.assertIn('name="plugin-21"', text)
        self.assertEqual(self.dock.ensure_dock_icon(self.home, "ops-main"), "present")
        self.assertEqual(xml.read_text(), text)
        entry = (self.dock.launcher_dir(self.home) / "camoufox.desktop").read_text()
        self.assertIn("Icon=camoufox", entry)
        self.assertIn("camoufox-open --user ops-main", entry)

    def test_live_registration_preserves_the_desktop(self):
        xml = self.dock.panel_xml(self.home)
        xml.parent.mkdir(parents=True)
        xml.write_text(CORE_PANEL)
        published = {"DISPLAY": ":20", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/test-bus"}
        queries = []

        def run(argv, *, env, **kwargs):
            self.assertEqual(argv[:3], ["xfconf-query", "-c", "xfce4-panel"])
            self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], published["DBUS_SESSION_BUS_ADDRESS"])
            queries.append(argv[3:])
            return types.SimpleNamespace(returncode=0, stdout="21\n22\n")

        with mock.patch.object(self.dock.subprocess, "run", side_effect=run):
            self.assertEqual(self.dock.ensure_dock_icon(self.home, "demo", published), "added_live")
        self.assertIn("camoufox.desktop", queries[2])
        self.assertEqual(queries[-1][:2], ["-p", "/panels/panel-2/plugin-ids"])
        self.assertEqual([args for flag, args in zip(queries[-1], queries[-1][1:]) if flag == "-s"],
                         ["21", "22", "23"])
        self.assertEqual(xml.read_text(), CORE_PANEL)

    def test_unknown_layout_is_not_rewritten(self):
        xml = self.dock.panel_xml(self.home)
        xml.parent.mkdir(parents=True)
        xml.write_text("<channel/>\n")
        self.assertEqual(self.dock.ensure_dock_icon(self.home, "x"), "unrecognised_layout")
        self.assertEqual(xml.read_text(), "<channel/>\n")


class LauncherTests(unittest.TestCase):
    def test_open_or_raise_reuses_the_newest_tab_then_opens_one(self):
        spec = importlib.util.spec_from_file_location("camoufox_local_under_test", PLUGIN / "camoufox_local.py")
        local = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(local)
        calls = []

        def fake(method, path, body=None, timeout=None):
            calls.append((method, path, body))
            if path.startswith("/tabs?"):
                return {"tabs": tabs}
            if path == "/tabs":
                return {"tabId": "new"}
            return {"ok": True}

        client = local.Client(url="http://127.0.0.1:9377", key="k" * 32)
        client.request = fake
        tabs = [{"tabId": "old"}, {"tabId": "newest"}]
        self.assertEqual(client.open_or_raise("ops-main"), "newest")
        self.assertEqual(calls[-1], ("POST", "/tabs/newest/activate", {"userId": "ops-main"}))
        tabs = []
        calls.clear()
        self.assertEqual(client.open_or_raise("ops-main"), "new")
        self.assertEqual(calls[1][2]["sessionKey"], "desktop")
        self.assertTrue(calls[1][2]["url"].startswith("https://"))
        self.assertEqual(calls[-1][1], "/tabs/new/activate")


# screen_handoff (moved from the standalone screen-handoff plugin): the tool, the automatic take-back hook,
# and the guard that keeps both registered exactly once while the standalone plugin is still delivered.
class HandoffCtx:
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
        ctx = HandoffCtx()
        with mock.patch.object(self.mod, "standalone_plugin_active", return_value=False):
            self.plugin.register(ctx)
        self.assertEqual(ctx.tools["screen_handoff"]["toolset"], "browser")
        self.assertIs(ctx.tools["screen_handoff"]["handler"], self.mod.handle_tool)
        self.assertIs(ctx.hooks["post_gateway_admission"], self.mod.on_post_gateway_admission)

    def test_camoufox_desktop_leaves_both_to_a_mounted_enabled_standalone_plugin(self):
        ctx = HandoffCtx()
        with mock.patch.object(self.mod, "standalone_plugin_active", return_value=True):
            self.plugin.register(ctx)
        self.assertNotIn("screen_handoff", ctx.tools)
        self.assertNotIn("post_gateway_admission", ctx.hooks)
        self.assertIn("browser_tabs", ctx.tools)

    def test_start_up_failure_keeps_the_tool_registered(self):
        ctx = HandoffCtx()
        with mock.patch.dict(os.environ, {"CAMOFOX_URL": "http://camofox.invalid"}), \
                mock.patch.object(self.mod, "standalone_plugin_active", return_value=False), \
                mock.patch.object(self.plugin, "_published_env", return_value={"DISPLAY": ":1"}), \
                mock.patch.object(self.plugin, "_start_checkpointer", side_effect=RuntimeError("boom")), \
                self.assertLogs(self.plugin.logger.name, level="WARNING"):
            self.plugin.register(ctx)
        self.assertIn("screen_handoff", ctx.tools)
        self.assertIn("post_gateway_admission", ctx.hooks)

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
