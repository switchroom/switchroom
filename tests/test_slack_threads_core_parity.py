"""slack-threads against the real Slack adapter of the Core in HERMES_AGENT_SRC.

The plugin replaces the fork's ``platforms.slack.thread_participation_channels`` and its thread-root
replay drop. For one agent shape (``require_mention`` off, some channels needing a mention), every
message below must be admitted or dropped exactly as the fork did with the key set and
``strict_mention`` / ``thread_require_mention`` on. Checked in each state the migration passes through:

* fork Core, both flags on, the fork key set, plugin loaded (side by side, before the flags flip);
* any Core, both flags off, plugin loaded (after the flip, before and after the adapter goes stock).

It also pins the two unsafe states, so a reader of a failure knows what each order costs:
both flags off without the plugin answers threads it must not (loud); a stock adapter with the
flags still on misses follow-ups in threads the agent is part of (quiet).

Skips without HERMES_AGENT_SRC. Run: HERMES_AGENT_SRC=<core checkout> python -m pytest tests/test_slack_threads_core_parity.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "slack-threads"
SOURCE = os.environ.get("HERMES_AGENT_SRC", "")

LF, LR, UF, UR, MP = "C0LISTFREE", "C0LISTREQ", "C0FREE", "C0REQ", "G0MPIM"  # listed free/needs-mention, unlisted, group DM
LISTED = [LF, LR]
JOINED, STRANGER, BOT_ROOT = "100.000", "200.000", "300.000"  # a thread with a session, someone else's, one the bot posted

# What the fork admitted (strict_mention and thread_require_mention on, the fork key = LISTED).
FORK = {
    **{f"{ch} {kind} mention": True for ch in (LF, LR, UF, UR, MP) for kind in ("joined", "stranger", "bot-root")},
    **{f"{ch} top-level": True for ch in (LF, UF, MP)},
    **{f"{ch} top-level": False for ch in (LR, UR)},
    **{f"{ch} root bookkeeping": False for ch in (LF, LR, UF, UR, MP)},
    **{f"{ch} {kind} plain": True for ch in (LF, LR) for kind in ("joined", "bot-root")},
    **{f"{ch} stranger plain": False for ch in (LF, LR)},
    **{f"{ch} {kind} plain": False for ch in (UF, UR, MP) for kind in ("joined", "stranger", "bot-root")},
}


def _messages():
    def event(channel, text, ts, thread_ts=None):
        e = {"type": "message", "channel": channel, "channel_type": "mpim" if channel == MP else "channel",
             "team": "T1", "user": "U1", "text": text, "ts": ts, "client_msg_id": "m" + ts}
        if thread_ts:
            e["thread_ts"] = thread_ts
        return e
    out, n = {}, 0
    for ch in (LF, LR, UF, UR, MP):
        for kind, thread in (("joined", JOINED), ("stranger", STRANGER), ("bot-root", BOT_ROOT)):
            n += 1
            out[f"{ch} {kind} plain"] = event(ch, "sounds good", f"{500 + n}.1", thread)
            n += 1
            out[f"{ch} {kind} mention"] = event(ch, "<@UBOT> look", f"{500 + n}.1", thread)
        n += 1
        out[f"{ch} top-level"] = event(ch, "hello all", f"{500 + n}.1")
        root = f"{400 + n}.0"
        out[f"{ch} root bookkeeping"] = {
            "type": "message", "subtype": "message_changed", "channel": ch, "team": "T1", "ts": "999.1",
            "event_ts": "999.1", "channel_type": "mpim" if ch == MP else "channel",
            "message": {"type": "message", "user": "U1", "text": "root", "ts": root, "thread_ts": root, "reply_count": 3},
            "previous_message": {"text": "root", "ts": root}}
    return out


@unittest.skipUnless(SOURCE, "needs the Core checkout in HERMES_AGENT_SRC")
class SlackThreadsCoreParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.TemporaryDirectory()
        os.environ.setdefault("HERMES_HOME", cls.home.name)
        sys.path.insert(0, SOURCE)
        from gateway.config import PlatformConfig
        from plugins.platforms.slack.adapter import SlackAdapter
        cls.PlatformConfig, cls.SlackAdapter = PlatformConfig, SlackAdapter
        spec = importlib.util.spec_from_file_location("slack_threads_core_parity", PLUGIN / "__init__.py")
        cls.plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.plugin)
        cls.plugin._settings = lambda: {"thread_participation_channels": LISTED}
        response = types.ModuleType("slack_bolt.response")
        response.BoltResponse = lambda status, body: ("ack", status)
        cls.stub_bolt = {"slack_bolt": types.ModuleType("slack_bolt"), "slack_bolt.response": response}
        cls.fork_core = hasattr(SlackAdapter, "_slack_thread_participation_channels")

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(SOURCE)
        cls.home.cleanup()

    def adapter(self, flags_on: bool):
        extra = {"allowed_channels": [LF, LR, UF, UR, MP], "require_mention": False, "require_mention_channels": [LR, UR],
                 "strict_mention": flags_on, "thread_require_mention": flags_on}
        if self.fork_core:
            extra["thread_participation_channels"] = LISTED
        a = self.SlackAdapter(self.PlatformConfig(extra=extra))
        a._bot_user_id = "UBOT"
        a._team_bot_user_ids["T1"] = "UBOT"
        a._has_active_session_for_thread = lambda **kw: kw.get("thread_ts") == JOINED

        async def nothing(**_):
            return ""

        async def person(*_, **__):
            return "Person"

        async def bot_root(**kw):
            return kw.get("thread_ts") == BOT_ROOT
        a._fetch_thread_context, a._fetch_thread_parent_text = nothing, nothing
        a._resolve_user_name, a._bot_authored_thread_root = person, bot_root
        return a

    def outcomes(self, *, flags_on: bool, plugin: bool) -> dict[str, bool]:
        from unittest import mock
        result = {}

        async def one(name, event):
            a = self.adapter(flags_on)
            got = []

            async def capture(e):
                got.append(e)
            a.handle_message = capture
            if plugin:
                passed = []

                async def nxt():
                    passed.append(True)
                body = {"event": event, "team_id": "T1", "authorizations": [{"user_id": "UBOT", "is_bot": True}]}
                await self.plugin.middleware_for(a)(body, nxt, {"bot_user_id": "UBOT"})
                if not passed:
                    result[name] = False
                    return
            await a._handle_slack_message(dict(event))
            if plugin:
                got = [e for e in got if self.plugin.on_pre_gateway_dispatch(event=e) is None]
            result[name] = bool(got)

        with mock.patch.dict(sys.modules, self.stub_bolt):
            for name, event in _messages().items():
                asyncio.run(one(name, event))
        return result

    def assertSameAsFork(self, outcomes):
        self.assertEqual({k: v for k, v in outcomes.items() if v != FORK[k]}, {})

    def test_after_the_flags_flip_the_plugin_matches_the_fork(self):
        self.assertSameAsFork(self.outcomes(flags_on=False, plugin=True))

    def test_before_the_flags_flip(self):
        """The plugin loaded while the flags are still on. A fork adapter (key set): nothing doubles or goes
        missing. A stock adapter (#481 landed first): never louder, only follow-ups in threads the agent is
        part of go quiet until the flags flip."""
        outcomes = self.outcomes(flags_on=True, plugin=True)
        if self.fork_core:
            self.assertSameAsFork(self.outcomes(flags_on=True, plugin=False))  # the fork alone: the reference holds
            self.assertSameAsFork(outcomes)
            return
        self.assertFalse({k for k, v in outcomes.items() if v and not FORK[k]})
        self.assertIn(f"{LR} joined plain", {k for k, v in outcomes.items() if FORK[k] and not v})

    def test_flags_off_without_the_plugin_answers_threads_it_must_not(self):
        outcomes = self.outcomes(flags_on=False, plugin=False)
        extra = {k for k, v in outcomes.items() if v and not FORK[k]}
        self.assertIn(f"{UF} stranger plain", extra)  # an unlisted free channel: every thread
        self.assertFalse({k for k, v in outcomes.items() if FORK[k] and not v})

if __name__ == "__main__":
    unittest.main()
