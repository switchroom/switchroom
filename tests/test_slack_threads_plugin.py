"""slack-threads: thread-parent bookkeeping drop and per-channel thread participation, with stand-ins
for Core's plugin context, the Bolt app and MessageEvent (the plugin needs nothing else from Core)."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "slack-threads"
CONTRACT = ROOT / "contracts" / "plugins.json"

CHANNEL, USER, BOT = "C0TEST00001", "U0TEST00001", "U0TESTBOT01"
ROOT_TS, REPLY_TS = "1791945028.574289", "1792391525.282089"
ROOT_TEXT = "review this email and draft a recommendation"


def load():
    spec = importlib.util.spec_from_file_location("slack_threads_under_test", PLUGIN / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plugin = load()


def parent_changed(**message_extra):
    message = {"type": "message", "user": USER, "text": ROOT_TEXT, "ts": ROOT_TS,
               "thread_ts": ROOT_TS, "reply_count": 4, "latest_reply": REPLY_TS}
    message.update(message_extra)
    return {"type": "message", "subtype": "message_changed", "channel": CHANNEL, "ts": "1792391526.900000",
            "event_ts": "1792391526.900000", "message": message,
            "previous_message": {"text": ROOT_TEXT, "ts": ROOT_TS}}


class BookkeepingTests(unittest.TestCase):
    def test_reply_bookkeeping_on_a_thread_root_is_dropped(self):
        self.assertTrue(plugin.is_thread_parent_bookkeeping(parent_changed()))

    def test_an_old_edit_stamp_is_still_bookkeeping(self):
        event = parent_changed(edited={"user": USER, "ts": "1791945100.000000"})
        event.pop("previous_message")
        self.assertTrue(plugin.is_thread_parent_bookkeeping(event))

    def test_a_genuine_edit_of_the_root_passes(self):
        event = parent_changed(text=ROOT_TEXT + " (edited)", edited={"user": USER, "ts": "1792391526.800000"})
        self.assertFalse(plugin.is_thread_parent_bookkeeping(event))
        event.pop("previous_message")  # no previous text: a fresh edit stamp is a human edit
        self.assertFalse(plugin.is_thread_parent_bookkeeping(event))

    def test_other_events_pass(self):
        reply = {"type": "message", "user": USER, "text": "hi", "channel": CHANNEL, "ts": REPLY_TS, "thread_ts": ROOT_TS}
        edited_reply = {**parent_changed(), "message": {"type": "message", "text": "x", "ts": REPLY_TS,
                                                        "thread_ts": ROOT_TS, "edited": {"ts": "1"}}}
        for event in (reply, edited_reply, {"type": "app_mention"}, None, "x"):
            with self.subTest(event=event):
                self.assertFalse(plugin.is_thread_parent_bookkeeping(event))


class BoltResponse:
    def __init__(self, status, body):
        self.status, self.body = status, body


class MiddlewareTests(unittest.TestCase):
    def setUp(self):
        bolt = types.ModuleType("slack_bolt")
        response = types.ModuleType("slack_bolt.response")
        response.BoltResponse = BoltResponse
        patcher = mock.patch.dict(sys.modules, {"slack_bolt": bolt, "slack_bolt.response": response})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_middleware(self, body, context=None, channels=None, adapter=None):
        calls = []
        async def next_():
            calls.append(True)
            return "passed"
        settings = {} if channels is None else {"thread_participation_channels": channels}
        with mock.patch.object(plugin, "_settings", return_value=settings):
            result = asyncio.run(plugin.middleware_for(adapter)(body, next_, context))
        return result, calls

    def test_bookkeeping_is_acknowledged_without_reaching_a_listener(self):
        result, calls = self.run_middleware({"event": parent_changed()})
        self.assertEqual((result.status, result.body, calls), (200, "", []))

    def test_everything_else_reaches_the_listeners(self):
        for body in ({"event": {"type": "message", "text": "hi"}}, {"command": "/hermes"}, {}):
            with self.subTest(body=body):
                self.assertEqual(self.run_middleware(body), ("passed", [True]))

    def test_a_failing_check_passes_the_event_on(self):
        with mock.patch.object(plugin, "is_thread_parent_bookkeeping", side_effect=RuntimeError("boom")), \
                self.assertLogs(plugin.logger, "WARNING"):
            self.assertEqual(self.run_middleware({"event": parent_changed()}), ("passed", [True]))

    def reply(self, text="sounds good", channel="C0ELSEWHERE", channel_type="channel", **extra):
        event = {"type": "message", "user": USER, "text": text, "channel": channel, "channel_type": channel_type,
                 "ts": REPLY_TS, "thread_ts": ROOT_TS}
        event.update(extra)
        return {"event": event, "authorizations": [{"user_id": BOT, "is_bot": True}]}

    def test_an_unaddressed_thread_reply_outside_participation_channels_never_reaches_core(self):
        edit = {"event": {"type": "message", "subtype": "message_changed", "channel": "C0ELSEWHERE", "channel_type": "channel",
                          "ts": "1792391599.1", "message": {"type": "message", "user": USER, "text": "sounds better",
                                                            "ts": REPLY_TS, "thread_ts": ROOT_TS, "edited": {"ts": "1792391599.0"}},
                          "previous_message": {"text": "sounds good", "ts": REPLY_TS}},
                "authorizations": [{"user_id": BOT, "is_bot": True}]}
        for body in (self.reply(), self.reply(channel=CHANNEL, channel_type="mpim"), self.reply(subtype="file_share"),
                     self.reply(text="!stop"), self.reply(text="/status"), edit):  # commands and edits as the fork gated them
            with self.subTest(body=body):
                result, calls = self.run_middleware(body, channels=[CHANNEL])
                self.assertEqual((result.status, calls), (200, []))
        result, calls = self.run_middleware(self.reply(), context={"bot_user_id": BOT}, channels=[CHANNEL])
        self.assertEqual(calls, [])

    def test_the_middleware_leaves_anything_unsure_to_core(self):
        bodies = (
            self.reply(channel=CHANNEL),                                   # a participation channel
            self.reply(text=f"<@{BOT}> look"), self.reply(text=f"hey <@{BOT}|agent>"),
            self.reply(blocks=[{"type": "rich_text", "elements": [{"type": "user", "user_id": BOT}]}]),
            self.reply(bot_id="B0OTHER"), self.reply(subtype="message_changed"),
            self.reply(channel="D0DM", channel_type="im"), self.reply(thread_ts=REPLY_TS),  # 1:1 DM, top level
            {**self.reply(), "authorizations": []},                       # bot id unknown
        )
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.run_middleware(body, channels=[CHANNEL]), ("passed", [True]))
        self.assertEqual(self.run_middleware(self.reply(), channels=None), ("passed", [True]))  # rule off

    def test_mention_patterns_leave_thread_replies_to_core(self):
        with_config = SimpleNamespace(config=SimpleNamespace(extra={"mention_patterns": ["hey agent"]}))
        with_method = SimpleNamespace(_slack_mention_patterns=lambda: ["compiled"])
        for adapter in (with_config, with_method):
            with self.subTest(adapter=adapter):
                self.assertEqual(self.run_middleware(self.reply(), channels=[CHANNEL], adapter=adapter),
                                 ("passed", [True]))
        with mock.patch.dict("os.environ", {"SLACK_MENTION_PATTERNS": "hey agent"}):
            self.assertEqual(self.run_middleware(self.reply(), channels=[CHANNEL]), ("passed", [True]))

    def test_each_app_keeps_its_own_adapter(self):
        apps = [SimpleNamespace(used=[]), SimpleNamespace(used=[])]
        for app in apps:
            app.use = app.used.append
        patterned = SimpleNamespace(_slack_mention_patterns=lambda: ["compiled"])
        plain = SimpleNamespace(_slack_mention_patterns=lambda: [])
        plugin.wire(apps[0], patterned)
        plugin.wire(apps[1], plain)
        self.assertIs(apps[0].used[0].slack_threads_adapter, patterned)
        self.assertIs(apps[1].used[0].slack_threads_adapter, plain)

    def test_a_listed_free_channel_applies_cores_wake_rules(self):
        calls = []

        def adapter(free, wake):
            async def should_wake(**kw):
                calls.append(kw)
                return wake
            return SimpleNamespace(_slack_is_free_channel=lambda channel: free, _should_wake_on_unmentioned_message=should_wake)

        result, listener = self.run_middleware(self.reply(channel=CHANNEL, team="T1"), channels=[CHANNEL],
                                               adapter=adapter(True, False))
        self.assertEqual((result.status, listener), (200, []))
        self.assertEqual(calls[-1], {"event_thread_ts": ROOT_TS, "channel_id": CHANNEL, "user_id": USER,
                                     "is_thread_reply": True, "team_id": "T1", "chat_type": "group"})
        for free, wake in ((True, True), (False, False)):  # part of the thread, or Core gates it itself
            with self.subTest(free=free, wake=wake):
                self.assertEqual(self.run_middleware(self.reply(channel=CHANNEL), channels=[CHANNEL],
                                                     adapter=adapter(free, wake)), ("passed", [True]))
        with self.assertLogs(plugin.logger, "WARNING"):  # an older Core: leave it to Core, say so once
            plugin._WARNED.clear()
            self.assertEqual(self.run_middleware(self.reply(channel=CHANNEL), channels=[CHANNEL],
                                                 adapter=SimpleNamespace()), ("passed", [True]))

    def test_wire_adds_one_middleware_per_app(self):
        app = SimpleNamespace(used=[])
        app.use = app.used.append
        plugin.wire(app, None)
        plugin.wire(app, None)  # a re-wire of the same app
        self.assertEqual(len(app.used), 1)
        plugin.wire(None, None)  # no native client: nothing to do

    def test_wire_warns_when_core_flags_would_hide_participation(self):
        app = SimpleNamespace(use=lambda fn: None)
        strict = SimpleNamespace(_slack_strict_mention=lambda: True, _slack_thread_require_mention=lambda: False)
        with mock.patch.object(plugin, "_settings", return_value={"thread_participation_channels": [CHANNEL]}), \
                self.assertLogs(plugin.logger, "WARNING"):
            plugin.wire(app, strict)


def message(chat_id=CHANNEL, *, thread=True, addressed=None, platform="slack", chat_type="group", channel_type=None):
    raw = {"ts": REPLY_TS if thread else ROOT_TS, "thread_ts": ROOT_TS}
    if channel_type:
        raw["channel_type"] = channel_type
    source = SimpleNamespace(platform=SimpleNamespace(value=platform), chat_type=chat_type, chat_id=chat_id)
    return SimpleNamespace(source=source, raw_message=raw, reply_expected=addressed)


class ParticipationTests(unittest.TestCase):
    def dispatch(self, event, channels):
        settings = {} if channels is None else {"thread_participation_channels": channels}
        with mock.patch.object(plugin, "_settings", return_value=settings):
            return plugin.on_pre_gateway_dispatch(event=event, gateway=None, session_store=None)

    def test_off_when_unset(self):
        self.assertIsNone(self.dispatch(message("C0ELSEWHERE"), None))

    def test_unaddressed_thread_reply_outside_participation_channels_needs_a_mention(self):
        self.assertEqual(self.dispatch(message("C0ELSEWHERE"), [CHANNEL]),
                         {"action": "skip", "reason": "slack_thread_reply_needs_mention"})
        self.assertEqual(self.dispatch(message("C0ELSEWHERE", addressed=False), f"{CHANNEL},C0OTHER")["action"], "skip")

    def test_participation_channels_and_addressed_or_top_level_messages_pass(self):
        for event in (message(CHANNEL), message("C0ELSEWHERE", addressed=True), message("C0ELSEWHERE", thread=False),
                      message("D0DM", chat_type="dm"), message("C0ELSEWHERE", platform="telegram")):
            with self.subTest(event=event):
                self.assertIsNone(self.dispatch(event, [CHANNEL]))

    def test_group_dm_thread_replies_always_need_a_mention(self):
        self.assertEqual(self.dispatch(message(CHANNEL, chat_type="dm", channel_type="mpim"), [CHANNEL])["action"], "skip")
        self.assertIsNone(self.dispatch(message(CHANNEL, chat_type="dm", channel_type="mpim", addressed=True), [CHANNEL]))
        self.assertIsNone(self.dispatch(message("D0DM", chat_type="dm", channel_type="im"), [CHANNEL]))
        self.assertIsNone(self.dispatch(message(CHANNEL, chat_type="dm", channel_type="mpim"), None))

    def test_channel_list_forms(self):
        self.assertEqual(plugin.participation_channels({"thread_participation_channels": "C1, C2 C3"}),
                         frozenset({"C1", "C2", "C3"}))
        self.assertEqual(plugin.participation_channels({"thread_participation_channels": 7}), frozenset({"7"}))
        with self.assertLogs(plugin.logger, "WARNING"):
            self.assertEqual(plugin.participation_channels({"thread_participation_channels": {"a": 1}}), frozenset())
        self.assertEqual(plugin.participation_channels({"thread_participation_channels": []}), frozenset())
        self.assertIsNone(plugin.participation_channels({}))

    def test_a_failing_check_never_stops_dispatch(self):
        with mock.patch.object(plugin, "participation_channels", side_effect=RuntimeError("boom")), \
                self.assertLogs(plugin.logger, "WARNING"):
            self.assertIsNone(plugin.on_pre_gateway_dispatch(event=message("C0ELSEWHERE")))


class RegistrationTests(unittest.TestCase):
    def test_register_uses_public_seams_only(self):
        ctx = SimpleNamespace(handlers=[], hooks=[])
        ctx.register_platform_handler = lambda platform, factory: ctx.handlers.append((platform, factory))
        ctx.register_hook = lambda name, fn: ctx.hooks.append((name, fn))
        plugin.register(ctx)
        self.assertEqual(ctx.handlers, [("slack", plugin.wire)])
        self.assertEqual(ctx.hooks, [("pre_gateway_dispatch", plugin.on_pre_gateway_dispatch)])

    def test_the_hook_is_registered_even_when_the_platform_seam_fails(self):
        ctx = SimpleNamespace(hooks=[])
        ctx.register_hook = lambda name, fn: ctx.hooks.append(name)
        def refuse(platform, factory):
            raise RuntimeError("unsupported under host isolation")
        ctx.register_platform_handler = refuse
        with self.assertLogs(plugin.logger.name, level="WARNING") as logs:
            plugin.register(ctx)  # never raises: Core would dispose the hook with the plugin
        self.assertEqual(ctx.hooks, ["pre_gateway_dispatch"])
        self.assertIn("platform handler not registered", logs.output[0])

    def test_manifest_and_contract(self):
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("name: slack-threads", manifest)
        self.assertIn("- pre_gateway_dispatch", manifest)
        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        components = [c for c in contract["components"] if c["id"] == "slack-threads"]
        self.assertEqual(len(components), 1)
        self.assertFalse(components[0]["default_enabled"])


if __name__ == "__main__":
    unittest.main()
