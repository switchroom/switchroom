"""What a delegated worker is told to do, and what it is no longer asked for."""
from __future__ import annotations

import unittest

from linear_fake_api import load_plugin

load_plugin()
from hermes_fleet_linear_plugin.bridge import TASK_BODY  # noqa: E402


class WorkerTemplateTests(unittest.TestCase):
    def test_workers_are_not_asked_to_keep_a_plan_between_milestones(self):
        # 2026-12-20: one issue per piece of work; progress is published from the native task.
        for phrase in ("Status line says what is happening now", "indented sub-steps",
                       "only when a checklist item changes"):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, TASK_BODY)

    def test_workers_are_not_asked_for_timed_resends_or_per_step_heartbeats(self):
        # HF-917: each plan resend is a description write plus its issue read; a timed resend or a
        # heartbeat per sub-step costs Linear requests and says nothing new.
        for phrase in ("every 15 minutes", "sub-step begins", "kanban_heartbeat"):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, TASK_BODY)

    def test_code_changes_use_same_card_review(self):
        for phrase in ("kanban_request_review", "exact head SHA", "fresh reviewer run on this same task",
                       "required checks pass on that head", "Never create a separate review task"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, TASK_BODY)

    def test_workers_are_told_to_wait_without_sleep_loops(self):
        for phrase in ("Wait without sleep loops", "CI gate: <PR URL or OWNER/REPO@SHA>", "kanban_schedule",
                       "Delivery gate: <plugin>/<file> contains <exact text>", "Waits on: <KEY>",
                       "end the run",
                       "process_manage wait", "cronjob"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, TASK_BODY)
        TASK_BODY.format(ident="ABC-1", url="https://linear.app/x/issue/ABC-1", context="")


if __name__ == "__main__":
    unittest.main()
