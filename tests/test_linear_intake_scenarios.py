"""Requests from Linear with the Linear platform off: the bridge decides every one itself (intake.py).

The entry scenarios run again through the real inbox drain, with no conversation adapter behind it. Cases
about the conversation are replaced by what a person sees without one."""
from __future__ import annotations

import json
import time
import unittest
import uuid
from unittest.mock import patch

from test_linear_delegation_entry_scenarios import CORE, DelegationEntryScenarios as Entry, ISSUE, USER, kb
from hermes_fleet_linear_plugin import intake, senders
from hermes_fleet_linear_plugin.api import LinearError


@unittest.skipIf(CORE is not None, f"native upstream source unavailable ({CORE})")
class IntakeScenarios(Entry):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bridge.native_ingress = None
        self.enterContext(patch.object(senders, "configured", lambda: self.allowed))

    async def ingest(self, event, delivery_id=None):
        """One reporting pass over the inbox. Raises, as the adapter did, while the delivery stays pending."""
        delivery_id = delivery_id or str(uuid.uuid4())
        self.inbox.enqueue(self.route, delivery_id, json.dumps(event, separators=(",", ":")).encode())
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        if self.inbox_status(delivery_id) == "pending":
            raise LinearError("still pending")
        return delivery_id

    def finish(self, task_id, result="Counted every directory."):
        with self.board.conn() as conn:
            claim = kb.claim_task(conn, task_id, claimer="native-test-worker")
            self.assertTrue(kb.complete_task(conn, task_id, expected_run_id=claim.current_run_id, result=result))
        self.reconcile()

    # -- this app's own delegation of untracked work: only an open list lets it start -------------
    async def test_refused_creatorless_delegation_is_answered_once_and_not_retried(self):
        self.allowed.add("*")
        await super().test_refused_creatorless_delegation_is_answered_once_and_not_retried()

    async def test_a_stop_before_the_start_is_answered_once_and_consumed(self):
        self.allowed.add("*")
        await super().test_a_stop_before_the_start_is_answered_once_and_consumed()

    test_failure_after_a_refusal_retries_without_posting_it_again = None  # about the adapter's own inbox ACK

    # -- what a person sees without a conversation ---------------------------
    async def test_mention_question_stays_a_conversation_and_starts_nothing(self):
        comment = {"id": "c1", "body": "@agent how many directories are there?", "userId": USER, "issueId": ISSUE}
        self.authority.issues[ISSUE]["delegate"] = None
        delivery = await self.ingest(self.session_event("mention-session", comment=comment))
        self.assertEqual((self.inbox_status(delivery), self.tasks()), ("imported", []))
        self.assertEqual(self.activities("mention-session"), [("response", intake.NOT_DELEGATED)])

    async def test_a_prompt_on_finished_work_keeps_the_conversation(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.finish(task_id)
        delivery = await self.ingest(self.prompt("session-1", "after-done", "How many were there?"), "late")
        self.assertEqual(self.inbox_status(delivery), "imported")
        kind, answer = self.activities("session-1")[-1]
        self.assertEqual(kind, "response")
        self.assertIn("finished", answer)
        self.assertIn("new issue", answer)
        self.assertEqual((self.comments(task_id), self.board.get(task_id).status), ([], "done"))

    async def test_redelegation_after_finished_work_reaches_the_agent_instead_of_a_dead_end(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.finish(task_id)
        await self.ingest(self.delegation("session-2"), "redelegated")
        self.assertEqual(self.activities("session-2")[-1][0], "response")
        self.assertEqual(self.tasks(), [task_id])

    # -- a request is never dropped on a passing failure -----------------------
    async def test_an_unreadable_linear_keeps_every_kind_of_request_until_it_answers(self):
        task_id = self.work_on()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        for final in (LinearError("GraphQL error", retryable=False), LinearError("Linear unreachable")):
            for name, event in (("delegation", self.delegation("session-9")), ("note", self.prompt("echo-session", "n1", "Use blue.")),
                                ("stop", self.prompt("echo-session", "s1", "Stop", signal="stop"))):
                with self.subTest(name), patch.object(self.bridge.api, "agent_session", side_effect=final):
                    with self.assertRaises(LinearError):
                        await self.ingest(event, f"{name}-{final.retryable}")
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.comments(task_id), ["Use blue."])
        self.assertEqual(self.board.get(task_id).status, "blocked")  # the Stop took effect
        self.assertEqual(self.assert_one_owner(), task_id)

    async def test_an_unverified_stop_is_retried_until_it_stops_the_task(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id, claimer="native-test-worker")
        with patch.object(self.bridge, "_stop", return_value=False), self.assertRaises(LinearError):
            await self.ingest(self.prompt("session-1", "stop-1", "Stop", signal="stop"), "stop")
        self.assertEqual(self.board.get(task_id).status, "running")

    async def test_a_restart_in_the_middle_of_a_request_loses_nothing_and_repeats_nothing(self):
        from hermes_fleet_linear_plugin.bridge import Bridge
        from hermes_fleet_linear_plugin.store import Store
        event = self.delegation()
        with patch.object(self.bridge, "release_parked", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            await self.ingest(event, "interrupted")  # the process dies after the task was created and linked
        self.assertEqual(self.inbox_status("interrupted"), "pending")
        self.bridge = Bridge(Store(self.home / "linear.db"), self.authority.api(scope=None), self.board, profile="default")
        self.bridge.profile_home = self.home
        self.bridge.recover(self.inbox.database)
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.inbox_status("interrupted"), "imported")
        self.assertEqual(self.board.get(self.assert_one_owner()).status, "ready")

    async def test_a_note_older_than_the_last_update_is_still_passed_on(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.bridge.store.update(ISSUE, last_updated_at=(time.time() + 60) * 1000)
        await self.ingest(self.prompt("session-1", "n1", "Use blue."), "note")
        self.assertEqual(self.comments(task_id), ["Use blue."])


del Entry  # the base class's own copy runs in its own file


if __name__ == "__main__":
    unittest.main()
