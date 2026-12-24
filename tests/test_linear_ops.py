"""Operators can see every held item and clear it through a supported command, never a database edit."""
import argparse
import io
import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from linear_fake_api import load_plugin
from linear_ingress_fixture import IngressStore, Route

load_plugin()
from hermes_fleet_linear_plugin import ops
from hermes_fleet_linear_plugin.store import Store


class LinearOperatorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state, self.inbox = self.home / "state.db", self.home / "ingress.db"
        self.store = Store(self.state)
        # The CLI reads real native boards where core is importable; keep these tests on fixtures (HF-827).
        for name, fake in (("native_boards", lambda board: None), ("native_board_names", lambda: [])):
            patcher = patch.object(ops, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def cli(self, *argv):
        parser = argparse.ArgumentParser()
        ops.setup(parser)
        out = io.StringIO()
        with redirect_stdout(out):
            code = ops.run(parser.parse_args(argv), self.state, self.inbox, "default")
        return code, out.getvalue()

    def uncertain(self, kind, issue, *, settled=True, **payload):
        if kind == "status":
            self.store.bind_native(issue, f"native-{issue}", "default", "default", at=0)
            payload["task_id"] = f"native-{issue}"
        elif kind == "description":
            payload.update(content_action=True, unlinked_content=True)
        row = self.store.enqueue(kind, {"issue_id": issue, **payload}, at=100)
        saved = self.store.outbox_row(row)
        self.store.rewrite(row, {**saved["payload"], "write_started": True}, 100)
        if settled:  # the gateway has given up on settling it by itself
            self.store.mark(row, "failed")
        return row

    def test_nothing_held_is_said_plainly(self):
        self.assertEqual(self.cli("status"), (0, "Linear: nothing is held.\n"))

    def test_uncertain_status_and_description_are_listed_and_resolved_by_command(self):
        status = self.uncertain("status", "issue-1", state="done", terminal=True)
        description = self.uncertain("description", "issue-5", id=str(uuid.uuid4()), body="New",
                                     expected_description="Old", content_action=True)
        self.assertTrue(self.store.issue_reconciliation_blocked("issue-1"))
        self.assertTrue(self.store.issue_reconciliation_blocked("issue-5"))
        code, text = self.cli("status")
        self.assertEqual(code, 1)
        for row in (status, description):
            self.assertIn(f"hermes linear resolve {row} applied|not_applied", text)
        self.assertEqual(self.cli("resolve", status, "applied", "--evidence", "Issue shows Done")[0], 0)
        self.assertEqual(self.cli("resolve", description, "not_applied", "--evidence", "Old text in Linear")[0], 0)
        self.assertFalse(self.store.issue_reconciliation_blocked("issue-1"))
        self.assertFalse(self.store.issue_reconciliation_blocked("issue-5"))
        self.assertEqual(self.cli("status")[0], 0)
        self.assertEqual(self.cli("resolve", status, "applied", "--evidence", "again")[0], 1)  # already resolved
        self.assertEqual(self.store.unreported_failed(), [])  # the operator acted: no "held" alert follows

    def test_in_flight_write_is_shown_but_cannot_be_resolved_under_the_sender(self):
        row = self.uncertain("status", "issue-6", settled=False, state="done", terminal=True)
        [item] = ops.stuck(self.state, self.inbox, "default", now=160)
        self.assertFalse(item["act"])
        self.assertIn("being sent", item["why"])
        self.assertEqual(self.cli("resolve", row, "not_applied", "--evidence", "Linear shows Todo")[0], 1)
        self.assertTrue(self.store.issue_reconciliation_blocked("issue-6"))
        [late] = ops.stuck(self.state, self.inbox, "default", now=100 + 3601)
        self.assertTrue(late["act"])  # held unsent for an hour: the health check fires

    def test_locked_state_database_is_an_error_not_an_all_clear(self):
        from unittest.mock import patch
        with patch.object(ops, "_read") as read:
            read.return_value.execute.side_effect = sqlite3.OperationalError("database is locked")
            with self.assertRaises(sqlite3.OperationalError):
                ops.stuck(self.state, self.inbox, "default")

    def test_retried_terminal_comment_never_asks_for_resolve(self):
        self.store.bind_native("issue-7", "native-7", "default", "default", at=0)
        comment = self.store.enqueue("comment", {"issue_id": "issue-7", "task_id": "native-7", "body": "Done", "terminal": True}, at=100)
        self.store.retry(self.store.outbox_row(comment), 100)
        self.store.mark(comment, "failed")
        items = ops.stuck(self.state, self.inbox, "default", now=200)
        self.assertEqual([(i["ref"], i["act"]) for i in items], [(comment, False)])
        self.assertNotIn("resolve", items[0]["action"])
        self.assertEqual(ops.stuck(self.state, self.inbox, "default", now=100 + 8 * 86_400), [])

    def test_a_parked_delivery_and_its_held_notice_are_listed_and_left_alone(self):
        route = Route("default", "default", "/webhook/default", self.home / "unused", self.inbox)
        event = {"type": "AgentSessionEvent", "action": "created", "agentSession": {"issue": {"id": "issue-2"}}}
        IngressStore(self.inbox).enqueue(route, "parked-1", json.dumps(event).encode())
        with closing(sqlite3.connect(self.inbox)) as db, db:
            db.execute("UPDATE deliveries SET status = 'failed', attempts = 104")
        notice = self.store.enqueue_once("comment", {"issue_id": "issue-2", "body": "Set aside.",
                                                     "parked_delivery": "default:parked-1"},
                                         "default:parked-1", at=100)
        self.store.delivery_allowed(notice)  # the gateway holds a notice for an issue with no task link
        items = {i["ref"]: i for i in ops.stuck(self.state, self.inbox, "default", now=200)}
        self.assertEqual({ref: (i["issue"], i["act"]) for ref, i in items.items()},
                         {"parked-1": ("issue-2", True), notice: ("issue-2", False)})  # the notice itself needs nobody
        self.assertIn("delegate the issue again", items["parked-1"]["action"])
        self.assertEqual(ops.stuck(self.state, self.inbox, "worker-a", now=200)[0]["ref"], notice)  # another profile's inbox row
        self.assertEqual(self.cli("status")[0], 1)
        self.assertEqual(self.store.due(10**12), [])  # the notice never posts
        for retired in ("replay", "dismiss"):
            with self.subTest(command=retired), self.assertRaises(SystemExit):
                self.cli(retired, "parked-1")
        with closing(sqlite3.connect(self.inbox)) as db:
            self.assertEqual(db.execute("SELECT status, attempts FROM deliveries").fetchone(), ("failed", 104))

    def inbox_row(self, delivery, *, at, status="failed", person="user-1", issue="issue-2", action="created", signal=None, kind="AgentSessionEvent"):
        event = {"type": kind, "action": action, "agentSession": {"id": "s", "creatorId": "user-1", "issue": {"id": issue}}}
        if action == "prompted":
            event["agentActivity"] = {"id": delivery, "userId": person, **({"signal": signal} if signal else {})}
        else:
            event["agentSession"]["creatorId"] = person
        route = Route("default", "default", "/webhook/default", self.home / "unused", self.inbox)
        IngressStore(self.inbox).enqueue(route, delivery, json.dumps(event).encode())
        with closing(sqlite3.connect(self.inbox)) as db, db:
            db.execute("UPDATE deliveries SET status = ?, attempts = 9, received_at = ? WHERE delivery_id = ?", (status, at, delivery))

    def parked(self, ref="parked-1", now=2000):
        """(needs someone, why, next step) of one parked delivery; the inbox itself never changes."""
        item = next(i for i in ops.stuck(self.state, self.inbox, "default", now=now) if i["ref"] == ref)
        with closing(sqlite3.connect(self.inbox)) as db:
            self.assertEqual(db.execute("SELECT status FROM deliveries WHERE delivery_id = ?", (ref,)).fetchone(), ("failed",))
        return item["act"], item["why"], item["action"]

    def test_a_parked_delivery_stops_needing_someone_after_seven_days(self):
        self.inbox_row("parked-1", at=1000)
        self.assertTrue(self.parked(now=1000 + ops.AGE_LIMIT - 1)[0])
        act, why, action = self.parked(now=1000 + ops.AGE_LIMIT)
        self.assertEqual((act, action), (False, ops.NOTHING))
        self.assertIn("more than 7 days ago", why)
        code, text = self.cli("status")  # the real clock: decades later
        self.assertEqual(code, 0, text)
        self.assertIn("1 retained record(s), no action needed", text)
        self.assertIn("parked-1", self.cli("status", "--all")[1])

    def test_an_unreadable_parked_delivery_ages_out_too(self):
        route = Route("default", "default", "/webhook/default", self.home / "unused", self.inbox)
        IngressStore(self.inbox).enqueue(route, "parked-1", b"[]")
        with closing(sqlite3.connect(self.inbox)) as db, db:
            db.execute("UPDATE deliveries SET status = 'failed', attempts = 9, received_at = 1000")
        self.assertTrue(self.parked()[0])
        self.assertFalse(self.parked(now=1000 + ops.AGE_LIMIT)[0])

    def test_a_later_handled_request_by_the_same_person_settles_a_parked_one(self):
        self.inbox_row("parked-1", at=1000)
        for name, fields in {"earlier": {"at": 900}, "still waiting": {"at": 1100, "status": "pending"},
                             "another issue": {"at": 1100, "issue": "issue-3"}, "someone else": {"at": 1100, "person": "user-2"},
                             "an edit of the issue": {"at": 1100, "kind": "Issue"}}.items():
            with self.subTest(name):
                self.inbox_row(name, **{"status": "imported", **fields})
                self.assertTrue(self.parked()[0])
        self.inbox_row("again", at=1200, status="imported")
        act, why, _ = self.parked()
        self.assertFalse(act)
        self.assertIn("a later request was handled", why)

    def test_a_parked_stop_asks_for_stop_again_and_a_plain_reply_does_not_settle_it(self):
        self.inbox_row("parked-1", at=1000, action="prompted", signal="stop")
        self.assertIn("press Stop again", self.parked()[2])
        self.assertNotIn("delegate", self.parked()[2])
        self.inbox_row("reply", at=1100, status="imported", action="prompted")
        self.assertTrue(self.parked()[0])
        self.inbox_row("stop-2", at=1200, status="imported", action="prompted", signal="stop")
        self.assertFalse(self.parked()[0])

    def test_a_delivery_dismissed_by_the_previous_version_stays_dismissed(self):
        self.inbox_row("parked-1", at=1000)
        with closing(sqlite3.connect(self.state)) as db, db:  # what `hermes linear dismiss` recorded
            db.execute("INSERT INTO metadata (key, value) VALUES ('dismissed-delivery:default:parked-1', '{}')")
        act, why, action = self.parked()
        self.assertEqual((act, action), (False, ops.NOTHING))
        self.assertIn("dismissed by an operator", why)

    def delegate(self, issue, target, *, state, receipt=False):
        self.store.bind_native(issue, f"native-{issue}", "default", "default", at=0)
        row = self.store.enqueue("delegate", {"id": str(uuid.uuid4()), "issue_id": issue, "content_action": True,
                                              "delegate_routing_version": 1, "write_started": False,
                                              "target_delegate_id": target, "task_id": f"native-{issue}"}, at=100)
        if receipt:
            saved = self.store.outbox_row(row)
            self.store.rewrite(row, {**saved["payload"], "delegate_receipt": {"issue_id": issue, "delegate_id": target,
                                                                              "updated_at": "2026-01-01T00:00:00Z"}}, 100)
        self.store.mark(row, state)
        return row

    def test_refused_delegate_write_superseded_by_an_applied_one_needs_no_operator(self):
        stale = self.delegate("issue-12", "app-1", state="failed")
        self.delegate("issue-12", "app-1", state="sent", receipt=True)
        other = self.delegate("issue-13", "app-1", state="failed")
        self.delegate("issue-13", "app-2", state="sent", receipt=True)  # a different delegate does not settle it
        items = {i["ref"]: i for i in ops.stuck(self.state, self.inbox, "default", now=200)}
        self.assertFalse(items[stale]["act"])
        self.assertIn("already", items[stale]["why"])
        self.assertTrue(items[other]["act"])
        self.assertIn("redo the step", items[other]["action"])

    def test_fences_and_undelivered_writes_explain_the_next_step(self):
        self.store.fence_scope("issue-3", "requester outside scope", at=50)
        refused = self.store.enqueue("comment", {"issue_id": "issue-4", "body": "evidence", "content_action": True, "unlinked_content": True}, at=100)
        self.store.mark(refused, "failed")
        self.store.bind_native("issue-4", "native-4", "default", "default", at=0)
        thought = self.store.enqueue("activity", {"issue_id": "issue-4", "task_id": "native-4", "session_id": "s",
                                                  "content": {"type": "thought", "body": "Working"}}, at=100)
        self.store.mark(thought, "failed")
        items = {i["ref"]: i for i in ops.stuck(self.state, self.inbox, "default", now=200)}
        self.assertIn("approved procedure", items["fence"]["action"])
        self.assertIn("redo the step", items[refused]["action"])
        self.assertNotIn(thought, items)  # a dropped thought holds nothing
        self.assertFalse(items["fence"]["act"])  # a policy fence alone is not an alarm
        self.assertNotIn("requester outside scope", ops.report(list(items.values())))  # reasons stay in the database
        self.assertTrue(items[refused]["act"])


    # HF-823: a CI or dependency park the gateway never resumed is an operator item.
    def board(self, *tasks):
        """A native board with core's two tables: (task_id, status, [(kind, payload, created_at), ...][, assignee])."""
        path = self.home / "board.db"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT NOT NULL, assignee TEXT)")
            db.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, "
                       "payload TEXT, created_at INTEGER)")
            for task_id, status, events, *assignee in tasks:
                db.execute("INSERT INTO tasks VALUES (?,?,?)", (task_id, status, (assignee or ["default"])[0]))
                for kind, payload, at in events:
                    db.execute("INSERT INTO task_events (task_id,kind,payload,created_at) VALUES (?,?,?,?)",
                               (task_id, kind, json.dumps(payload) if payload is not None else None, at))
            db.commit()
        return {"work": path}.get

    @staticmethod
    def parked_on(reason):
        return {"reason": reason, "kind": "needs_input", "requested_kind": "dependency", "rekind_reason": "no_open_parent"}

    def test_park_past_its_window_needs_an_operator(self):
        ci = self.parked_on("CI gate: https://github.com/o/r/pull/7 within 90m")
        tasks = []
        for n, (status, events) in enumerate((
                ("blocked", [("blocked", ci, 0), ("worker_result", {"exit_code": 130}, 1)]),  # stuck: 90 + 15 min passed
                ("blocked", [("blocked", self.parked_on("CI gate: o/r@" + "a" * 40), 0)]),  # default 3 h window: in progress
                ("triage", [("block_loop_detected", ci, 0)]),  # the loop breaker keeps the same wait
                ("blocked", [("blocked", self.parked_on("Waits on: ABC-12"), 0)]),  # dependency: default 3 h window
                ("blocked", [("blocked", ci, 0), ("unblocked", None, 10), ("blocked", {"reason": "need a decision",
                                                                                     "kind": "needs_input"}, 20)]),
                ("ready", [("blocked", ci, 0), ("unblocked", None, 10)]),  # resumed
                ("blocked", [("blocked", {"reason": "CI gate: https://github.com/o/r/pull/7"}, 0)]))):  # not re-kinded
            self.store.bind_native(f"issue-p{n}", f"t_p{n}", "default", "work", at=0)
            tasks.append((f"t_p{n}", status, events))
        boards = self.board(*tasks)
        now = 90 * 60 + 15 * 60 + 1
        items = {i["ref"]: i for i in ops.stuck(self.state, self.inbox, "default", now=now, boards=boards)}
        self.assertTrue(items["t_p0"]["act"])
        self.assertIn("parked on CI", items["t_p0"]["why"])
        self.assertEqual(items["t_p0"]["issue"], "issue-p0")
        self.assertFalse(items["t_p1"]["act"])
        self.assertTrue(items["t_p2"]["act"])
        self.assertFalse(items["t_p3"]["act"])
        self.assertIn("dependency", items["t_p3"]["why"])
        self.assertNotIn("t_p4", items)  # a later question is a person's, not a park
        self.assertNotIn("t_p5", items)
        self.assertNotIn("t_p6", items)
        # A minute inside the grace the park is still in progress.
        early = {i["ref"]: i for i in ops.stuck(self.state, self.inbox, "default", now=now - 120, boards=boards)}
        self.assertFalse(early["t_p0"]["act"])
        late = {i["ref"]: i for i in ops.stuck(self.state, self.inbox, "default", now=86_400 + 15 * 60 + 1, boards=boards)}
        self.assertTrue(late["t_p1"]["act"] and late["t_p3"]["act"])
        # The CLI (and the container health check that runs it) exits 1 for it.
        with patch.object(ops, "native_boards", boards):
            with patch.object(ops.time, "time", return_value=now):
                code, out = self.cli("status")
        self.assertEqual(code, 1)
        self.assertIn("2 item(s) need an operator, 2 in progress", out.splitlines()[0])
        self.assertIn("ACT issue-p0 [t_p0]", out)
        # Without a readable board the outbox view still works.
        self.assertEqual(ops.stuck(self.state, self.inbox, "default", now=now, boards=lambda board: None), [])

    # HF-827: a park on a task no Linear issue is bound to is listed too, under its board.
    def test_unbound_park_past_its_window_needs_an_operator(self):
        ci = self.parked_on("CI gate: https://github.com/o/r/pull/7 within 90m")
        self.store.bind_native("issue-b0", "t_b0", "default", "work", at=0)
        boards = self.board(("t_b0", "blocked", [("blocked", ci, 0)]),  # bound: listed once, under its issue
                            ("t_u0", "blocked", [("blocked", ci, 0), ("worker_result", {"exit_code": 130}, 1)]),
                            ("t_u1", "blocked", [("blocked", self.parked_on("CI gate: o/r@" + "a" * 40), 0)]),
                            ("t_u2", "blocked", [("blocked", {"reason": "need a decision", "kind": "needs_input"}, 0)]),
                            ("t_u3", "ready", [("blocked", ci, 0), ("unblocked", None, 10)]),
                            # another profile's park: this gateway never resumes it, so it is not flagged here
                            ("t_u4", "blocked", [("blocked", ci, 0)], "coder"))
        now = 90 * 60 + 15 * 60 + 1
        names = lambda: ["default", "work"]  # noqa: E731 - "default" has no board file here
        items = {i["ref"]: i for i in ops.stuck(self.state, self.inbox, "default", now=now, boards=boards, board_names=names)}
        self.assertEqual(sorted(items), ["t_b0", "work:t_u0", "work:t_u1"])
        self.assertEqual(items["t_b0"]["issue"], "issue-b0")
        self.assertTrue(items["work:t_u0"]["act"])
        self.assertEqual(items["work:t_u0"]["issue"], "-")
        self.assertIn("parked on CI and still blocked", items["work:t_u0"]["why"])
        self.assertIn("no Linear issue", items["work:t_u0"]["why"])
        self.assertFalse(items["work:t_u1"]["act"])  # default 3 h window: still in progress
        # Without the board list (older callers) only bound tasks are read, as before.
        self.assertEqual(sorted(i["ref"] for i in ops.stuck(self.state, self.inbox, "default", now=now, boards=boards)), ["t_b0"])
        # The CLI scans every board, so the health check exits 1 for the unbound park.
        with patch.object(ops, "native_boards", boards), patch.object(ops, "native_board_names", names):
            with patch.object(ops.time, "time", return_value=now):
                code, out = self.cli("status")
        self.assertEqual(code, 1)
        self.assertIn("ACT - [work:t_u0]", out)
        # The other profile's gateway lists its own park.
        theirs = ops.stuck(self.state, self.inbox, "coder", now=now, boards=boards, board_names=names)
        self.assertEqual(sorted(i["ref"] for i in theirs), ["t_b0", "work:t_u4"])

    # HF-827 review: a worker shell pins HERMES_KANBAN_DB, so core resolves every board name to one file.
    def test_a_pinned_board_database_is_read_once_under_its_own_board(self):
        ci = self.parked_on("CI gate: https://github.com/o/r/pull/7 within 90m")
        path = self.board(("t_u0", "blocked", [("blocked", ci, 0)]))("work")
        pinned = lambda board: path  # noqa: E731 - what kanban_db_path returns for every board under the pin
        names = lambda: ["camofox", "default", "ops", "work"]  # noqa: E731
        now = 90 * 60 + 15 * 60 + 1
        own = lambda found: "work" if found == path.resolve() else None  # noqa: E731 - core's layout says whose it is
        items = []
        ops._parks(self.store_db(), pinned, now, lambda *a: items.append(a), names, "default", own)
        self.assertEqual([item[1] for item in items], ["work:t_u0"])
        # Unrecognised by the layout, it is still read once, under the first name that resolved to it.
        items.clear()
        ops._parks(self.store_db(), pinned, now, lambda *a: items.append(a), names, "default", lambda found: None)
        self.assertEqual([item[1] for item in items], ["camofox:t_u0"])
        # The public entry point does the same.
        with patch.object(ops, "native_board_of", own):
            refs = [i["ref"] for i in ops.stuck(self.state, self.inbox, "default", now=now, boards=pinned, board_names=names)]
        self.assertEqual(refs, ["work:t_u0"])

    def store_db(self):
        db = sqlite3.connect(self.state)
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        return db


if __name__ == "__main__":
    unittest.main()
