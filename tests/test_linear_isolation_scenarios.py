"""One unavailable native binding or original project line cannot starve others."""
from contextlib import closing, nullcontext
import json
import unittest
from unittest.mock import patch

import test_linear_native_bridge_scenarios as native
import test_linear_scope_effect_scenarios as scope
from test_linear_content_actions import ContentRemote


@unittest.skipIf(native.CORE is not None, f"native source unavailable ({native.CORE})")
class IsolationScenarios(unittest.TestCase):
    def setUp(self):
        self.fixture = scope.ScopeEffectScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.board = self.fixture.board

    def reporting(self, name):
        with patch("linear_fake_api.FakeLinear", ContentRemote):
            return self.fixture.reporting(name)

    def queue_content(self, reporter, issue_id):
        from hermes_fleet_linear_plugin import chat, transport
        reporter.profile_home = self.fixture.fixture.fixture.home
        context = transport.NativeContext(home=str(reporter.profile_home), profile="default",
            platform="api", source="api", session_key="isolated-content", session_id="isolated-session")
        identity = "b9e5907c-801d-42f8-924f-eb9c738ac1a7"
        queued = json.loads(chat.handle(reporter, {"action": "add_comment", "issue": issue_id,
            "id": identity, "body": "Authorized independent discussion"}, context))
        self.assertTrue(queued["ok"], queued)
        return identity

    def check_history_isolation(self, *, other_board=False, lazy=False, comments=False, stamp=float("inf")):
        from hermes_cli.sqlite_safe_read import connect_tracked
        clock, remote, reporter, task_id = self.reporting("isolated-history")
        reporter.flush()
        remote.add_issue("independent", "OPS-2", project=None)
        adapter = native.Kanban("independent", profile="default",
            profile_home=self.fixture.fixture.fixture.home) if other_board else self.board
        with adapter.conn() as conn:
            other = native.kb.create_task(conn, title="OPS-2: independent work", assignee="default")
        reporter.track("independent", other, board=adapter.board)
        clock.now += 1
        with adapter.conn() as conn, patch("hermes_cli.kanban_db.time.time", return_value=clock()):
            native.kb.complete_task(conn, other, result="Verified independent native outcome")
        if comments:
            with self.board.conn() as conn:
                native.kb.add_comment(conn, task_id, "operator", "Native comment requiring inspection")
        before = reporter.store.get(native.ISSUE)
        binding = reporter.store.native_binding(native.ISSUE)
        identity = self.queue_content(reporter, "independent")
        database = native.Path(native.kb.kanban_db_path(board=self.board.board))
        with closing(connect_tracked(database)) as conn:
            table = "task_comments" if comments else "task_events"
            conn.execute(f"UPDATE {table} SET created_at=? WHERE task_id=?", (stamp, task_id))
            conn.commit()
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        committed = database.read_bytes()
        if not comments:
            if isinstance(stamp, str):
                self.assertTrue(all(event.created_at == 0 for event in self.board.history(task_id, 0)))
            else:
                with self.assertRaises(native.LinearError):
                    self.board.history(task_id, 0)
        history = self.board.history
        def deferred_history(*args, **kwargs):
            yield from history(*args, **kwargs)  # The actual native decoder fails during iteration.
        with patch.object(self.board, "history", side_effect=deferred_history) if lazy else nullcontext():
            reporter.tick()
        self.assertEqual(reporter.store.get(native.ISSUE), before)
        self.assertEqual(reporter.store.native_binding(native.ISSUE), binding)
        self.assertFalse(reporter.store.pending(native.ISSUE))
        self.assertGreater(reporter.store.get("independent")["last_event_id"], 0)
        self.assertEqual(remote.state("independent"), "Done")
        self.assertIn("Authorized independent discussion", remote.bodies("independent"))
        self.assertEqual(reporter.store.outbox_row(identity)["state"], "sent")
        self.assertEqual(database.read_bytes(), committed)

    def test_nonfinite_native_event_history_holds_only_binding_on_same_board(self):
        self.check_history_isolation()

    def test_nonfinite_native_event_history_holds_only_binding_across_boards(self):
        self.check_history_isolation(other_board=True)

    def test_deferred_native_history_iteration_failure_does_not_abort_tick(self):
        self.check_history_isolation(lazy=True)

    def test_native_unknown_timestamp_fallback_keeps_other_work_usable(self):
        self.check_history_isolation(stamp="not-an-epoch")

    def test_native_comment_collection_failure_keeps_other_binding_and_content_usable(self):
        self.check_history_isolation(comments=True)

if __name__ == "__main__":
    unittest.main()
