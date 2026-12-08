"""HF-889: workers wait on CI, a delivery or other issues with native ``scheduled``, not a block.

``kanban_schedule`` is waiting on time or an external event, not on a person: no ``blocked``
event, no needs-input label, no block-loop count, no "Task blocked" toast. The bridge rechecks the
named condition and resumes the same card itself; a review run's wait returns to review. Nothing
about the wait or its verdict is written on the Linear issue.

Real native task store (Core at HERMES_AGENT_SRC: the manifest-pinned Agent, or plain upstream),
real bridge, fake Linear over HTTP and a fake GitHub REST reader in place of ``gh api``.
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
from hermes_fleet_linear_plugin import acceptance, ops, waits  # noqa: E402
from hermes_fleet_linear_plugin.api import LinearAPI  # noqa: E402
from hermes_fleet_linear_plugin.bridge import WAIT_REVIEW_SUMMARY, Bridge, Kanban  # noqa: E402
from hermes_fleet_linear_plugin.store import Store  # noqa: E402
from test_linear_ci_wait_scenarios import FakeGitHub, HEAD, PR_URL, REPO  # noqa: E402

ISSUE = "issue-889"
GAP = waits.EXTERNAL_WAIT_GAP * 2 + 10  # past either jittered recheck gap
WAIT_WORDS = ("Waiting for", "Waiting on you", "CI passed", "CI failed", "timed out", "The agent continues",
              "Scheduled", "blocked")


class ReasonGrammar(unittest.TestCase):
    """What a worker writes in its wait reason, as workers actually wrote it (review P2, P3, P7)."""

    def ci(self, reason):
        return (waits.parse_reason(reason) or {}).get("ci")

    def test_ci_gate_variants(self):
        pr = [{"repo": REPO, "pr": 7, "sha": None, "window": waits.CI_DEFAULT_WINDOW}]
        for reason in (f"CI gate: {PR_URL}", f"CI gate: {PR_URL}.", f"ci gate: {PR_URL}/files",
                       f"CI gate: {PR_URL}/checks?check_run_id=1", f"CI gate: {PR_URL}#issuecomment-1",
                       f"- **CI gate:** {PR_URL} (the fix)", f"* CI gate: `{PR_URL}`",
                       f"CI gate: [PR 7]({PR_URL}) then I merge", f"Pushed.\r\nCI gate: <{PR_URL}>\r\n"):
            self.assertEqual(self.ci(reason), pr, reason)
        windowed = [{**pr[0], "window": 90 * 60}]
        for reason in (f"CI gate: {PR_URL} within 90m", f"CI gate: {PR_URL}, within 90 minutes",
                       f"CI gate: {PR_URL}\nwithin 90m", f"CI gate: {PR_URL}\r\n\r\n- within 90 mins.",
                       f"1. CI gate: {PR_URL} - merge after, within 90m"):
            self.assertEqual(self.ci(reason), windowed, reason)
        commit = [{"repo": REPO, "pr": None, "sha": HEAD, "window": waits.CI_MAX_WINDOW}]
        self.assertEqual(self.ci(f"CI gate: {REPO}@{HEAD.upper()} within 72h"), commit)
        self.assertEqual(self.ci(f"CI gate: https://github.com/{REPO}/commit/{HEAD}"), [{**commit[0], "window": waits.CI_DEFAULT_WINDOW}])
        self.assertIsNone(waits.parse_reason("CI gate: the main branch"))

    def test_delivery_gate_variants(self):
        def gates(reason):
            return (waits.parse_reason(reason) or {}).get("gates")
        want = [("linear/waits.py", "parse_event")]
        for reason in ("Delivery gate: linear/waits.py contains parse_event",
                       "Delivery gate: linear/waits.py contains parse_event.",
                       'Delivery gate: linear/waits.py contains "parse_event".',
                       "Delivery gate: linear/waits.py contains `parse_event` (the new reader)",
                       "- **Delivery gate:** `linear/waits.py` contains parse_event (the new reader).",
                       "Delivery gate: linear/waits.py contains parse_event within 2h"):
            self.assertEqual(gates(reason), want, reason)
        self.assertEqual(gates('Delivery gate: linear/waits.py contains "def parse_event(kind: str,"'),
                         [("linear/waits.py", "def parse_event(kind: str,")])
        self.assertEqual(waits.parse_reason("Delivery gate: linear/waits.py contains x within 2h")["window"], 7200)

    def test_issue_keys_count_only_on_a_waits_on_line(self):
        prose = ("Fixed the UTF-8 and SHA-256 handling for GPT-4 as HF-123 asked; see LIFE-9.\n"
                 f"CI gate: {PR_URL}")
        self.assertEqual(waits.parse_reason(prose)["issues"], [])  # prose is never an issue wait
        self.assertIsNone(waits.parse_reason("Blocked on HF-123 shipping first"))
        wait = waits.parse_reason("Waits on: HF-12, [LIFE-3 Thing](https://linear.app/ws/issue/LIFE-3/thing), ops-4 within 5h")
        self.assertEqual((wait["issues"], wait["window"]), (["HF-12", "LIFE-3", "OPS-4"], 5 * 3600))

    def test_legacy_blocks_and_scheduled_events_read_the_same_reason(self):
        reason = f"CI gate: {PR_URL}"
        legacy = {"kind": "needs_input", "requested_kind": "dependency", "rekind_reason": "no_open_parent", "reason": reason}
        self.assertEqual(waits.parse_event("blocked", legacy), waits.parse_event("scheduled", {"reason": reason}))
        self.assertIsNone(waits.parse_event("blocked", {"kind": "needs_input", "reason": reason}))  # a person's block
        self.assertIsNone(waits.parse_event("scheduled", {"reason": "SCHEDULED_UNTIL=2026-12-06T09:00:00Z"}))


@unittest.skipIf(CORE is not None, f"native upstream source unavailable ({CORE})")
class ScheduledWaitScenarios(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="linear-scheduled-wait-")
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
        self.remote.add_issue(ISSUE, "HF-889", project=None)
        team = self.remote.issues[ISSUE]["team"]
        team["states"] = {"nodes": [*team["states"]["nodes"], {"id": "st-review", "name": "In Review", "type": "started"}]}
        self.remote.set_state(ISSUE, "Backlog")
        for ident in ("LIFE-646", "LIFE-532"):
            self.remote.add_issue("issue-" + ident[-3:], ident, project=None)
        self.reporter = Bridge(Store(self.home / "linear.db"), LinearAPI(lambda: "synthetic", endpoint=self.remote.url, clock=self.clock),
                               self.board, profile="default", clock=self.clock)
        self.plugins = self.home / "plugins"
        (self.plugins / "demo").mkdir(parents=True)
        (self.plugins / "demo" / "mod.py").write_text("OLD = 1\n")
        self.reporter.plugins_root = self.plugins
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            self.task_id = kb.create_task(conn, title="Ship a fix", assignee="default")
        self.reporter.track(ISSUE, self.task_id)
        self.reporter.pump_kanban()
        self.reporter.flush()
        self.comments_before = len(self.remote.bodies(ISSUE))

    # --- helpers ---------------------------------------------------------------------------
    def advance(self, seconds):
        self.clock.now += seconds

    def claim(self, review=False):
        self.advance(1)
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            claimed = kb.claim_review_task(conn, self.task_id) if review else kb.claim_task(conn, self.task_id)
            self.assertIsNotNone(claimed)

    def park(self, reason=f"Pushed the fix; waiting for CI.\nCI gate: {PR_URL}", review=False, notes=()):
        """The worker's own kanban_schedule, then that run's result and any notes it wrote after."""
        self.claim(review=review)
        self.advance(1)
        run_id = self.board.get(self.task_id).current_run_id
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            self.assertTrue(kb.schedule_task(conn, self.task_id, reason=reason, expected_run_id=run_id))
            kb._append_event(conn, self.task_id, "worker_result",
                             {"pid": 4242, "claim_lock": "host:1", "exit_code": 0, "last_output": ""}, run_id=run_id)
            for author, body in notes:
                kb.add_comment(conn, self.task_id, author, body)
        self.reporter.pump_kanban()
        self.advance(10)
        self.reporter.flush()

    def pump_after_gap(self, gap=GAP):
        self.advance(gap)
        self.reporter.pump_kanban()
        self.reporter.flush()

    def task(self):
        return self.board.get(self.task_id)

    def events(self):
        return self.board.history(self.task_id, 0)

    def verdicts(self):
        with self.board.read_conn() as conn:
            return [c.body for c in self.board.comments(conn, self.task_id)
                    if c.body.startswith(("CI verdict:", "Wait verdict:"))]

    def assert_quiet(self):
        """No blocked event and no Linear comment about the wait or its end (HF-889)."""
        kinds = [event.kind for event in self.events()]
        self.assertNotIn("blocked", kinds)
        self.assertNotIn("block_loop_detected", kinds)
        new = self.remote.bodies(ISSUE)[self.comments_before:]
        self.assertFalse([body for body in new if any(word in body for word in WAIT_WORDS)], new)

    def assert_parked(self):
        task = self.task()
        self.assertEqual(task.status, "scheduled")
        self.assertIsNone(task.current_run_id)
        self.assertIsNone(task.claim_lock)

    def assert_resumed_once(self, status="ready"):
        self.assertEqual(self.task().status, status)
        resumed = [event for event in self.events() if event.kind == "unblocked"]
        self.assertEqual(len(resumed), 1)
        self.pump_after_gap()  # decided once: nothing more happens
        self.assertEqual(len([event for event in self.events() if event.kind == "unblocked"]), 1)
        self.assert_quiet()

    # --- scenarios -------------------------------------------------------------------------
    def test_ci_wait_is_scheduled_quiet_and_resumes_itself_with_the_verdict(self):
        self.park()
        self.assert_parked()
        self.assertEqual(self.remote.state(ISSUE), "In Progress")  # waits on CI, not on a person (HF-917 P3)
        self.github.run(1, "CI", status="in_progress", conclusion=None)
        self.pump_after_gap()
        self.assert_parked()
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.assert_resumed_once()
        [verdict] = self.verdicts()
        self.assertTrue(verdict.startswith("CI verdict: passed"), verdict)
        self.assertIn(f"{REPO} PR #7 at {HEAD}: passed", verdict)

    def test_ci_failure_and_timeout_resume_with_the_verdict(self):
        self.park(f"CI gate: {PR_URL} within 10m")
        self.github.run(1, "CI", status="queued", conclusion=None)
        self.pump_after_gap(700)
        self.assert_resumed_once()
        self.assertTrue(self.verdicts()[-1].startswith("CI verdict: timed out"))

    def test_the_workers_own_notes_after_the_park_never_wedge_it(self):
        # Review P1: live parks stayed 3.5 to 16.5 hours after the worker's own plan comment.
        self.park(notes=[("default", "## Plan and progress (agent)\nStatus: waiting for CI"),
                         ("default", "Parked on CI; resumes by itself.")])
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.assert_resumed_once()

    def test_a_neutral_event_racing_the_resume_is_retried_not_settled(self):
        # Review P5: a resume that did not apply while the wait still stands is tried again.
        self.park()
        self.github.run(1, "CI")
        original = Kanban.resume_wait

        def note_then_resume(adapter, task_id, token, **kwargs):
            with adapter.conn() as conn:
                kb.add_comment(conn, task_id, "default", "a late note")
            return original(adapter, task_id, token, **kwargs)

        with patch.object(Kanban, "resume_wait", note_then_resume):
            self.pump_after_gap()
        self.assert_parked()
        self.pump_after_gap()
        self.assert_resumed_once()
        self.assertEqual(len(self.verdicts()), 1)  # the verdict is written once, whatever the retry reads

    def test_stop_while_scheduled_wins(self):
        self.park()
        park = [event for event in self.events() if event.kind == "scheduled"][-1]
        self.advance(1)
        self.assertTrue(self.board.stop(self.task_id, "linear:Stop requested"))
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.pump_after_gap()
        self.assertIn(self.task().status, ("blocked", "scheduled"))  # Core blocks it, or keeps the Stop comment
        self.assertFalse([e for e in self.events() if e.kind == "unblocked" and e.id > park.id])
        self.assertEqual(self.verdicts(), [])

    def test_an_answer_delivered_while_scheduled_holds_the_wait(self):
        self.park()
        self.advance(1)
        with self.board.conn() as conn:
            kb.add_comment(conn, self.task_id, "linear", "Use the other branch instead.")
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.pump_after_gap()
        self.assert_parked()

    def test_a_review_runs_wait_returns_to_review(self):
        self.claim()
        with self.board.conn() as conn:
            self.assertTrue(kb.request_review(conn, self.task_id, summary="ready",
                                              expected_run_id=self.task().current_run_id))
        self.park(review=True)
        self.assert_parked()
        self.github.run(1, "CI")
        self.pump_after_gap()
        task = self.task()
        self.assertEqual((task.status, task.assignee), ("review", "default"))
        kinds = [event.kind for event in self.events()]
        self.assertEqual(kinds[-4:], ["commented", "assigned", "unblocked", "review_requested"])
        self.assertEqual(self.events()[-1].payload.get("summary"), WAIT_REVIEW_SUMMARY)
        with self.board.conn() as conn:  # the reviewer run claims it again, not an implementer run
            self.assertIsNotNone(kb.claim_review_task(conn, self.task_id))
        self.assert_quiet()

    def test_a_reviewers_ci_wait_never_shows_in_progress(self):
        # HF-917 P3 fix round 1: the In Progress mapping for a CI wait is the implementer's; a
        # same-card review run parked on CI stays In Review, while parked and once resumed.
        self.claim()
        with self.board.conn() as conn:
            self.assertTrue(kb.request_review(conn, self.task_id, summary="ready",
                                              expected_run_id=self.task().current_run_id))
        self.reporter.pump_kanban()
        self.advance(10)
        self.reporter.flush()
        self.assertEqual(self.remote.state(ISSUE), "In Review")
        progress = next(s["id"] for s in self.remote.issues[ISSUE]["team"]["states"]["nodes"] if s["name"] == "In Progress")
        seen = len(self.remote.history[ISSUE])
        self.park(review=True)
        self.assert_parked()
        self.assertEqual(self.remote.state(ISSUE), "In Review")
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.advance(10)
        self.reporter.flush()
        self.assertEqual(self.task().status, "review")
        self.assertEqual(self.remote.state(ISSUE), "In Review")
        self.assertNotIn(progress, [entry["toStateId"] for entry in self.remote.history[ISSUE][seen:]])

    def test_a_stop_during_a_reviewer_resume_wins_and_keeps_the_assignee(self):
        self.claim()
        with self.board.conn() as conn:
            self.assertTrue(kb.request_review(conn, self.task_id, summary="ready",
                                              expected_run_id=self.task().current_run_id))
        self.park(review=True)
        self.github.run(1, "CI")
        original = kb.request_review

        def stop_then_review(conn, task_id, **kwargs):
            self.assertTrue(kb.block_task(conn, task_id, reason="linear:Stop requested", kind="needs_input"))
            return original(conn, task_id, **kwargs)

        with patch.object(kb, "request_review", stop_then_review):
            self.pump_after_gap()
        task = self.task()
        self.assertEqual((task.status, task.assignee), ("blocked", "default"))

    def park_past_the_cap(self):
        """Park and time out until the bridge stops resuming: WAIT_MAX_PARKS resumes, then one more park."""
        for _ in range(waits.WAIT_MAX_PARKS + 1):
            if self.task().status != "ready" and len([e for e in self.events() if e.kind == "scheduled"]):
                break
            self.park("Waits on: LIFE-646 within 1m")
            self.advance(600)  # past the window floor: the wait times out and resumes
            self.pump_after_gap()

    def test_the_twenty_first_scheduled_park_is_handed_to_a_person_visibly(self):
        # HF-917 P3 fix round 1: Core has no timer for a scheduled park, so past the resume cap
        # only a person can move it. It must not sit scheduled while Linear shows In Progress.
        self.park_past_the_cap()
        self.assertEqual(self.task().status, "blocked")
        events = self.events()
        self.assertEqual(len([e for e in events if e.kind == "scheduled"]), waits.WAIT_MAX_PARKS + 1)
        [stop] = [e for e in events if e.kind == "blocked"]
        self.assertEqual(stop.payload.get("kind"), "needs_input")
        self.assertIn(str(waits.WAIT_MAX_PARKS), stop.payload.get("reason"))
        self.advance(10)
        self.reporter.flush()
        self.assertNotEqual(self.remote.state(ISSUE), "In Progress")
        for _ in range(3):  # said once: later passes add nothing
            self.pump_after_gap(3600)
        self.assertEqual(len([e for e in self.events() if e.kind == "blocked"]), 1)
        self.assertEqual(self.task().status, "blocked")

    def test_the_park_cap_block_uses_upstream_keywords_and_reaches_a_person_on_pure_upstream(self):
        # HF-917 P3 fix round 2: the cap block passes no fork-only keyword (pure upstream rejects
        # them), and where Core's block refuses scheduled work (pure upstream only blocks running or
        # ready work) it still ends blocked for a person, through upstream's plain unblock.
        fork_only = {"expected_event_id", "request_id", "count_recurrence", "source", "notify_target", "transient_hold"}
        block, unblock = kb.block_task, kb.unblock_task
        def upstream_block(conn, task_id, **kwargs):
            self.assertFalse(fork_only & set(kwargs), kwargs)
            if conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()["status"] == "scheduled":
                return False  # upstream: AND status IN ('running', 'ready')
            return block(conn, task_id, **kwargs)
        def upstream_unblock(conn, task_id, **kwargs):
            self.assertFalse(fork_only & set(kwargs), kwargs)
            return unblock(conn, task_id, **kwargs)
        with patch.object(self.board.kb, "block_task", upstream_block), patch.object(self.board.kb, "unblock_task", upstream_unblock):
            self.park_past_the_cap()
        self.assertEqual(self.task().status, "blocked")
        [stop] = [e for e in self.events() if e.kind == "blocked"]
        self.assertEqual(stop.payload.get("kind"), "needs_input")
        self.assertIn(str(waits.WAIT_MAX_PARKS), stop.payload.get("reason"))
        self.advance(10)
        self.reporter.flush()
        self.assertNotEqual(self.remote.state(ISSUE), "In Progress")

    def test_the_park_cap_block_yields_to_anything_newer_than_the_park_it_read(self):
        # HF-917 P3 fix round 2: the cap block is fenced by a read of the newest event, so a Stop,
        # answer or resume that landed after the park was read wins and the park is left alone.
        self.park("Waits on: LIFE-646")
        self.assert_parked()
        newest = self.events()[-1].id
        with self.board.conn() as conn:
            kb.add_comment(conn, self.task_id, "person", "Hold on, I will look at this.")
        self.assertFalse(self.board.block_scheduled_park(self.task_id, "limit", newest))
        self.assert_parked()
        self.assertTrue(self.board.block_scheduled_park(self.task_id, "limit", self.events()[-1].id))
        self.assertEqual((self.task().status, self.events()[-1].kind), ("blocked", "blocked"))
        self.assertFalse(self.board.block_scheduled_park(self.task_id, "limit", self.events()[-1].id))  # not scheduled

    def test_delivery_wait_resumes_once_the_mounted_file_carries_the_change(self):
        self.park("Merged; needs bundle delivery.\nDelivery gate: demo/mod.py contains NEW_SYMBOL")
        self.pump_after_gap()
        self.assert_parked()
        (self.plugins / "demo" / "mod.py").write_text("OLD = 1\nNEW_SYMBOL = 2\n")  # the bundle sync delivered it
        self.pump_after_gap()
        self.assert_resumed_once()
        self.assertEqual(self.verdicts(), [])  # met: nothing to read, the worker checks for itself

    def test_delivery_wait_times_out_with_a_native_verdict(self):
        # Review P6: fix-delivery waits never resumed by themselves; every wait now has a window.
        self.park("Delivery gate: demo/mod.py contains NEW_SYMBOL within 30m")
        self.pump_after_gap()
        self.assert_parked()
        self.pump_after_gap(31 * 60)
        self.assert_resumed_once()
        [verdict] = self.verdicts()
        self.assertTrue(verdict.startswith("Wait verdict: timed out after 30 min"), verdict)
        self.assertIn("demo/mod.py", verdict)

    def test_issue_wait_resumes_when_every_named_issue_closes(self):
        self.park("Both must ship first.\nWaits on: LIFE-646, LIFE-532")
        self.remote.set_state("issue-646", "Done")
        self.pump_after_gap()
        self.assert_parked()
        self.remote.set_state("issue-532", "Canceled")
        self.pump_after_gap()
        self.assert_resumed_once()

    def test_an_unknown_key_is_dropped_and_prose_keys_are_ignored(self):
        # Review P2: "UTF-8" in a reason held a CI park until someone resumed it by hand.
        self.park("Fixed UTF-8 and SHA-256 handling for GPT-4.\nWaits on: NOPE-1\n"
                  f"CI gate: {PR_URL}")
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.assert_resumed_once()
        self.assertTrue(self.verdicts()[-1].startswith("CI verdict: passed"))

    def test_an_open_issue_does_not_hold_ci_past_its_window(self):
        self.park(f"Waits on: LIFE-646 within 20m\nCI gate: {PR_URL}")
        self.github.run(1, "CI")
        self.pump_after_gap()
        self.assert_parked()
        self.pump_after_gap(21 * 60)
        self.assert_resumed_once()
        [verdict] = self.verdicts()
        self.assertIn("Wait verdict: timed out after 20 min", verdict)
        self.assertIn("LIFE-646", verdict)
        self.assertIn("CI verdict: passed", verdict)

    def test_status_lists_a_scheduled_wait_and_flags_a_wedged_one(self):
        self.park("Delivery gate: demo/mod.py contains NEW_SYMBOL")
        items = ops.stuck(self.home / "linear.db", self.home / "absent", "default", now=self.clock(), boards=ops.native_boards)
        [item] = [item for item in items if item["ref"] == self.task_id]
        self.assertFalse(item["act"])
        self.assertIn("parked on a dependency", item["why"])
        (self.plugins / "demo" / "mod.py").write_text("NEW_SYMBOL = 2\n")  # delivered, but no gateway tick since
        later = self.clock() + waits.EXTERNAL_WAIT_GAP + ops.PARK_GRACE + 1
        with patch.object(waits, "PLUGINS_ROOT", self.plugins):
            items = ops.stuck(self.home / "linear.db", self.home / "absent", "default", now=later, boards=ops.native_boards)
        [item] = [item for item in items if item["ref"] == self.task_id]
        self.assertTrue(item["act"])
        self.assertIn("already reached this agent", item["why"])


@unittest.skipIf(CORE is not None, f"native upstream source unavailable ({CORE})")
class CreationHold(unittest.TestCase):
    """The bridge's own new card waits unassigned, not blocked, unless default_assignee would start it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="linear-creation-hold-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("HERMES_KANBAN_") and key != "HERMES_DELEGATED_CHILD_CONTEXT"}
        environment.update(HERMES_HOME=str(self.home), HERMES_KANBAN_HOME=str(self.home / "board"), HERMES_PROFILE="default")
        env = patch.dict(os.environ, environment, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.board = Kanban(profile="default", profile_home=self.home)

    def create(self):
        hold = self.board.hold_kind()
        return hold, self.board.create(title="HF-1: x", body="b", created_by="linear", idempotency_key="linear:issue-1",
                                       initial_status="blocked", hold=hold)

    def test_unassigned_hold_has_no_blocked_event_and_is_released_by_assignment(self):
        hold, task = self.create()
        self.assertEqual(hold, "unassigned")
        self.assertEqual((task.status, task.assignee), ("ready", None))
        token = self.board.pristine_hold(task.id)
        self.assertEqual([event.kind for event in self.board.history(task.id, 0)], ["created"])
        self.assertEqual(self.board.require_task(task.id).id, task.id)  # still this profile's own work
        self.assertTrue(self.board.release_hold(task.id, token))
        self.assertEqual((self.board.get(task.id).status, self.board.get(task.id).assignee), ("ready", "default"))
        self.assertEqual([event.kind for event in self.board.history(task.id, 0)], ["created", "assigned"])
        self.assertIsNone(self.board.pristine_hold(task.id))

    def test_a_stop_before_release_wins_and_keeps_the_card_this_profiles(self):
        _, task = self.create()
        token = self.board.pristine_hold(task.id)
        self.assertTrue(self.board.stop(task.id, "linear:Stop requested"))
        self.assertEqual((self.board.get(task.id).status, self.board.get(task.id).assignee), ("blocked", "default"))
        self.assertFalse(self.board.release_hold(task.id, token))
        self.assertEqual(self.board.get(task.id).status, "blocked")

    def test_another_unassigned_card_is_not_this_profiles(self):
        with self.board.conn() as conn:
            other = kb.create_task(conn, title="someone's", created_by="user")
        with self.assertRaises(Exception):
            self.board.require_task(other)

    def test_a_default_assignee_falls_back_to_the_blocked_park(self):
        with patch("hermes_cli.config.load_config", return_value={"kanban": {"default_assignee": "default"}}):
            hold, task = self.create()
        self.assertEqual(hold, "blocked")
        self.assertEqual(task.status, "blocked")
        self.assertEqual([event.kind for event in self.board.history(task.id, 0)], ["created", "blocked"])


if __name__ == "__main__":
    unittest.main()
