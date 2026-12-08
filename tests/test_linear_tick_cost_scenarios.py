"""Native board validation and finished-binding pumps cost nothing until native or reporting state changes.

Real pinned Core Kanban (HERMES_AGENT_SRC). Each check keeps its refusal: a changed, corrupt or
symlinked board is validated again and refused, and any native or reporting change runs the full pump.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import unittest
import uuid
from contextlib import closing, contextmanager
from unittest.mock import patch

import test_linear_native_bridge_scenarios as native
from hermes_fleet_linear_plugin import bridge as bridge_module
from hermes_fleet_linear_plugin.bridge import Kanban

STEPS = ("_worker_progress", "_reconcile_status", "_recover_binding_delegate")


@unittest.skipIf(native.CORE is not None, f"native source unavailable ({native.CORE})")
class BoardValidationScenarios(unittest.TestCase):
    def setUp(self):
        self.fixture = native.NativeBridgeScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        with bridge_module._native_validation_lock:
            bridge_module._native_validated.clear()
        self.board = self.fixture.board
        with self.board.conn() as conn:
            self.task_id = native.kb.create_task(conn, title="native task", assignee="default")
        self.database = native.Path(native.kb.kanban_db_path(board=self.board.board))
        self.checks = []
        original = Kanban.native_integrity_ok
        def counting(conn):
            self.checks.append(1)
            return original(conn)
        patcher = patch.object(Kanban, "native_integrity_ok", staticmethod(counting))
        patcher.start()
        self.addCleanup(patcher.stop)
        # The first read-only open creates the empty WAL, so the board settles on the second read.
        self.read()
        self.read()
        self.checks.clear()

    def read(self):
        return self.board.history(self.task_id, 0)

    def test_unchanged_board_is_not_validated_again(self):
        for _ in range(5):
            self.read()
            self.board.get(self.task_id)
        self.assertEqual(self.checks, [])

    def test_reads_take_no_whole_file_pass_and_the_write_path_validates_each_change(self):
        # HF-917 P4: integrity_check ran on a board read after any write to the board, so on most busy ticks.
        # Only native connect, which may initialize, migrate or repair the file, is guarded by it now.
        for n in range(3):
            # A same-size rewrite is told apart by mtime/ctime, so let the clock tick past
            # coarse filesystem timestamp granularity (a few ms) since the cached stat.
            time.sleep(0.05)
            with self.board.conn() as conn:
                native.kb.add_comment(conn, self.task_id, "operator", f"a later native note {n}")
            self.assertEqual(len(self.checks), n + 1)  # the change before this write, before native connect
            for _ in range(3):
                self.read()
                self.board.get(self.task_id)
            self.assertEqual(len(self.checks), n + 1)

    def test_validation_expires(self):
        with self.board.conn():
            pass
        self.checks.clear()
        later = bridge_module.time.monotonic() + bridge_module.NATIVE_VALIDATION_MAX_AGE + 1
        with patch.object(bridge_module.time, "monotonic", return_value=later), self.board.conn():
            pass
        self.assertEqual(len(self.checks), 1)

    def test_failed_validation_is_refused_and_never_remembered(self):
        with self.board.conn() as conn:
            native.kb.add_comment(conn, self.task_id, "operator", "a later native note")
        self.checks.clear()
        with patch.object(Kanban, "native_integrity_ok", staticmethod(lambda conn: self.checks.append(1) or False)):
            for _ in range(2):
                with self.assertRaises(native.LinearError), self.board.conn():
                    pass
        self.assertEqual(len(self.checks), 2)
        with self.board.conn():
            pass
        self.assertEqual(len(self.checks), 3)

    def test_corrupted_board_is_refused_after_a_cached_pass(self):
        with self.board.conn() as conn:
            for n in range(40):
                native.kb.add_comment(conn, self.task_id, "operator", f"note {n} " + "x" * 400)
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            page = conn.execute("PRAGMA page_size").fetchone()[0]
            root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name='task_comments'").fetchone()[0]
        with open(self.database, "r+b") as handle:  # Overwrite the comment table's root page.
            handle.seek((root - 1) * page + 8)
            handle.write(b"\xff" * 64)
        for _ in range(2):
            with self.assertRaises(native.LinearError):
                self.board.comment_text(self.task_id, "operator", 10, 0)

    def test_symlinked_board_is_refused_even_when_validated(self):
        moved = self.database.with_name("moved.db")
        os.replace(self.database, moved)
        os.symlink(moved, self.database)
        with self.assertRaises(native.LinearError):
            self.read()


@unittest.skipIf(native.CORE is not None, f"native source unavailable ({native.CORE})")
class FinishedBindingScenarios(unittest.TestCase):
    def setUp(self):
        self.fixture = native.NativeBridgeScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.clock, self.remote, self.reporter, self.task_id = self.fixture.reporting_fixture("finished")
        self.fixture.complete_reported_task(self.clock, self.task_id)
        self.reporter.pump_kanban()
        self.clock.now += 10
        self.reporter.flush()
        self.assertEqual(self.remote.state(native.ISSUE), "Done")
        self.assertFalse(self.reporter.store.pending())

    def pump(self):
        """One pump; returns how many binding steps ran and the outbox afterwards."""
        calls = []
        def counted(name):
            step = getattr(self.reporter, name)
            def run(*args):
                calls.append(name)
                return step(*args)
            run.__name__ = name  # The pump keys its persisted backoff by step name.
            return run
        patches = [patch.object(self.reporter, name, counted(name)) for name in STEPS]
        for item in patches:
            item.start()
        try:
            self.reporter.pump_kanban()
        finally:
            for item in patches:
                item.stop()
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            return calls, db.execute("SELECT id, state, hold_reason, payload FROM outbox ORDER BY rowid").fetchall()

    def test_reported_finished_work_is_not_pumped_again_until_native_history_changes(self):
        _, before = self.pump()
        for _ in range(3):
            calls, after = self.pump()
            self.assertEqual(calls, [])
            self.assertEqual(after, before)
        self.clock.now += 1
        with self.fixture.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            native.kb.add_comment(conn, self.task_id, "operator", "A later note on finished work")
        newest = max(event.id for event in self.fixture.board.history(self.task_id, 0))
        calls, _ = self.pump()
        self.assertTrue(calls)
        self.assertEqual(self.reporter.store.get(native.ISSUE)["last_event_id"], newest)
        self.assertEqual(self.pump()[0], [])

    def test_reporting_writes_recheck_the_closeout(self):
        # Closed (HF-924): send bookkeeping does not open it; a new event does, and its closeout is checked again.
        self.pump()
        closeouts = []
        original = self.reporter.store.quiescent_closeout
        def counting(*args, **kwargs):
            closeouts.append(1)
            return original(*args, **kwargs)
        with patch.object(self.reporter.store, "quiescent_closeout", side_effect=counting):
            self.pump()
            with closing(sqlite3.connect(self.reporter.store.path)) as db:
                db.execute("UPDATE outbox SET attempts=attempts")
                db.commit()
            self.pump()
            self.assertEqual(closeouts, [])
            self.clock.now += 1
            with self.fixture.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
                native.kb.add_comment(conn, self.task_id, "operator", "A later note on finished work")
            self.pump()
            self.pump()
            self.assertEqual(closeouts, [1])

    def test_held_closeout_is_pumped(self):
        self.pump()
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            db.execute("UPDATE outbox SET hold_reason='operator hold' WHERE kind='status'")
            db.commit()
        self.assertTrue(self.pump()[0])

    def test_an_unsettled_finished_binding_whose_pump_did_nothing_waits_for_a_change_or_a_minute(self):
        # F21: a done task whose closeout is not settled (here held; live, an acceptance wait on GitHub)
        # was pumped in full every 2 s tick. After one pump that changed nothing it is skipped until
        # the store or its board changes, or UNCHANGED_REPUMP_S passes for the time-based steps.
        self.pump()
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            db.execute("UPDATE outbox SET hold_reason='operator hold' WHERE kind='status'")
            db.commit()
        self.assertTrue(self.pump()[0])  # reacts to the hold
        self.assertTrue(self.pump()[0])  # finds nothing to do, and is remembered
        self.assertEqual(self.pump()[0], [])
        self.clock.now += self.reporter.UNCHANGED_REPUMP_S
        self.assertTrue(self.pump()[0])
        self.assertEqual(self.pump()[0], [])
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            db.execute("UPDATE outbox SET attempts=attempts")
            db.commit()
        self.assertTrue(self.pump()[0])
        self.clock.now += 1
        with self.fixture.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            native.kb.add_comment(conn, self.task_id, "operator", "A later note on finished work")
        self.assertTrue(self.pump()[0])

    def test_a_pump_that_did_something_is_not_skipped_next_tick(self):
        self.pump()
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            db.execute("UPDATE outbox SET hold_reason='operator hold' WHERE kind='status'")
            db.commit()
        with patch.object(self.reporter, "_settle_held_delegate",
                          side_effect=lambda *a: bridge_module.diag.count("delegate_q")) as step:
            step.__name__ = "_settle_held_delegate"
            for _ in range(3):
                self.assertTrue(self.pump()[0])

    def test_unreadable_board_skips_nothing(self):
        self.pump()
        self.clock.now += 1
        with self.fixture.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            native.kb.add_comment(conn, self.task_id, "operator", "A later note on finished work")
        self.pump()  # opened by the note, reported, still open
        with patch.object(Kanban, "quiescence_index", side_effect=sqlite3.OperationalError("locked")):
            self.assertTrue(self.pump()[0])


@unittest.skipIf(native.CORE is not None, f"native source unavailable ({native.CORE})")
class MissedCloseScenarios(unittest.TestCase):
    """A close in Linear whose webhook never arrived is caught by the next full recheck (HF-917): one Linear read
    for every binding whose task is unfinished, parked ones included (R2 stopped reading blocked work per row)."""

    def setUp(self):
        from linear_fake_api import Clock, FakeLinear
        from hermes_fleet_linear_plugin.api import LinearAPI
        from hermes_fleet_linear_plugin.store import Store
        self.fixture = native.NativeBridgeScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.board, self.clock = self.fixture.board, Clock(time.time())
        self.remote = FakeLinear(self.clock)
        self.addCleanup(self.remote.close)
        self.reporter = native.Bridge(Store(self.fixture.home / "missed-close.db"),
                                      LinearAPI(lambda: "synthetic", endpoint=self.remote.url, clock=self.clock),
                                      self.board, profile="default", clock=self.clock)
        self.tasks, self.runs = {}, {}
        for number, name in enumerate(("blocked", "scheduled", "running", "ready", "live", "stopped"), start=1):
            self.remote.add_issue(f"issue-{name}", f"OPS-{number}", project=None)
            with self.board.conn() as conn:
                task = native.kb.create_task(conn, title=f"Native {name} work", assignee="default")
                if name != "ready":
                    self.runs[name] = native.kb.claim_task(conn, task, claimer="native-test-worker").current_run_id
                if name == "blocked":
                    self.assertTrue(native.kb.block_task(conn, task, reason="Which database?", kind="needs_input",
                                                         expected_run_id=self.runs[name]))
                if name == "scheduled":
                    self.assertTrue(native.kb.schedule_task(conn, task, reason="Waiting for the release window",
                                                            expected_run_id=self.runs[name]))
            self.tasks[name] = task
            self.reporter.track(f"issue-{name}", task)
        self.reporter.pump_kanban()
        self.reporter.flush()

    @contextmanager
    def requests(self):
        """The Linear requests made inside the block."""
        made, before = [], len(self.remote.requests)
        yield made
        made.extend(self.remote.requests[before:])

    def statuses(self):
        return {name: self.board.get(task).status for name, task in self.tasks.items()}

    def test_a_missed_close_is_caught_with_one_read_for_every_open_binding(self):
        self.remote.set_state("issue-blocked", "Canceled")
        self.remote.issues["issue-scheduled"]["state"] = {"id": "st-duplicate", "name": "Duplicate", "type": "duplicate"}
        self.remote.set_state("issue-running", "Done")  # a person's Done while its worker runs: it keeps working
        self.remote.set_state("issue-stopped", "Canceled")  # a Cancel while its worker runs: that does stop it
        with self.requests() as made:
            self.reporter.recheck(force=True)
        self.assertEqual(made, ["query IssueStates"])  # one read for six open bindings, not one per row
        self.assertEqual(self.statuses(), {"blocked": "archived", "scheduled": "archived", "running": "running",
                                           "ready": "ready", "live": "running", "stopped": "archived"})
        for name, expected in (("running", []), ("stopped", [self.runs["stopped"]])):
            stops = [event.run_id for event in self.board.history(self.tasks[name], 0) if event.kind == "blocked"]
            self.assertEqual(stops, expected)  # only the Canceled worker's run was stopped before the archive
        with self.requests() as made:
            self.reporter.recheck(force=True)  # the three still-open bindings: still one read
        self.assertEqual(made, ["query IssueStates"])
        for _ in range(2):
            self.reporter.pump_kanban()
            self.reporter.flush()
        self.assertEqual([self.remote.state(f"issue-{name}") for name in ("blocked", "scheduled", "running", "stopped")],
                         ["Canceled", "Duplicate", "Done", "Canceled"])  # nothing written back: each person's state stands
        with self.board.conn() as conn:
            for name in ("ready", "live", "running"):
                self.assertTrue(native.kb.archive_task(conn, self.tasks[name]))
        with self.requests() as made:
            self.reporter.recheck(force=True)
        self.assertEqual(made, [])  # no unfinished work: no read at all


@unittest.skipIf(native.CORE is not None, f"native source unavailable ({native.CORE})")
class SendCostScenarios(unittest.TestCase):
    """One authoritative issue read per send (HF-917 P4). Live, an applied write cost about 9 Linear requests:
    every send re-read the issue in its scope check, its own check, the guard's scope and status checks and
    the plan section's edit, and read its comment back. A reported lifecycle of session work (progress, plan
    sections, checkpoints, a question, Done) through an identity-bound client (each mutation re-proves the
    credential) now costs at most 7 requests per applied write. A send reads its issue once for its checks and
    once more, fresh, at the HTTP boundary."""

    def setUp(self):
        from linear_fake_api import Clock, FakeLinear, SELF
        from hermes_fleet_linear_plugin.api import _http
        from test_linear_specialist_authorization import ORG
        self.fixture = native.NativeBridgeScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.clock = Clock()
        self.remote = FakeLinear(self.clock)
        self.addCleanup(self.remote.close)
        self.remote.add_issue(native.ISSUE, "OPS-1", project=None)
        self.remote.issues[native.ISSUE]["state"] = {"id": "st-backlog", "name": "Backlog", "type": "backlog"}
        self.remote.set_delegate(native.ISSUE, {"id": SELF})
        self.remote.sessions[native.SESSION] = native.ISSUE
        self.remote.comment_updates_issue = self.remote.activity_updates_issue = True
        authority = native.Authority()
        authority.viewer = SELF
        self.requests = []
        def transport(url, body, headers):
            text = body.decode()
            self.requests.append(text.split('"query": "', 1)[-1].split("(")[0].split("{")[0].strip())
            if "IdentityBinding" in text:
                return authority.transport(url, body, headers)
            return _http(self.remote.url, body, headers)
        api = native.plugin.BoundLinearAPI(lambda: "synthetic", identity={"viewer_id": SELF, "organization_id": ORG},
                                           transport=transport, endpoint=self.remote.url, clock=self.clock)
        self.reporter = native.Bridge(native.Store(self.fixture.home / "send-cost.db"), api, self.fixture.board,
                                      profile="default", clock=self.clock)
        with self.fixture.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            self.task_id = native.kb.create_task(conn, title="Session-native work", assignee="default", initial_status="blocked")
        self.reporter.track(native.ISSUE, self.task_id, requester_session=native.SESSION)
        self.native(lambda conn: native.kb.unblock_task(conn, self.task_id))
        self.reads_per_send = []
        send = self.reporter._send
        def counted(row):
            before = self.requests.count("query Issue")
            try:
                return send(row)
            finally:
                self.reads_per_send.append((row["kind"], self.requests.count("query Issue") - before))
        patcher = patch.object(self.reporter, "_send", side_effect=counted)
        patcher.start()
        self.addCleanup(patcher.stop)

    def native(self, change):
        self.clock.now += 61
        with self.fixture.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            return change(conn)

    def report(self):
        self.reporter.pump_kanban()
        self.clock.now += 10
        self.reporter.flush()

    def note(self, body):
        self.native(lambda conn: native.kb.add_comment(conn, self.task_id, "worker", body, human_checkpoint=True,
                                                       request_id=str(uuid.uuid4())))
        self.report()

    def test_a_reported_lifecycle_costs_at_most_seven_requests_per_applied_write(self):
        from hermes_cli.kanban_db_dispatch import heartbeat_worker
        self.report()
        run = self.native(lambda conn: native.kb.claim_task(conn, self.task_id, claimer="send-cost").current_run_id)
        self.native(lambda conn: heartbeat_worker(conn, self.task_id, note="Reading the failing check", expected_run_id=run))
        self.report()
        self.note("## Plan and progress (agent)\nStatus: reading the ticket.\n\n- [ ] Find the cause\n- [ ] Fix it")
        self.note("**Progress**\n\nThe cause is a stale cache entry.\n\nNext: the fix.")
        self.note("## Plan and progress (agent)\nStatus: fixing it.\n\n- [x] Find the cause\n- [ ] Fix it")
        self.native(lambda conn: native.kb.block_task(conn, self.task_id, reason="Please choose Blue or Green",
                                                      kind="needs_input", expected_run_id=run))
        self.report()
        self.native(lambda conn: native.kb.unblock_task(conn, self.task_id))
        self.report()
        run = self.native(lambda conn: native.kb.claim_task(conn, self.task_id, claimer="send-cost").current_run_id)
        self.report()
        self.note("## Plan and progress (agent)\nStatus: done.\n\n- [x] Find the cause\n- [x] Fix it")
        self.native(lambda conn: native.kb.complete_task(conn, self.task_id, result="Verified investigation found the precise bounded outcome"))
        self.report()
        for _ in range(3):
            self.clock.now += 3
            self.report()
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            applied = db.execute("SELECT COUNT(*) FROM outbox WHERE state='sent' AND "
                                 "json_extract(payload,'$.applied')=1").fetchone()[0]
        self.assertEqual(self.remote.state(native.ISSUE), "Done")
        self.assertGreaterEqual(applied, 10)
        self.assertLessEqual(len(self.requests) / applied, 7, self.requests)  # the live budget, which also pays for traffic outside sends
        self.assertLessEqual(len(self.requests) / applied, 4.5, self.requests)  # this lifecycle measures 4.1 (5.3 before HF-924)
        self.assertNotIn("query CommentReadback", self.requests)
        # At most the send's own read and one fresh re-read at the HTTP boundary, which a person's takeover or
        # cancel must still be able to stop (test_own_done_history_rechecks_human_takeover_at_http_boundary).
        self.assertEqual([sent for sent in self.reads_per_send if sent[1] > 2], [])
        print(f"send-cost: {len(self.requests)} requests / {applied} applied writes", file=sys.stderr)

    def test_progress_notes_cost_at_most_seven_requests_per_applied_write(self):
        # Live, worker progress is mostly comments, the costliest send: five issue reads, a comment readback and
        # the identity proof, about 10 requests per applied write.
        self.report()
        self.native(lambda conn: native.kb.claim_task(conn, self.task_id, claimer="send-cost"))
        self.report()
        before = len(self.requests)
        for number in range(6):
            self.note(f"**Progress**\n\nStep {number} is done.\n\nNext: step {number + 1}.")
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            comments = db.execute("SELECT COUNT(*) FROM outbox WHERE kind='comment' AND state='sent' AND "
                                  "json_extract(payload,'$.applied')=1").fetchone()[0]
        self.assertEqual(comments, 6)
        self.assertLessEqual((len(self.requests) - before) / comments, 7, self.requests[before:])
        self.assertLessEqual((len(self.requests) - before) / comments, 4.5, self.requests[before:])  # 4.0 (6.0 before HF-924)
        self.assertNotIn("query CommentReadback", self.requests)

    def test_a_snapshot_is_read_again_after_an_own_write_and_by_the_guard(self):
        reads = lambda: self.requests.count("query Issue")
        with self.reporter._issue_snapshot():
            before = reads()
            self.assertEqual(self.reporter._effect_issue(native.ISSUE)["state"]["name"], "Backlog")
            self.reporter._effect_issue(native.ISSUE)
            self.assertEqual(reads(), before + 1)  # shared by the send's other checks
            # A person moves the issue after that read: the guard's own snapshot (HTTP boundary) reads it fresh.
            self.remote.set_state(native.ISSUE, "Todo")
            self.assertEqual(self.reporter._effect_issue(native.ISSUE)["state"]["name"], "Backlog")
            with self.reporter._issue_snapshot():
                self.assertEqual(self.reporter._effect_issue(native.ISSUE)["state"]["name"], "Todo")
                self.reporter._effect_issue(native.ISSUE)
            self.assertEqual(reads(), before + 2)
            # Any write by this client may have changed it too.
            seen = reads()
            self.reporter.api.create_comment(str(uuid.uuid4()), native.ISSUE, "A note")
            self.reporter._effect_issue(native.ISSUE)
            self.reporter._effect_issue(native.ISSUE)
            self.assertEqual(reads(), seen + 1)
        # Specialist scope never shares a read: each one re-proves the requester's authority.
        seen = reads()
        with patch.object(self.reporter, "_specialist_scope_active", return_value=True), self.reporter._issue_snapshot():
            self.reporter._effect_issue(native.ISSUE)
            self.reporter._effect_issue(native.ISSUE)
        self.assertEqual(reads(), seen + 2)
        seen = reads()
        self.reporter._effect_issue(native.ISSUE)  # outside a send: always fresh
        self.reporter._effect_issue(native.ISSUE)
        self.assertEqual(reads(), seen + 2)


@unittest.skipIf(native.CORE is not None, f"native source unavailable ({native.CORE})")
class ClosedBindingScenarios(unittest.TestCase):
    """Finished bindings close (HF-917 P4). Bindings never retired: live, 330 of them, nearly all finished, were
    each looked at on every 2 s tick. A finished binding whose reporting is settled is now closed; the loop works
    on open bindings only, so an idle tick costs the same with 2 or 12 finished bindings. A newer event on its
    task, or a new or changed reporting row for its issue, opens it again."""

    def setUp(self):
        from linear_fake_api import Clock, FakeLinear
        from hermes_fleet_linear_plugin.api import LinearAPI
        from hermes_fleet_linear_plugin.store import Store
        self.fixture = native.NativeBridgeScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.board, self.clock = self.fixture.board, Clock(time.time())
        self.remote = FakeLinear(self.clock)
        self.addCleanup(self.remote.close)
        self.reporter = native.Bridge(Store(self.fixture.home / "closed.db"),
                                      LinearAPI(lambda: "synthetic", endpoint=self.remote.url, clock=self.clock),
                                      self.board, profile="default", clock=self.clock)
        self.tasks = {}
        self.live = self.add("live", finish=False)  # one open binding keeps its usual per-tick cost

    def add(self, name, *, finish=True):
        issue = f"issue-{name}"
        self.remote.add_issue(issue, f"OPS-{len(self.tasks) + 1}", project=None)
        with self.board.conn() as conn:
            task = native.kb.create_task(conn, title=f"Native {name} work", assignee="default")
            native.kb.claim_task(conn, task, claimer="native-test-worker")
        self.reporter.track(issue, task)
        if finish:
            with self.board.conn() as conn:
                self.assertTrue(native.kb.complete_task(conn, task, result="Verified investigation found the precise bounded outcome"))
        self.tasks[issue] = task
        return issue

    def settle(self):
        for _ in range(3):
            self.clock.now += 3
            self.reporter.pump_kanban()
            self.reporter.flush()

    def closed(self):
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            return {row[0] for row in db.execute("SELECT issue_id FROM work WHERE closed_at IS NOT NULL")}

    def idle_cost(self):
        """Store transactions, board reads and Linear requests of one idle tick's pump and full recheck."""
        from hermes_fleet_linear_plugin.store import Store
        counts = {"store": 0, "board": 0}
        connection, read = Store._thread_connection, Kanban.read_conn
        def store(*args, **kwargs):
            counts["store"] += 1
            return connection(*args, **kwargs)
        def board(*args, **kwargs):
            counts["board"] += 1
            return read(*args, **kwargs)
        before = len(self.remote.requests)
        self.clock.now += 3
        with patch.object(Store, "_thread_connection", store), patch.object(Kanban, "read_conn", board):
            self.reporter.pump_kanban()
            self.reporter.recheck(force=True)
        return counts["store"], counts["board"], len(self.remote.requests) - before

    def test_finished_bindings_close_and_an_idle_tick_costs_the_same_however_many(self):
        for number in range(2):
            self.add(f"done-{number}")
        self.settle()
        self.assertEqual(self.remote.state("issue-done-0"), "Done")
        self.assertEqual(self.closed(), {"issue-done-0", "issue-done-1"})
        self.idle_cost()
        few = self.idle_cost()
        for number in range(2, 12):
            self.add(f"done-{number}")
        self.settle()
        self.assertEqual(self.closed(), {f"issue-done-{number}" for number in range(12)})
        self.idle_cost()
        self.assertEqual(self.idle_cost(), few)

    def test_a_newer_event_on_its_task_opens_it_and_it_is_reported(self):
        self.add("done")
        self.settle()
        self.assertIn("issue-done", self.closed())
        self.clock.now += 1
        with self.board.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
            native.kb.add_comment(conn, self.tasks["issue-done"], "operator", "A later note on finished work")
        newest = max(event.id for event in self.board.history(self.tasks["issue-done"], 0))
        self.reporter.pump_kanban()
        self.assertEqual(self.reporter.store.get("issue-done")["last_event_id"], newest)
        self.settle()
        self.assertIn("issue-done", self.closed())

    def test_bindings_from_before_closing_open_at_migration_and_the_first_pump_closes_the_finished_ones(self):
        # Live had 383 bindings, nearly all finished, when this shipped: they open, then close on the first pump.
        from hermes_fleet_linear_plugin.store import Store
        self.add("done-a")
        self.add("done-b")
        self.settle()
        self.assertEqual(self.closed(), {"issue-done-a", "issue-done-b"})
        path = self.reporter.store.path
        with closing(sqlite3.connect(path)) as db:  # the store as the previous build left it
            for trigger in ("reopen_work_outbox_insert", "reopen_work_outbox_update"):
                db.execute(f"DROP TRIGGER {trigger}")
            db.execute("ALTER TABLE work DROP COLUMN closed_at")
            db.commit()
        store = Store(path)
        restarted = native.Bridge(store, self.reporter.api, self.board, profile="default", clock=self.clock)
        self.assertEqual(self.closed(), set())
        self.assertEqual({row["issue_id"] for row in store.open_work("native")},
                         {"issue-live", "issue-done-a", "issue-done-b"})
        outbox = lambda: sqlite3.connect(path).execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
        rows = outbox()
        restarted.pump_kanban()
        restarted.flush()
        self.assertEqual(self.closed(), {"issue-done-a", "issue-done-b"})
        self.assertEqual({row["issue_id"] for row in store.open_work("native")}, {"issue-live"})
        self.assertEqual(outbox(), rows)  # closing reported nothing again
        self.assertEqual(Store(path).open_work("native"), store.open_work("native"))  # opening again keeps it

    def test_a_new_reporting_row_for_its_issue_opens_it(self):
        self.add("done")
        self.settle()
        self.assertIn("issue-done", self.closed())
        self.reporter.comment("issue-done", "A note for people")
        self.assertNotIn("issue-done", self.closed())
        self.settle()
        self.assertFalse(self.reporter.store.pending())  # settled (a note on Done work is not posted)
        self.assertIn("issue-done", self.closed())
        with closing(sqlite3.connect(self.reporter.store.path)) as db:  # send bookkeeping alone leaves it closed
            db.execute("UPDATE outbox SET attempts=attempts")
            db.commit()
        self.assertIn("issue-done", self.closed())

    def test_a_damaged_board_holds_a_finished_binding_open_with_nothing_saved(self):
        # Closing saves state, so (as for bind and create intent) its board is inspected first. Only the damaged
        # board's binding is held; a finished binding on a sound board closes.
        self.add("done")
        self.remote.add_issue("issue-project", "OPS-90", project=None)
        project = native.Kanban("project-work", profile="default", profile_home=self.fixture.home)
        with project.conn() as conn:
            task = native.kb.create_task(conn, board="project-work", title="Native project work", assignee="default")
            native.kb.claim_task(conn, task, claimer="native-test-worker")
            self.assertTrue(native.kb.complete_task(conn, task, result="Verified investigation found the precise bounded outcome"))
        self.tasks["issue-project"] = task
        self.reporter.track("issue-project", task, board="project-work")
        self.settle()
        self.assertEqual(self.closed(), {"issue-done", "issue-project"})
        self.clock.now += 1
        for issue in ("issue-done", "issue-project"):  # a later note opens each again
            adapter = self.board if issue == "issue-done" else project
            with adapter.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=self.clock()):
                native.kb.add_comment(conn, self.tasks[issue], "operator", "A later note on finished work")
        def damaged(conn):
            return "project-work" in conn.execute("PRAGMA database_list").fetchone()[2]  # the default board fails
        with bridge_module._native_validation_lock:
            bridge_module._native_validated.clear()
        with patch.object(Kanban, "native_integrity_ok", staticmethod(damaged)):
            self.settle()
            self.assertEqual(self.closed(), {"issue-project"})
            before = self.reporter.store.get("issue-done")
            self.settle()
            self.assertEqual(self.reporter.store.get("issue-done"), before)  # nothing saved, however often it is tried
        with bridge_module._native_validation_lock:
            bridge_module._native_validated.clear()
        self.clock.now += 61  # a refused board is inspected again after a minute
        self.settle()
        self.assertEqual(self.closed(), {"issue-done", "issue-project"})

    def test_a_closed_binding_s_old_live_steps_are_pruned_and_its_record_is_kept(self):
        # Live, the outbox was never pruned (13k rows, most of them week-old live steps of finished work).
        # A closed binding's sent or failed live steps (ephemeral actions and thoughts) older than a week are
        # deleted; its statuses, comments and responses stay, and pruning leaves the binding closed.
        self.add("done")
        self.add("old-open", finish=False)
        def step(issue, kind, *, state="sent", ephemeral=True, held=None):
            payload = {"issue_id": issue, "task_id": self.tasks[issue], "session_id": "session-1", "ephemeral": ephemeral,
                       "enqueued_at": self.clock() - 30, "content": {"type": kind, "body": "a live step"}}
            row_id = str(uuid.uuid4())
            with closing(sqlite3.connect(self.reporter.store.path)) as db:
                db.execute("INSERT INTO outbox(id, kind, payload, next_at, state, hold_reason) VALUES (?,?,?,?,?,?)",
                           (row_id, "activity", json.dumps(payload), self.clock(), state, held))
                db.commit()
            return row_id
        old = [step("issue-done", "action"), step("issue-done", "thought", state="failed")]
        kept = [step("issue-done", "response", ephemeral=False), step("issue-done", "action", held="retained"),
                step("issue-old-open", "action")]
        self.settle()
        self.assertIn("issue-done", self.closed())
        self.assertNotIn("issue-old-open", self.closed())
        def ids():
            with closing(sqlite3.connect(self.reporter.store.path)) as db:
                return {row[0] for row in db.execute("SELECT id FROM outbox")}
        rows = len(ids())
        self.clock.now += 6 * 86400
        self.settle()
        self.assertEqual(len(ids()), rows)  # nothing is a week old yet
        self.clock.now += 2 * 86400
        self.settle()
        self.assertFalse(set(old) & ids())
        self.assertEqual(set(kept) - ids(), set())
        self.assertEqual(len(ids()), rows - len(old))
        self.assertIn("issue-done", self.closed())
        self.assertTrue(any(status for status in self.statuses_of("issue-done")))

    def statuses_of(self, issue):
        with closing(sqlite3.connect(self.reporter.store.path)) as db:
            return [row[0] for row in db.execute("SELECT id FROM outbox WHERE kind='status' AND "
                                                 "json_extract(payload,'$.issue_id')=?", (issue,))]


if __name__ == "__main__":
    unittest.main()
