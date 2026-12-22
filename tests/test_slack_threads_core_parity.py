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
CHANNELS = (LF, LR, UF, UR, MP)
LISTED = [LF, LR]
# Threads: one with an agent session, someone else's, one the bot posted, one the agent was @-mentioned in
# earlier (by a message in the same run), one whose root @-mentions the bot (seen only through the API).
THREADS = {"joined": "100.000", "stranger": "200.000", "bot-root": "300.000", "mentioned-before": "400.000",
           "parent-mention": "500.000"}
PART_OF = ("joined", "bot-root", "mentioned-before", "parent-mention")
REPLIES = {"plain": "sounds good", "command": "!stop", "edit": "sounds better", "other-user": "<@UOTHER> can you check"}


def _fork_expected() -> dict[str, bool]:
    """What the fork admitted (strict_mention and thread_require_mention on, the fork key = LISTED,
    ignore_other_user_mentions on). Un-mentioned replies, edits and commands count only in a listed
    channel's thread the agent is part of; a message addressed to someone else never counts."""
    out = {}
    for ch in CHANNELS:
        out[f"{ch} top-level"] = ch not in (LR, UR)
        out[f"{ch} root bookkeeping"] = False
        for kind in THREADS:
            out[f"{ch} {kind} mention"] = True
            for reply in ("plain", "command", "edit"):
                out[f"{ch} {kind} {reply}"] = ch in LISTED and kind in PART_OF
            out[f"{ch} {kind} other-user"] = False
    return out


FORK = _fork_expected()


def _messages():
    """Each scenario is a list of events; its outcome is whether the LAST one reached the agent."""
    n = [0]

    def ts():
        n[0] += 1
        return f"{600 + n[0]}.1"

    def event(channel, text, thread_ts=None, stamp=None):
        e = {"type": "message", "channel": channel, "channel_type": "mpim" if channel == MP else "channel",
             "team": "T1", "user": "U1", "text": text, "ts": stamp or ts()}
        e["client_msg_id"] = "m" + e["ts"]
        if thread_ts:
            e["thread_ts"] = thread_ts
        return e

    def edit(channel, thread_ts):
        reply_ts = ts()
        return {"type": "message", "subtype": "message_changed", "channel": channel, "team": "T1",
                "channel_type": "mpim" if channel == MP else "channel", "ts": ts(), "event_ts": "",
                "message": {"type": "message", "user": "U1", "text": REPLIES["edit"], "ts": reply_ts,
                            "thread_ts": thread_ts, "edited": {"user": "U1", "ts": reply_ts}},
                "previous_message": {"type": "message", "user": "U1", "text": REPLIES["plain"], "ts": reply_ts}}

    out = {}
    for ch in CHANNELS:
        for kind, thread in THREADS.items():
            lead = [event(ch, "<@UBOT> please watch this", thread)] if kind == "mentioned-before" else []
            out[f"{ch} {kind} mention"] = lead + [event(ch, "<@UBOT> look", thread)]
            for reply in ("plain", "command", "other-user"):
                out[f"{ch} {kind} {reply}"] = lead + [event(ch, REPLIES[reply], thread)]
            out[f"{ch} {kind} edit"] = lead + [edit(ch, thread)]
        out[f"{ch} top-level"] = [event(ch, "hello all")]
        root = ts()
        out[f"{ch} root bookkeeping"] = [{
            "type": "message", "subtype": "message_changed", "channel": ch, "team": "T1", "ts": ts(),
            "event_ts": "999.1", "channel_type": "mpim" if ch == MP else "channel",
            "message": {"type": "message", "user": "U1", "text": "root", "ts": root, "thread_ts": root, "reply_count": 3},
            "previous_message": {"text": "root", "ts": root}}]
    return out


