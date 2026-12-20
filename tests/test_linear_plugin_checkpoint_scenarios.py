"""Checkpoints the Linear plugin carries itself, on real Core Kanban (HERMES_AGENT_SRC).

A worker's ``linear_work_reference`` checkpoint is a stock redacted comment. The reporting service
posts it once on the linked Linear issue and sends one line to each Telegram and Slack subscription of
the card, linked or not, through Core's ``send_message``: at least once, never twice for one id and
chat. An older Core's own checkpoint event still reaches Linear and is never sent from here.
"""
from __future__ import annotations

import json
import os
import sqlite3
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_linear_chat_entrust_scenarios as entrust
from test_linear_chat_entrust_scenarios import NEW_ISSUE, kb, kbn

from hermes_fleet_linear_plugin import checkpoints, work
from hermes_fleet_linear_plugin.bridge import Bridge
from hermes_fleet_linear_plugin.store import GIVE_UP_AFTER, Store

TELEGRAM = {"platform": "telegram", "chat_id": "-1001234567890", "thread_id": "42"}
SLACK = {"platform": "slack", "chat_id": "C0123456789", "thread_id": "1700000000.000100"}
DESKTOP = {"platform": "local", "chat_id": "desktop-session", "thread_id": ""}


@unittest.skipIf(entrust.CORE is not None, f"native upstream source unavailable ({entrust.CORE})")
class PluginCheckpointScenarios(unittest.TestCase):
    setUp = entrust.ChatEntrustScenarios.setUp
    ask, create, flush = entrust.ChatEntrustScenarios.ask, entrust.ChatEntrustScenarios.create, entrust.ChatEntrustScenarios.flush
    issue_comments = entrust.ChatEntrustScenarios.issue_comments

    def tick(self, *, failing: bool = False):
        """One reporting pass as the service makes it: the native pump, the chat lines, the Linear writes."""
        def send(platform, chat_id, thread_id, text):
            if failing:
                return "Adapter send failed: network"
            self.lines.append((platform, chat_id, thread_id, text))
            return None
        with patch.object(checkpoints, "send_line", side_effect=send):
            self.bridge.pump_kanban()
            checkpoints.deliver(self.bridge)
            self.bridge.flush()

    def running_card(self, *, linked: bool = True):
        self.lines: list[tuple] = []
        if linked:
            reply = self.create(start_work=True)
            self.assertTrue(reply["ok"], reply)
            task_id = reply["native"]["task_id"]
            with self.board.conn() as conn:  # the chat that asked is telegram:chat-1:thread-1; use real ids here
                kbn.remove_notify_sub(conn, task_id=task_id, platform="telegram", chat_id="chat-1", thread_id="thread-1")
            self.flush()
        else:
            with self.board.conn() as conn:
                task_id = kb.create_task(conn, title="Nightly backup check", assignee="default")
        with self.board.conn() as conn:
            for sub in (TELEGRAM, SLACK, DESKTOP):
                kbn.add_notify_sub(conn, task_id=task_id, **sub)
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
            run_id = kb.get_task(conn, task_id).current_run_id
        self.flush()
        return task_id, run_id

    def checkpoint(self, task_id, run_id, body, checkpoint_id=None):
        return checkpoints.write(self.board.board or "default", task_id, run_id,
                                 checkpoint_id or str(uuid.uuid4()), checkpoints.prepare_body(body))

    def checkpoint_comments(self, task_id):
        with self.board.conn() as conn:
            return [c for c in kb.list_comments(conn, task_id) if c.author.startswith(checkpoints.AUTHOR_PREFIX)]

    # -- scenarios -------------------------------------------------------------------------------
    def test_linked_card_gets_one_issue_comment_and_one_line_per_chat(self):
        task_id, run_id = self.running_card()
        before = list(self.issue_comments(NEW_ISSUE))
        self.checkpoint(task_id, run_id, "Proxy deployed to staging. Production goes next.")
        self.tick()
        new = self.issue_comments(NEW_ISSUE)[len(before):]
        self.assertEqual(new, ["Proxy deployed to staging. Production goes next."])
        self.assertEqual(sorted(self.lines), sorted([
            ("telegram", "-1001234567890", "42", "Proxy deployed to staging. Production goes next."),
            ("slack", "C0123456789", "1700000000.000100", "Proxy deployed to staging. Production goes next.")]))
        # Nothing more on later passes, and the stock comment event wakes no chat by itself.
        self.tick()
        self.assertEqual(len(self.lines), 2)
        self.assertEqual(self.issue_comments(NEW_ISSUE)[len(before):], new)

    def test_a_retry_with_the_same_id_writes_and_sends_nothing_twice(self):
        task_id, run_id = self.running_card()
        before = list(self.issue_comments(NEW_ISSUE))
        ident = str(uuid.uuid4())
        first = self.checkpoint(task_id, run_id, "Proxy deployed to staging.", ident)
        self.tick()
        again = self.checkpoint(task_id, run_id, "Proxy deployed to staging.", ident)
        self.assertEqual((first["repeated"], again["repeated"]), (False, True))
        self.assertEqual(again["comment_id"], first["comment_id"])
        self.tick()
        self.assertEqual(len(self.checkpoint_comments(task_id)), 1)
        self.assertEqual(self.issue_comments(NEW_ISSUE)[len(before):], ["Proxy deployed to staging."])
        self.assertEqual(len(self.lines), 2)
        # A used id with other text is refused, not a second checkpoint.
        with self.assertRaises(checkpoints.Refused):
            self.checkpoint(task_id, run_id, "Something else.", ident)
        # Reading the board again from the start (a lost cursor) queues nothing new either.
        with self.bridge.store._tx() as db:
            db.execute("DELETE FROM metadata WHERE key LIKE 'checkpoint-cursor:%'")
        self.bridge.__dict__.pop("_checkpoint_boards", None)
        self.tick()
        self.assertEqual(len(self.lines), 2)

    def test_a_restart_mid_send_sends_again_and_then_never(self):
        task_id, run_id = self.running_card()
        now = [self.bridge.clock()]
        self.bridge.clock = lambda: now[0]
        self.checkpoint(task_id, run_id, "Proxy deployed to staging.")
        # The gateway stops inside the first send: the attempt is recorded, the outcome never is.
        def stopped(*_args):
            raise KeyboardInterrupt
        with patch.object(checkpoints, "send_line", side_effect=stopped):
            self.bridge.pump_kanban()
            checkpoints._queue(self.bridge)
            with self.assertRaises(KeyboardInterrupt):
                checkpoints._send_due(self.bridge)
        # A new service on the same state database (the restart) sends it once its backoff passed.
        self.bridge = Bridge(Store(self.home / "linear.db"), self.authority.api(scope=None), self.board, profile="default")
        self.bridge.profile_home, self.bridge.clock = self.home, lambda: now[0]
        self.tick()
        self.assertEqual(len(self.lines), 1)  # the chat whose send was cut short waits for its backoff
        now[0] += 61
        self.tick()
        self.assertEqual(sorted(line[0] for line in self.lines), ["slack", "telegram"])
        now[0] += 7200
        self.tick()
        self.assertEqual(len(self.lines), 2)

    def test_failed_sends_retry_on_the_outbox_schedule_and_give_up_after_a_day(self):
        task_id, run_id = self.running_card(linked=False)
        now = [self.bridge.clock()]
        self.bridge.clock = lambda: now[0]
        self.checkpoint(task_id, run_id, "Backup verified.")
        self.tick(failing=True)
        rows = self.chat_rows()
        self.assertEqual([(r["attempts"], r["state"]) for r in rows], [(1, "pending"), (1, "pending")])
        self.tick(failing=True)  # not due yet: no second attempt within the first minute
        self.assertEqual([r["attempts"] for r in self.chat_rows()], [1, 1])
        now[0] += 60
        self.tick(failing=True)
        self.assertEqual([r["attempts"] for r in self.chat_rows()], [2, 2])
        now[0] += GIVE_UP_AFTER
        self.tick()
        self.assertEqual([r["state"] for r in self.chat_rows()], ["failed", "failed"])
        self.assertEqual(self.lines, [])

    def test_a_card_not_linked_to_linear_still_reaches_its_chats(self):
        task_id, run_id = self.running_card(linked=False)
        comments_before = list(self.authority.comment_bodies)
        self.checkpoint(task_id, run_id, "Backup verified. Nothing is needed from you.")
        self.tick()
        self.assertEqual(sorted(self.lines), sorted([
            ("telegram", "-1001234567890", "42", "Backup verified. Nothing is needed from you."),
            ("slack", "C0123456789", "1700000000.000100", "Backup verified. Nothing is needed from you.")]))
        self.assertEqual(self.authority.comment_bodies, comments_before)  # no Linear write

    def test_an_older_core_checkpoint_event_reaches_linear_but_no_chat(self):
        task_id, run_id = self.running_card()
        before = list(self.issue_comments(NEW_ISSUE))
        with self.board.conn() as conn, kb.write_txn(conn):
            comment = kb.add_comment(conn, task_id, "worker", "Proxy deployed to staging.")
            kb._append_event(conn, task_id, "checkpoint", {"author": "worker", "body": "Proxy deployed to staging.",
                                                          "comment_id": comment, "request_id": str(uuid.uuid4())})
        self.tick()
        self.assertEqual(self.issue_comments(NEW_ISSUE)[len(before):], ["Proxy deployed to staging."])
        self.assertEqual(self.lines, [])

    def test_the_worker_action_redacts_and_needs_the_current_run(self):
        task_id, run_id = self.running_card(linked=False)
        context = work.WorkContext(home=str(self.home), profile="default", session_id="worker-session")
        current = {"work": {"board": self.board.board or "default", "task_id": task_id, "run_id": run_id}}
        secret = "sk-" + "a1B2c3D4" * 6
        with patch.object(work, "_run", return_value=current):
            written = work.checkpoint(context, {}, f"Deployed with key {secret} to https://user:pw@example.com/x.",
                                      str(uuid.uuid4()))
            self.assertFalse(written["repeated"])
            with self.assertRaises(checkpoints.Refused):
                work.checkpoint(context, {}, "Fine.", "not-a-uuid")
            with self.assertRaises(checkpoints.Refused):
                work.checkpoint(context, {}, "   ", str(uuid.uuid4()))
            with self.assertRaises(checkpoints.Refused):
                work.checkpoint(context, {}, "x" * (checkpoints.BODY_LIMIT + 1), str(uuid.uuid4()))
        stored = self.checkpoint_comments(task_id)
        self.assertEqual(len(stored), 1)
        self.assertNotIn(secret, stored[0].body)
        self.assertNotIn("user:pw", stored[0].body)
        with self.board.conn() as conn:
            kb.complete_task(conn, task_id, summary="done")
        with patch.object(work, "_run", return_value=current), self.assertRaises(checkpoints.Refused):
            work.checkpoint(context, {}, "Too late.", str(uuid.uuid4()))

    def test_stock_send_message_takes_every_subscription_target(self):
        """Core's send_message (target parsing, egress check, platform config) accepts each subscribed chat;
        only the network send is replaced."""
        import gateway.outbound.send as send
        seen = []

        async def network(platform, pconfig, chat_id, message, thread_id=None, **_):
            seen.append((getattr(platform, "value", platform), chat_id, thread_id, message))
            return {"success": True, "message_id": "1"}
        tokens = {"TELEGRAM_BOT_TOKEN": "123456:fixture", "SLACK_BOT_TOKEN": "xoxb-fixture"}
        with patch.dict(os.environ, tokens), patch.object(send, "_send_to_platform", network):
            for sub in (TELEGRAM, SLACK, {**TELEGRAM, "thread_id": ""}, {**SLACK, "chat_id": "D0123456789", "thread_id": ""}):
                self.assertIsNone(checkpoints.send_line(sub["platform"], sub["chat_id"], sub["thread_id"], "Proxy deployed."))
        self.assertEqual(seen, [("telegram", "-1001234567890", "42", "Proxy deployed."),
                                ("slack", "C0123456789", "1700000000.000100", "Proxy deployed."),
                                ("telegram", "-1001234567890", None, "Proxy deployed."),
                                ("slack", "D0123456789", None, "Proxy deployed.")])

    def chat_rows(self):
        with closing(sqlite3.connect(self.home / "linear.db")) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM chat_outbox ORDER BY rowid")]


if __name__ == "__main__":
    unittest.main()
