"""Requests from Linear with the Linear platform off: the bridge decides every one itself (intake.py).

The entry scenarios run again through the real inbox drain, with no conversation adapter behind it. Cases
about the conversation are replaced by what a person sees without one."""
from __future__ import annotations

import json
import time
import unittest
import uuid
from unittest.mock import patch

from test_linear_delegation_entry_scenarios import CORE, DelegationEntryScenarios as Entry, ISSUE, USER
from hermes_fleet_linear_plugin import intake, senders
from hermes_fleet_linear_plugin.api import LinearError


if CORE is None:
    from hermes_cli import kanban_db as kb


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
        self.assertEqual((self.board.get(task_id).status, self.inbox_status("stop")), ("running", "pending"))
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual((self.board.get(task_id).status, self.inbox_status("stop")), ("blocked", "imported"))

    async def test_a_stop_on_an_issue_given_to_someone_else_is_answered_and_never_stops_later_work(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.authority.issues[ISSUE]["delegate"] = {"id": "another-agent"}
        await self.ingest(self.prompt("session-1", "stop-1", "Stop", signal="stop"), "stop")
        self.assertEqual(self.inbox_status("stop"), "imported")
        self.assertIn("didn't act on this Stop", self.activities("session-1")[-1][1])
        self.assertEqual(self.board.get(task_id).status, "ready")

    async def test_a_message_prepared_but_never_written_is_answered_not_lost(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        comment = {"id": "c1", "body": "@agent use staging", "userId": USER, "issueId": ISSUE}
        requests = {"note": self.prompt("session-1", "n1", "Use blue."),
                    "mention": self.session_event("mention-session", comment=comment)}
        with patch.object(self.board, "comment", side_effect=LinearError("board busy")):
            for name, event in requests.items():
                with self.assertRaises(LinearError):
                    await self.ingest(event, name)
        self.finish(task_id)
        for name, event in reversed(requests.items()):  # the note waits for the mention that arrived with it
            await self.ingest(event, name)
        self.assertEqual(self.comments(task_id), [])
        self.assertIn("your note wasn't passed on", self.activities("session-1")[-1][1])
        self.assertEqual(self.activities("mention-session")[-1][0], "response")

    async def test_a_message_after_the_finished_task_was_archived_says_to_open_a_new_issue(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.finish(task_id)
        with self.board.conn() as conn:
            self.assertTrue(kb.archive_task(conn, task_id))
        await self.ingest(self.prompt("session-1", "n1", "Hello?"), "note")
        self.assertIn("Open a new issue", self.activities("session-1")[-1][1])

    async def test_a_stop_still_works_after_the_delegate_was_removed(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.authority.issues[ISSUE]["delegate"] = None
        await self.ingest(self.prompt("session-1", "stop-1", "Stop", signal="stop"), "stop")
        self.assertEqual(self.board.get(task_id).status, "blocked")

    async def test_a_message_sent_before_the_work_started_reaches_its_worker(self):
        with patch.object(self.board, "discover", side_effect=LinearError("board locked", retryable=False)):
            with self.assertRaises(LinearError):
                await self.ingest(self.delegation(), "delegation")
            with self.assertRaises(LinearError):
                await self.ingest(self.prompt("session-1", "n1", "Only count Python files."), "note")
        for _ in range(2):
            self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.comments(self.assert_one_owner()), ["Only count Python files."])
        self.assertEqual(self.inbox_status("note"), "imported")
        self.assertNotIn("response", [kind for kind, _ in self.activities("session-1")])

    async def test_a_message_that_overtakes_its_delegation_waits_a_moment_for_it(self):
        delegation = self.delegation()
        with self.assertRaises(LinearError):
            await self.ingest(self.prompt("session-1", "n1", "Only count Python files."), "note")
        self.assertEqual(self.activities("session-1"), [])
        await self.ingest(delegation, "delegation")
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.comments(self.assert_one_owner()), ["Only count Python files."])

    async def test_a_message_with_no_work_coming_is_answered(self):
        self.delegation()  # its session exists, but nothing ever asked for work on this issue
        self.authority.issues[ISSUE]["delegate"] = None
        await self.ingest(self.prompt("session-1", "n1", "Hello?"), "note")
        self.assertIn("Delegate the issue", self.activities("session-1")[-1][1])

    async def test_a_start_that_keeps_failing_says_so_and_never_promises_a_retry_it_will_not_make(self):
        event = self.delegation()
        with patch.object(self.board, "discover", side_effect=ValueError("bad board")):
            for _ in range(4):
                with self.assertRaises(LinearError):
                    await self.ingest(event, "delegation")
            late = self.bridge.clock() + intake.INTAKE_RETRY_S + 1
            with patch.object(self.bridge, "clock", lambda: late):
                await self.ingest(event, "delegation")
                self.assertEqual(self.activities("session-1")[-1], ("response", intake.START_PARKED))
        self.assertEqual(self.inbox_status("delegation"), "failed")

    async def test_an_older_request_the_work_did_not_come_from_is_answered(self):
        with patch.object(self.board, "discover", side_effect=LinearError("board locked", retryable=False)):
            with self.assertRaises(LinearError):
                await self.ingest(self.delegation("session-1", at=time.time() - 60), "older")
        with self.inbox._connect() as db:
            db.execute("UPDATE deliveries SET status='hold'")
        await self.ingest(self.delegation("session-2"), "newer")
        with self.inbox._connect() as db:
            db.execute("UPDATE deliveries SET status='pending' WHERE delivery_id='older'")
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.bridge.flush()
        self.assertEqual(self.activities("session-1")[-1], ("response", intake.ELSEWHERE))
        self.assert_one_owner()

    async def test_a_mention_that_starts_work_carries_its_words_and_a_redelivery_does_nothing(self):
        comment = {"id": "c1", "body": "@agent count only Python files", "userId": USER, "issueId": ISSUE}
        event = self.session_event("mention-session", comment=comment)
        await self.ingest(event, "mention")
        task_id = self.assert_one_owner()
        self.assertIn("count only Python files", self.board.get(task_id).body)
        again = {**comment, "body": "@agent use staging"}
        event = self.session_event("second-mention", comment=again)
        await self.ingest(event, "noted")
        self.finish(task_id)
        said = self.activities("second-mention")
        await self.ingest(event, "noted-again")
        self.assertEqual((self.activities("second-mention"), self.tasks()), (said, [task_id]))

    async def test_a_message_after_a_closed_issue_reopened_says_how_to_restart(self):
        await self.ingest(self.delegation())
        self.closed_in_linear("Canceled")
        self.closed_in_linear("Todo")
        await self.ingest(self.prompt("session-1", "n1", "Hello?"), "note")
        self.assertIn("Delegate the issue again", self.activities("session-1")[-1][1])

    async def test_a_stop_that_arrives_during_a_long_queue_does_not_wait_for_it(self):
        await self.ingest(self.delegation())
        order = []
        real = intake.take
        def take(bridge, event, *rest):
            order.append(event["agentActivity"]["id"])
            if order == ["n1"]:
                self.inbox.enqueue(self.route, "stop", json.dumps(self.prompt("session-1", "stop-1", "Stop", signal="stop")).encode())
            return real(bridge, event, *rest)
        for name in ("n1", "n2", "n3"):
            self.inbox.enqueue(self.route, name, json.dumps(self.prompt("session-1", name, "Note.")).encode())
        with patch.object(intake, "take", take):
            for _ in range(3):
                self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(order[:2], ["n1", "stop-1"])
        self.assertEqual(sorted(order), ["n1", "n2", "n3", "stop-1"])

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
