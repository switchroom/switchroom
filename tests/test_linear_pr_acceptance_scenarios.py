"""Native Done is Linear Done (F28, Ken 23 Nov 2026), on real pinned Core tasks.

A PR named as evidence no longer gates Done: the closing response (which completes the Agent
Session) carries the PR's current state, and nothing waits on its checks. Closeouts an older build
left waiting on PR acceptance (In Review, or Blocked "could not be verified") are closed out again
as Done through the same path. One fake ``gh`` answers at the subprocess boundary.
"""
import json
import os
import subprocess
import time
import unittest
from unittest.mock import patch

import test_linear_delegate_routing_scenarios as routing
from linear_fake_api import SELF, STATES

IN_REVIEW = {"id": "st-review", "name": "In Review", "type": "started"}
REPO = "acme/app"
PR = f"https://github.com/{REPO}/pull/7"
SHA = "c" * 40
SUMMARY = f"Fixed the receipts drill-down in {PR}."

class FakeGh:
    """``gh api`` for one repository: the PR and its exact-head Actions runs (no required checks)."""

    def __init__(self):
        self.calls = []
        self.pr_state, self.merged = "closed", True
        self.runs = [{"status": "completed", "conclusion": "success"}]
        self.refused = False
        self.real_run = subprocess.run

    def run(self, command, *args, **kwargs):
        if not (isinstance(command, list) and command[:2] == ["gh", "api"]):
            return self.real_run(command, *args, **kwargs)
        endpoint = command[2]
        self.calls.append(endpoint)
        if self.refused:
            raise subprocess.CalledProcessError(1, command, output="", stderr="gh: Forbidden (HTTP 403)")
        if endpoint == f"repos/{REPO}/pulls/7":
            reply = {"state": self.pr_state, "merged": self.merged, "head": {"sha": SHA}, "base": {"ref": "main"}}
        elif endpoint.startswith(f"repos/{REPO}/actions/runs?head_sha={SHA}&"):
            runs = [dict(run, id=index, head_sha=SHA) for index, run in enumerate(self.runs, start=1)]
            reply = {"total_count": len(runs), "workflow_runs": runs}
        else:
            raise subprocess.CalledProcessError(1, command, output="", stderr="gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(reply), stderr="")


@unittest.skipUnless(os.environ.get("HERMES_AGENT_SRC"), "requires explicit native source")
class NativeDoneIsLinearDoneScenarios(unittest.TestCase):
    def setUp(self):
        # The fixture of test_linear_status_follows_work_scenarios: a team with In Review and Blocked.
        self.fixture = routing.DelegateRoutingScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.remote.history.pop("issue-1", None)
        self.clock = self.fixture.fixture.clock
        self.clock.now = time.time() - 5
        self.fixture.remote.set_delegate("issue-1", {"id": SELF}, actor=SELF)
        self.states = [*STATES, IN_REVIEW]
        self.fixture.issue["team"]["states"]["nodes"] = self.states
        self.bridge, self.board, self.remote = self.fixture.bridge, self.fixture.board, self.fixture.remote
        self.gh = FakeGh()
        runner = patch("subprocess.run", self.gh.run)
        runner.start()
        self.addCleanup(runner.stop)

    def task(self, *, claim=False):
        with self.board.conn() as db:
            task = self.board.kb.create_task(db, title="Native work", board=self.board.board,
                assignee=self.board.executor_profile, created_by="operator",
                body="Linear issue issue-1: " + self.fixture.issue["url"])
            run = self.board.kb.claim_task(db, task, claimer="native-worker").current_run_id if claim else None
        self.bridge.track("issue-1", task, completion_scope="outcome")
        return task, run

    def native(self, action, *args, **kwargs):
        with self.board.conn() as db:
            return getattr(self.board.kb, action)(db, *args, **kwargs)

    def set_state(self, name, actor="human-1"):
        before = dict(self.fixture.issue)
        self.fixture.issue["state"] = dict(next(s for s in self.states if s["name"] == name))
        self.fixture.issue["updatedAt"] = self.clock.iso()
        self.remote.record_history("issue-1", actor, before, self.fixture.issue)

    def state(self):
        return self.remote.state("issue-1")

    def mutations(self):
        return self.fixture.mutations()

    def failed(self):
        with self.bridge.store._tx() as db:
            return db.execute("SELECT kind, payload FROM outbox WHERE state='failed'").fetchall()

    def ticks(self, count=3, *, after=2.0):
        self.clock.now = max(self.clock.now, time.time()) + after
        for _ in range(count):
            self.bridge.pump_kanban()
            self.bridge.flush()

    def finish_with_pr(self):
        task, run = self.task(claim=True)
        self.ticks()
        self.assertEqual(self.state(), "In Progress")
        self.assertTrue(self.native("complete_task", task, summary=SUMMARY, expected_run_id=run))
        return task

    def status_rows(self):
        with self.bridge.store._tx() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM outbox WHERE kind='status' ORDER BY rowid")]

    def said(self):
        return self.remote.bodies("issue-1")

    def responses(self):
        return [a["content"].get("body") or "" for a in self.remote.activities
                if a.get("issueId") == "issue-1" and a["content"].get("type") == "response"]

    def completed_event(self, task):
        return max(event.id for event in self.board.history(task, 0) if event.kind == "completed")

    def test_finished_pr_work_is_done_with_the_prs_state(self):
        cases = (("closed", True, [], "merged"),
                 ("open", False, [{"status": "completed", "conclusion": "success"}], "open, checks passed"),
                 ("open", False, [{"status": "in_progress", "conclusion": None}], "open, checks still running"),
                 ("open", False, [{"status": "completed", "conclusion": "failure"}], "open, a check failed"))
        for pr_state, merged, runs, said in cases:
            with self.subTest(said=said):
                self.setUp()
                self.gh.pr_state, self.gh.merged, self.gh.runs = pr_state, merged, runs
                self.finish_with_pr()
                self.ticks()
                self.assertEqual(self.state(), "Done")
                self.assertTrue(any(f"Pull request: {PR} ({said})" in body for body in self.said()), self.said())
                self.assertFalse(any("could not be verified" in body for body in self.said()))
                self.assertEqual(self.failed(), [])
                calls = len(self.gh.calls)
                self.ticks(3, after=4000)
                self.assertEqual(len(self.gh.calls), calls)  # nothing is rechecked

    def test_github_refusing_only_drops_the_state_line(self):
        self.gh.refused = True
        self.finish_with_pr()
        self.ticks()
        self.assertEqual(self.state(), "Done")
        self.assertTrue(any(f"Pull request: {PR}" in body and f"{PR} (" not in body for body in self.said()))
        self.assertEqual(self.failed(), [])


if __name__ == "__main__":
    unittest.main()
