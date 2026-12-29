"""slack-thread-root: a re-sent thread root is dropped, everything else reaches Hermes."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "slack-thread-root" / "__init__.py"
SPEC = importlib.util.spec_from_file_location("slack_thread_root_under_test", PLUGIN)
plugin = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plugin)

ROOT_TS, TEXT = "1000.000100", "please draft an email"


def changed(*, previous=TEXT, **message):
    event = {"type": "message", "subtype": "message_changed", "event_ts": "900000.0",
             "message": {"ts": ROOT_TS, "thread_ts": ROOT_TS, "reply_count": 4, "text": TEXT, **message}}
    if previous is not None:
        event["previous_message"] = {"ts": ROOT_TS, "text": previous}
    return event


class Response:
    def __init__(self, status, body):
        self.status, self.body = status, body


class SlackThreadRootTests(unittest.TestCase):
    def test_resent_roots(self):
        for event in (changed(), changed(edited={"ts": "1001.0"}),
                      changed(previous=None, edited={"ts": "1001.0"})):
            self.assertTrue(plugin.is_resent_thread_root(event), event)

    def test_everything_else_passes(self):
        reply = {"type": "message", "ts": "900000.0", "thread_ts": ROOT_TS, "text": "and the rest"}
        edited_reply = changed(ts="1002.0", reply_count=0, edited={"ts": "900000.0"})
        for event in (
            reply,
            changed(text=TEXT + " (edited)", edited={"ts": "899999.0"}),  # real edit of the root
            changed(previous=None, edited={"ts": "899999.0"}),  # fresh edit, no previous message
            edited_reply,
            {"type": "reaction_added"}, {}, None,
        ):
            self.assertFalse(plugin.is_resent_thread_root(event), event)

    def dispatch(self, event):
        passed = []

        async def forward():
            passed.append(True)

        response = types.ModuleType("slack_bolt.response")
        response.BoltResponse = Response
        with mock.patch.dict(sys.modules, {"slack_bolt": types.ModuleType("slack_bolt"),
                                           "slack_bolt.response": response}):
            result = asyncio.run(plugin.drop_resent_thread_root(body={"event": event}, next=forward))
        return bool(passed), result

    def test_middleware_acknowledges_what_it_drops(self):
        with self.assertLogs(plugin.logger, "INFO") as logs:
            passed, result = self.dispatch(changed())
        self.assertEqual((passed, result.status), (False, 200))
        self.assertIn(ROOT_TS, logs.output[0])
        self.assertEqual(self.dispatch({"type": "message", "text": "hi"}), (True, None))

    def test_registers_on_the_public_hook_only(self):
        ctx, app = mock.Mock(), mock.Mock()
        plugin.register(ctx)
        ((platform, factory),) = [c.args for c in ctx.register_platform_handler.call_args_list]
        self.assertEqual((platform, [c[0] for c in ctx.method_calls]), ("slack", ["register_platform_handler"]))
        factory(app, None)
        app.use.assert_called_once_with(plugin.drop_resent_thread_root)


if __name__ == "__main__":
    unittest.main()