@unittest.skipUnless(SOURCE, "needs the Core checkout in HERMES_AGENT_SRC")
class SlackThreadsCoreParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.TemporaryDirectory()
        cls.saved_home = os.environ.get("HERMES_HOME")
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
        if cls.saved_home is None:
            os.environ.pop("HERMES_HOME", None)
        cls.home.cleanup()

    def adapter(self, flags_on: bool, *, stock: bool):
        """The agent shape the fork key served. ``stock`` on a fork Core leaves the fork key unset and turns the fork's
        thread-root replay drop off, which is what switchroom/hermes-agent#481 returns to upstream."""
        extra = {"allowed_channels": list(CHANNELS), "require_mention": False, "require_mention_channels": [LR, UR],
                 "strict_mention": flags_on, "thread_require_mention": flags_on, "ignore_other_user_mentions": True}
        if self.fork_core and not stock:
            extra["thread_participation_channels"] = LISTED
        a = self.SlackAdapter(self.PlatformConfig(extra=extra))
        if self.fork_core and stock:
            a._is_thread_parent_bookkeeping_change = lambda *args, **kw: False
        a._bot_user_id = "UBOT"
        a._team_bot_user_ids["T1"] = "UBOT"
        a._has_active_session_for_thread = lambda **kw: kw.get("thread_ts") == THREADS["joined"]

        async def nothing(**_):
            return ""

        async def parent_text(**kw):
            return "<@UBOT> look into this" if kw.get("thread_ts") == THREADS["parent-mention"] else ""

        async def person(*_, **__):
            return "Person"

        async def bot_root(**kw):
            return kw.get("thread_ts") == THREADS["bot-root"]
        a._fetch_thread_context, a._fetch_thread_parent_text = nothing, parent_text
        a._resolve_user_name, a._bot_authored_thread_root = person, bot_root
        return a

    def outcomes(self, *, flags_on: bool, plugin: bool, stock: bool = False) -> dict[str, bool]:
        from unittest import mock
        result = {}

        async def deliver(a, event, got):
            if plugin:
                passed = []

                async def nxt():
                    passed.append(True)
                body = {"event": event, "team_id": "T1", "authorizations": [{"user_id": "UBOT", "is_bot": True}]}
                await self.plugin.middleware_for(a)(body, nxt, {"bot_user_id": "UBOT"})
                if not passed:
                    return
            before = len(got)
            await a._handle_slack_message(dict(event))
            if plugin:
                got[before:] = [e for e in got[before:] if self.plugin.on_pre_gateway_dispatch(event=e) is None]

        async def one(name, events):
            a = self.adapter(flags_on, stock=stock)
            got = []

            async def capture(e):
                got.append(e)
            a.handle_message = capture
            for event in events[:-1]:
                await deliver(a, event, got)
            before = len(got)
            await deliver(a, events[-1], got)
            result[name] = len(got) > before

        with mock.patch.dict(sys.modules, self.stub_bolt):
            for name, events in _messages().items():
                asyncio.run(one(name, events))
        return result

    def differences(self, outcomes):
        extra = {k for k, v in outcomes.items() if v and not FORK[k]}
        missing = {k for k, v in outcomes.items() if FORK[k] and not v}
        return extra, missing

    def assertSameAsFork(self, outcomes):
        self.assertEqual(self.differences(outcomes), (set(), set()))

    def test_the_reference_is_what_the_fork_does(self):
        if self.fork_core:
            self.assertSameAsFork(self.outcomes(flags_on=True, plugin=False))
        else:  # no skip (the runner fails on skips): a stock Core alone must differ, or the plugin proves nothing
            self.assertNotEqual(self.differences(self.outcomes(flags_on=True, plugin=False, stock=True)), (set(), set()))

    def test_after_the_flags_flip_the_plugin_matches_the_fork(self):
        self.assertSameAsFork(self.outcomes(flags_on=False, plugin=True, stock=True))  # the end state
        if self.fork_core:
            self.assertSameAsFork(self.outcomes(flags_on=False, plugin=True))  # flags off before #481

    def test_before_the_flags_flip(self):
        """Plugin loaded, flags still on. Beside the fork key nothing doubles or goes missing. On a stock
        adapter (#481 first) it is never louder; only follow-ups in threads the agent is part of go quiet."""
        if self.fork_core:
            self.assertSameAsFork(self.outcomes(flags_on=True, plugin=True))
        extra, missing = self.differences(self.outcomes(flags_on=True, plugin=True, stock=True))
        self.assertEqual(extra, set())
        self.assertIn(f"{LR} joined plain", missing)
        self.assertTrue(all(not k.endswith((" mention", " top-level", " bookkeeping")) for k in missing), missing)

    def test_without_the_plugin_the_unsafe_states_are_loud(self):
        """Flags off without the plugin answers threads it must not; a stock adapter without the plugin also
        answers old thread roots again (bookkeeping) in free channels. Nothing the fork answered goes missing."""
        extra, missing = self.differences(self.outcomes(flags_on=False, plugin=False))
        self.assertIn(f"{UF} stranger plain", extra)
        self.assertEqual(missing, set())
        extra, _ = self.differences(self.outcomes(flags_on=True, plugin=False, stock=True))
        self.assertIn(f"{UF} root bookkeeping", extra)


if __name__ == "__main__":
    unittest.main()
