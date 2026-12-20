"""HF-928: every linked task gets the same reporting contract, however its work started.

A task the plugin creates (Linear assignment, ``work_on``, ``create_issue`` with ``start_work``, ``take_over``)
carries the contract in its body. Any other linked task (``kanban_create`` then ``track``, a child card, an
existing chat task found by an assignment) gets it once per binding as a native comment. A closing summary
without Delivered / Evidence / Remaining is flagged on the issue rather than published as the result.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

import test_linear_native_bridge_scenarios as native
from linear_fake_api import contract_delivery
from hermes_fleet_linear_plugin.bridge import (
    CONTRACT_COMMENT, INCOMPLETE_NOTE, REPORTING_CONTRACT, REPORTING_MARKER, TASK_BODY, report_complete, note_author)

kb = getattr(native, "kb", None)
ISSUE = native.ISSUE
FULL = ("**Delivered**\n\nShipped the change.\n\n**Evidence**\n\nhttps://example.test/check/green\n\n"
        "**Remaining**\n\nNothing")


def contract_comments(fixture, task_id):
    return [c for c in fixture.comments(task_id) if c.body == CONTRACT_COMMENT.strip()]


@unittest.skipIf(native.CORE is not None, f"native source unavailable ({native.CORE})")
class ReportingContractScenarios(unittest.TestCase):
    def setUp(self):
        self.fixture = native.NativeBridgeScenarios()
        contract = contract_delivery()
        contract.start()
        self.addCleanup(contract.stop)
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.board = self.fixture.board

    # -- the shared text -------------------------------------------------------------------------
    def test_the_contract_is_one_text_in_the_body_and_the_comment(self):
        self.assertIn(REPORTING_CONTRACT, TASK_BODY)
        self.assertIn(REPORTING_MARKER, TASK_BODY)
        self.assertIn(REPORTING_CONTRACT, CONTRACT_COMMENT)
        for needle in ("linear_work_reference with action\n   checkpoint", "**Delivered**", "**Evidence**", "**Remaining**"):
            self.assertIn(needle, CONTRACT_COMMENT)
        self.assertNotIn("## Plan and progress (agent)", CONTRACT_COMMENT)  # one issue, no per-stage plan section
        self.assertNotIn("{", REPORTING_CONTRACT)  # TASK_BODY.format must leave it untouched

    # -- paths that create the task: the body carries it, no comment is added --------------------
    def test_linear_assignment_body_carries_the_contract_and_gets_no_comment(self):
        task_id = self.fixture.create()
        self.assertIn(REPORTING_CONTRACT, self.board.get(task_id).body)
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id)
        self.fixture.bridge.pump_kanban()
        self.assertEqual(contract_comments(self.fixture, task_id), [])

    # -- paths that link a task made elsewhere ---------------------------------------------------
    def tracked(self, *, status="ready"):
        with self.board.conn() as conn:
            task_id = kb.create_task(conn, title="Chat made task", assignee="default",
                                     body="Do the thing. No reporting words here.")
        self.fixture.bridge.track(ISSUE, task_id)
        if status == "running":
            with self.board.conn() as conn:
                kb.claim_task(conn, task_id)
        return task_id

    def test_track_gives_a_chat_created_task_the_contract_once(self):
        task_id = self.tracked()
        self.assertNotIn(REPORTING_MARKER, self.board.get(task_id).body)
        self.fixture.bridge.pump_kanban()
        found = contract_comments(self.fixture, task_id)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].author, note_author(f"reporting-contract:{ISSUE}:{task_id}"))
        self.assertFalse(found[0].author.startswith("linear:"))  # a note never ends a wait
        for _ in range(3):
            self.fixture.bridge.pump_kanban()
        self.assertEqual(len(contract_comments(self.fixture, task_id)), 1)

    def test_a_restart_does_not_repeat_it_and_the_comment_stays_for_the_resumed_worker(self):
        task_id = self.tracked(status="running")
        self.fixture.bridge.pump_kanban()
        restarted = self.fixture.make_bridge()
        restarted.recover()
        restarted.pump_kanban()
        self.assertEqual(len(contract_comments(self.fixture, task_id)), 1)
        # What a respawned worker reads: the same comment on the task.
        with self.board.conn() as conn:
            self.assertIn(CONTRACT_COMMENT.strip(), [c.body for c in kb.list_comments_after(conn, task_id)])

    def test_a_child_card_of_a_linked_task_gets_it_once_it_is_tracked_to_its_own_issue(self):
        import copy
        parent = self.tracked(status="running")
        child_issue = "00000000-0000-4000-8000-0000000000c1"
        record = copy.deepcopy(self.fixture.authority.issues[ISSUE])
        record.update(id=child_issue, identifier="OPS-2", url="https://linear.example/issue/OPS-2")
        record.pop("delegate", None)
        self.fixture.authority.issues[child_issue] = record
        with self.board.conn() as conn:
            child = kb.create_task(conn, title="OPS-2: child card", assignee="default", body="A bounded step", parents=[parent])
        self.fixture.bridge.pump_kanban()
        self.assertEqual(contract_comments(self.fixture, child), [])  # not linked: it reports nowhere yet
        self.fixture.bridge.track(child_issue, child)
        self.fixture.bridge.pump_kanban()
        self.assertEqual(len(contract_comments(self.fixture, child)), 1)
        self.assertEqual(len(contract_comments(self.fixture, parent)), 1)

    def test_an_existing_chat_task_found_by_an_assignment_gets_it(self):
        with self.board.conn() as conn:
            task_id = kb.create_task(conn, title="OPS-1: existing", assignee="default", created_by="operator",
                                     body=f"Linear issue {ISSUE}: https://linear.example/issue/OPS-1\nBrief with no contract",
                                     idempotency_key=f"chat-work:{ISSUE}")
        self.fixture.bridge.handle_webhook(self.fixture.event())
        self.assertEqual(self.fixture.store.get(ISSUE)["task_id"], task_id)
        self.fixture.bridge.pump_kanban()
        self.assertEqual(len(contract_comments(self.fixture, task_id)), 1)

    def seed_older_intent(self, task_id, state):
        # What an older build left: the same intent key with its own contract text.
        marker = f"reporting-contract:{ISSUE}:{task_id}"
        key = f"comment:{marker}"
        old_body = "This task is linked to a Linear issue.\n\nHow to work this task:\n1. Reconcile first. (older text)"
        adapter = self.fixture.bridge._binding_adapter(ISSUE)
        self.fixture.store.native_intent_prepare(key, {
            "kind": "comment", "issue_id": ISSUE, "task_id": task_id, "body": old_body,
            "profile": adapter.executor_profile, "board": adapter.board or "default", "marker": marker})
        comment_id = None
        if state != "lost":
            comment_id = adapter.comment(task_id, old_body, marker=marker, author=note_author(marker))
        if state == "applied":
            self.fixture.store.native_intent_settle(key, {"state": "applied", "comment_id": comment_id})
        return key, old_body

    def old_copies(self, task_id, old_body):
        return [c for c in self.fixture.comments(task_id) if c.body == old_body.strip()]

    def test_an_older_delivered_contract_is_not_posted_again(self):
        task_id = self.tracked()
        key, old_body = self.seed_older_intent(task_id, "applied")
        for _ in range(2):
            self.fixture.bridge.pump_kanban()
        self.assertEqual(len(self.old_copies(task_id, old_body)), 1)
        self.assertEqual(contract_comments(self.fixture, task_id), [])
        self.assertTrue(self.fixture.store.backoff_ready(f"_deliver_contract:{ISSUE}", self.fixture.bridge.clock()))

    def test_an_older_unsettled_contract_that_landed_is_adopted_not_repeated(self):
        task_id = self.tracked()
        key, old_body = self.seed_older_intent(task_id, "landed")
        self.fixture.bridge.pump_kanban()
        self.assertEqual(len(self.old_copies(task_id, old_body)), 1)
        self.assertEqual(contract_comments(self.fixture, task_id), [])
        self.assertEqual(self.fixture.store.native_intent(key)["state"], "applied")

    def test_an_older_unsettled_contract_that_never_landed_sends_the_current_text(self):
        task_id = self.tracked()
        key, old_body = self.seed_older_intent(task_id, "lost")
        self.fixture.bridge.pump_kanban()
        self.assertEqual(self.old_copies(task_id, old_body), [])
        self.assertEqual(len(contract_comments(self.fixture, task_id)), 1)
        self.assertEqual(self.fixture.store.native_intent(key)["state"], "applied")

    def test_a_crash_after_sending_the_current_text_for_an_older_intent_does_not_send_it_twice(self):
        task_id = self.tracked()
        key, old_body = self.seed_older_intent(task_id, "lost")
        marker = f"reporting-contract:{ISSUE}:{task_id}"
        # The lost path posted the current text, then the bridge stopped before settling the intent.
        self.fixture.bridge._binding_adapter(ISSUE).comment(task_id, CONTRACT_COMMENT, marker=marker,
                                                            author=note_author(marker))
        self.assertEqual(self.fixture.store.native_intent(key)["state"], "attempting")
        for _ in range(2):
            self.fixture.bridge.pump_kanban()
        self.assertEqual(len(contract_comments(self.fixture, task_id)), 1)
        self.assertEqual(self.old_copies(task_id, old_body), [])
        self.assertEqual(self.fixture.store.native_intent(key)["state"], "applied")

    def test_a_stopped_task_is_left_alone_until_it_runs(self):
        task_id = self.tracked()
        with self.board.conn() as conn:
            kb.block_task(conn, task_id, reason="operator Stop", kind="needs_input")
        before = [(e.id, e.kind) for e in self.board.history(task_id, 0)]
        self.fixture.bridge.pump_kanban()
        self.assertEqual([(e.id, e.kind) for e in self.board.history(task_id, 0)], before)
        with self.board.conn() as conn:
            kb.unblock_task(conn, task_id)
        self.fixture.bridge.pump_kanban()
        self.assertEqual(len(contract_comments(self.fixture, task_id)), 1)

    def test_a_finished_task_gets_nothing(self):
        task_id = self.tracked(status="running")
        with self.board.conn() as conn:
            kb.complete_task(conn, task_id, result=FULL)
        self.fixture.bridge.pump_kanban()
        self.assertEqual(contract_comments(self.fixture, task_id), [])

    # -- closeout --------------------------------------------------------------------------------
    def close_with(self, result):
        clock, remote, reporter, task_id = self.fixture.reporting_fixture("closeout-" + str(abs(hash(result))))
        reporter.flush()
        clock.now += 1
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=clock()):
            self.assertTrue(kb.complete_task(conn, task_id, result=result))
        reporter.pump_kanban()
        clock.now += 10
        reporter.flush()
        self.assertEqual(remote.state(ISSUE), "Done")
        done = [body for body in remote.bodies(ISSUE) if body.startswith("Done.")]
        self.assertEqual(len(done), 1)
        return done[0]

    def test_a_one_line_summary_is_flagged_on_the_issue(self):
        body = self.close_with("Fixed the quota widget, all good now.")
        self.assertIn("Fixed the quota widget", body)
        self.assertIn(INCOMPLETE_NOTE, body)

    def test_a_full_summary_is_published_unflagged(self):
        body = self.close_with(FULL)
        self.assertNotIn(INCOMPLETE_NOTE, body)
        self.assertTrue(report_complete(FULL))

    def test_a_long_full_report_is_not_flagged(self):
        long_report = "**Delivered**\n\n" + ("Detail line.\n" * 600) + "\n**Evidence**\n\nPR merged, CI green.\n\n**Remaining**\n\nNothing"
        self.assertGreater(len(long_report), 4000)
        body = self.close_with(long_report)
        self.assertNotIn(INCOMPLETE_NOTE, body)

    def test_report_complete_needs_all_three_sections(self):
        self.assertFalse(report_complete(""))
        self.assertFalse(report_complete("Done."))
        self.assertFalse(report_complete("**Delivered** x\n**Evidence** y"))
        self.assertTrue(report_complete("## Delivered\nx\n## Evidence\ny\n## Remaining\nNothing"))


if __name__ == "__main__":
    unittest.main()
