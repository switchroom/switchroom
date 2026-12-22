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

CHANNEL, USER = "C0TEST00001", "U0TEST00001"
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

    def run_middleware(self, body):
        calls = []
        async def next_():
            calls.append(True)
            return "passed"
        result = asyncio.run(plugin.drop_thread_parent_bookkeeping(body, next_))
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

    def test_wire_adds_one_middleware_per_app(self):
        app = SimpleNamespace(used=[])
        app.use = app.used.append
        plugin.wire(app, None)
        plugin.wire(app, None)  # a re-wire of the same app
        self.assertEqual(app.used, [plugin.drop_thread_parent_bookkeeping])
        plugin.wire(None, None)  # no native client: nothing to do


def message(chat_id=CHANNEL, *, thread=True, addressed=None, platform="slack", chat_type="group"):
    raw = {"ts": REPLY_TS if thread else ROOT_TS, "thread_ts": ROOT_TS}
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

    def test_channel_list_forms(self):
        self.assertEqual(plugin.participation_channels({"thread_participation_channels": "C1, C2 C3"}),
                         frozenset({"C1", "C2", "C3"}))
        self.assertEqual(plugin.participation_channels({"thread_participation_channels": 7}), frozenset())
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
