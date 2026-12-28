"""HF-850: a CI wait written with ``kanban_block(kind=dependency)`` is resumed by the plugin itself,
with its verdict, also when Core's block-loop breaker sent a repeated one to triage.

Real native task store (Core at HERMES_AGENT_SRC), real bridge, fake Linear and fake GitHub.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from linear_fake_api import Clock, FakeLinear, load_plugin

SOURCE = os.environ.get("HERMES_AGENT_SRC", "")
CORE = None
try:
    if not SOURCE:
        raise ImportError("HERMES_AGENT_SRC is not set")
    sys.path.insert(0, SOURCE)
    from hermes_cli import kanban_db as kb
except Exception as exc:
    CORE = str(exc)

plugin = load_plugin()
from hermes_fleet_linear_plugin import acceptance  # noqa: E402
from hermes_fleet_linear_plugin.api import LinearAPI  # noqa: E402
from hermes_fleet_linear_plugin.bridge import Bridge, Kanban  # noqa: E402
from hermes_fleet_linear_plugin.store import Store  # noqa: E402
from test_linear_ci_wait_scenarios import FakeGitHub, PR_URL, GAP  # noqa: E402

ISSUE = "issue-850"
CI_PARK = f"Pushed the fix; waiting for CI.\nCI gate: {PR_URL}"


@unittest.skipIf(CORE is not None, f"native upstream source unavailable ({CORE})")
class QuietWaitScenarios(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="linear-quiet-wait-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("HERMES_KANBAN_") and key != "HERMES_DELEGATED_CHILD_CONTEXT"}
        environment.update(HERMES_HOME=str(self.home), HERMES_KANBAN_HOME=str(self.home / "board"), HERMES_PROFILE="default")
        env = patch.dict(os.environ, environment, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.github = FakeGitHub()
        gh = patch.object(acceptance, "gh_api", self.github)
        gh.start()
        self.addCleanup(gh.stop)
        self.board = Kanban(profile="default", profile_home=self.home)
        self.clock = Clock()
        self.remote = FakeLinear(self.clock)
        self.addCleanup(self.remote.close)
        self.remote.add_issue(ISSUE, "HF-850", project=None)
        team = self.remote.issues[ISSUE]["team"]
        team["states"] = {"nodes": [*team["states"]["nodes"], {"id": "st-review", "name": "In Review", "type": "started"}]}
        self.remote.set_state(ISSUE, "Backlog")
        self.reporter = Bridge(Store(self.home / "linear.db"), LinearAPI(lambda: "synthetic", endpoint=self.remote.url, clock=self.clock),
                               self.board, profile="default", clock=self.clock)
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            self.task_id = kb.create_task(conn, title="Ship a fix", assignee="default", initial_status="blocked")
        self.reporter.track(ISSUE, self.task_id)
        self.advance(1)
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            kb.unblock_task(conn, self.task_id)
        self.reporter.pump_kanban()

    def advance(self, seconds):
        self.clock.now += seconds

    def claim(self, review=False):
        self.advance(1)
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            claimed = kb.claim_review_task(conn, self.task_id) if review else kb.claim_task(conn, self.task_id)
            self.assertIsNotNone(claimed)

    def park(self, reason=CI_PARK, kind="dependency", review=False):
        """The worker's kanban_block, as Core's tool runs it."""
        self.claim(review=review)
        self.advance(1)
        run_id = self.board.get(self.task_id).current_run_id
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            self.assertTrue(kb.block_task(conn, self.task_id, reason=reason, kind=kind, expected_run_id=run_id))
            kb._append_event(conn, self.task_id, "worker_result",
                             {"pid": 4242, "claim_lock": "host:1", "exit_code": 130, "last_output": ""}, run_id=run_id)
        self.reporter.pump_kanban()
        self.advance(10)
        self.reporter.flush()

    def park_event(self):
        return [e for e in self.board.history(self.task_id, 0) if e.kind in ("blocked", "block_loop_detected")][-1]

    def pump_after_gap(self):
        self.advance(GAP)
        self.reporter.pump_kanban()
        self.reporter.flush()

    def verdicts(self):
        with self.board.read_conn() as conn:
            return [c.body for c in self.board.comments(conn, self.task_id) if c.body.startswith("CI verdict:")]

    def test_repeated_ci_parks_each_resume_with_their_verdict(self):
        heads = ["c" * 40, "d" * 40, "e" * 40]
        for number, head in enumerate(heads, start=1):
            self.github.pr = {"state": "open", "merged": False, "head": {"sha": head}}
            self.park()
            # Core's block-loop breaker sends the second park to triage, and leaving triage resets its count.
            self.assertEqual(self.park_event().kind, "block_loop_detected" if number == 2 else "blocked")
            self.github.run(number, "CI", sha=head)
            self.pump_after_gap()
            self.assertEqual(self.board.get(self.task_id).status, "ready")
            self.assertEqual(len(self.verdicts()), number)
            self.assertIn(f"at {head}: passed", self.verdicts()[-1])
        # HF-889: neither the waits nor their verdicts are Linear comments; the worker reads the verdict.
        bodies = self.remote.bodies(ISSUE)
        self.assertFalse(any("Waiting for" in body or "CI passed" in body or "Waiting on you" in body
                             for body in bodies), bodies)

    def test_a_failed_and_a_timed_out_verdict_still_reach_the_worker(self):
        self.park()
        self.github.run(1, "CI", conclusion="failure")
        self.pump_after_gap()
        self.assertEqual(self.board.get(self.task_id).status, "ready")
        self.assertTrue(self.verdicts()[-1].startswith("CI verdict: failed"))
        self.assertFalse(any("CI failed" in body for body in self.remote.bodies(ISSUE)))

        self.github.pr = {"state": "open", "merged": False, "head": {"sha": "f" * 40}}
        self.park(reason=f"CI gate: {PR_URL} within 5m")
        self.github.run(2, "CI", status="in_progress", conclusion=None, sha="f" * 40)
        self.advance(6 * 60)
        self.pump_after_gap()
        self.assertEqual(self.board.get(self.task_id).status, "ready")
        self.assertTrue(self.verdicts()[-1].startswith("CI verdict: timed out"))
        self.assertFalse(any("timed out" in body for body in self.remote.bodies(ISSUE)))

    def test_a_park_from_review_resumes_into_review(self):
        self.claim()
        with self.board.conn() as conn:
            self.assertTrue(kb.request_review(conn, self.task_id, summary="ready",
                                              expected_run_id=self.board.get(self.task_id).current_run_id))
        self.park(review=True)
        park = self.park_event()
        self.assertEqual(park.payload["source_status"], "review")
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.assertEqual(self.board.get(self.task_id).status, "review")
        self.assertEqual(len(self.verdicts()), 1)

    def test_stop_during_a_quiet_park_wins(self):
        self.park()
        park = self.park_event()
        self.advance(1)
        self.assertTrue(self.board.stop(self.task_id, "linear:Stop requested"))
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.pump_after_gap()
        self.assertEqual(self.board.get(self.task_id).status, "blocked")
        self.assertEqual(self.verdicts(), [])
        self.assertFalse([e for e in self.board.history(self.task_id, 0) if e.kind == "unblocked" and e.id > park.id])


if __name__ == "__main__":
    unittest.main()
