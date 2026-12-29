"""Real native admission under the one-owner rule; no fabricated client or approval context.

An assignment creates its one task ready with the ``linear:<issue_id>`` idempotency key after
the admission checks; Stop is upstream's plain block. Nothing here needs the fork's guarded
block/unblock controls."""
from __future__ import annotations

import contextlib
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_linear_native_bridge_scenarios as scenarios


@unittest.skipUnless(os.environ.get("HERMES_AGENT_SRC"), "requires explicit native source")
class GuardedAdmissionScenarios(unittest.TestCase):
    def setUp(self):
        self.fixture = scenarios.NativeBridgeScenarios()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.board, self.bridge, self.store = self.fixture.board, self.fixture.bridge, self.fixture.store

    def assign(self):
        self.bridge.handle_webhook(self.fixture.event())
        return self.store.get(scenarios.ISSUE)["task_id"]

    def prepared_chat_task(self):
        task = self.board.create(title="Fresh chat-origin outcome", initial_status="blocked")
        self.bridge.track(scenarios.ISSUE, task.id, requester_session=scenarios.SESSION)
        return task.id

    def pending_contents(self):
        return [row["payload"]["content"] for row in self.store.pending()
                if row["kind"] == "activity"]

    def test_pristine_chat_preparation_reports_no_human_input_or_activation(self):
        task_id = self.prepared_chat_task()
        self.bridge.pump_kanban()
        contents = self.pending_contents()
        self.assertFalse(any(content["type"] == "elicitation" for content in contents))
        self.assertTrue(any(content["type"] == "thought" and content["body"].startswith("Queued.")
                            and "nothing is needed from you" in content["body"] for content in contents))
        self.assertFalse(any("admission" in (content.get("body") or "") for content in contents))
        self.assertEqual(self.board.get(task_id).status, "blocked")
        events = self.board.history(task_id, 0)
        self.assertEqual([event.kind for event in events], ["created", "blocked"])
        self.assertEqual(self.store.get(scenarios.ISSUE)["last_event_id"], events[-1].id)
        # A repeated reporting pump advances no work and duplicates no notice.
        before = self.store.pending()
        self.bridge.pump_kanban()
        self.assertEqual(self.store.pending(), before)

    def test_preparation_reporting_does_not_mask_later_operator_stop(self):
        task_id = self.prepared_chat_task()
        self.bridge.pump_kanban()
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.block_task(conn, task_id, reason="operator Stop", kind="needs_input"))
        self.bridge.pump_kanban()
        self.assertTrue(any(content["type"] == "elicitation" and "operator Stop" in content["body"]
                            for content in self.pending_contents()))
        self.assertEqual(self.board.get(task_id).status, "blocked")

    def test_later_block_cannot_impersonate_creation_by_reusing_initial_reason(self):
        task_id = self.prepared_chat_task()
        self.bridge.pump_kanban()
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.block_task(conn, task_id, reason="initial_status", kind="needs_input"))
        self.bridge.pump_kanban()
        self.assertTrue(any(content["type"] == "elicitation" and "initial_status" in content["body"]
                            for content in self.pending_contents()))

    def test_nonblocked_creation_does_not_prove_initial_preparation(self):
        task = self.board.create(title="Existing running outcome", initial_status="running")
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.block_task(conn, task.id, reason="initial_status", kind="needs_input"))
        self.bridge.track(scenarios.ISSUE, task.id, requester_session=scenarios.SESSION)
        self.bridge.pump_kanban()
        self.assertTrue(any(content["type"] == "elicitation" for content in self.pending_contents()))
        self.assertEqual(self.board.get(task.id).status, "blocked")

    def test_pure_upstream_controls_start_and_stop_an_assignment(self):
        """With only upstream's control keywords (no fork event guards), work starts instead of parking."""
        kb, fork_only = self.board.kb, {"expected_event_id", "request_id", "count_recurrence", "source",
                                         "notify_target", "transient_hold"}
        def upstream(name):
            original = getattr(kb, name)
            def call(conn, *args, **kwargs):
                self.assertFalse(fork_only & set(kwargs), (name, kwargs))
                return original(conn, *args, **kwargs)
            return patch.object(kb, name, call)
        stamp = time.time()
        with upstream("create_task"), upstream("block_task"), upstream("unblock_task"):
            self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
            task_id = self.store.get(scenarios.ISSUE)["task_id"]
            self.assertEqual(self.board.get(task_id).status, "ready")
            self.assertEqual(self.board.get(task_id).idempotency_key, f"linear:{scenarios.ISSUE}")
            self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
            self.assertEqual(len(self.fixture.tasks()), 1)
            self.assertTrue(self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 0.01)))
            self.assertEqual(self.board.get(task_id).status, "blocked")
            self.bridge.tick()
        self.assertEqual(self.board.get(task_id).status, "blocked")

    def test_delayed_preparation_event_does_not_replace_actual_running_progress(self):
        task_id = self.prepared_chat_task()
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.unblock_task(conn, task_id))
            self.assertIsNotNone(scenarios.kb.claim_task(conn, task_id, claimer="current-worker"))
        self.bridge.pump_kanban()
        self.assertFalse(any(content["type"] == "elicitation" or "prepared" in content.get("body", "")
                             for content in self.pending_contents()))
        self.assertEqual(self.board.get(task_id).status, "running")

    def test_assignment_reaches_native_ready_without_manual_activation(self):
        task_id = self.assign()
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.bridge.handle_webhook(self.fixture.event())
        self.assertEqual(len(self.fixture.tasks()), 1)
        # HF-889: created unassigned (no blocked event, no "Task blocked" toast), then assigned.
        self.assertEqual([event.kind for event in self.board.history(task_id, 0)], ["created", "assigned"])
        self.assertEqual(self.board.get(task_id).assignee, "default")

    def test_assignment_creation_preserves_outcome_snapshot_through_native_completion(self):
        import copy
        task_id = self.assign()
        before = self.board.get(task_id)
        self.assertEqual(before.status, "ready")
        binding = copy.deepcopy(self.store.native_binding(scenarios.ISSUE))
        self.assertEqual(binding["completion_scope"]["mode"], "outcome")
        self.assertFalse(any(event.kind == "specified" for event in self.board.history(task_id, 0)))
        self.assertEqual([event.kind for event in self.board.history(task_id, 0)], ["created", "assigned"])
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.complete_task(conn, task_id,
                result="Verified the assigned outcome and retained the final deliverable."))
        after = self.board.get(task_id)
        self.assertEqual((after.title, after.body, after.completion_contract),
                         (before.title, before.body, before.completion_contract))
        self.bridge.pump_kanban()
        self.assertEqual(self.store.native_binding(scenarios.ISSUE), binding)
        self.assertTrue(any(row["kind"] == "status" and row["payload"].get("state") == "done"
                            for row in self.store.pending()))
        self.assertEqual(len(self.fixture.tasks()), 1)

    def test_stop_during_creation_is_never_undone(self):
        create = self.board.create
        def stopped(**fields):
            task = create(**fields)
            with self.board.conn() as conn:
                self.assertTrue(scenarios.kb.block_task(conn, task.id, reason="operator Stop", kind="needs_input"))
            return task
        with patch.object(self.board, "create", side_effect=stopped):
            task_id = self.assign()
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertFalse(any(event.kind == "unblocked" for event in self.board.history(task_id, 0)))

    def test_linear_stop_recorded_while_the_task_is_created_wins(self):
        stopper, create, stamp = self.fixture.make_bridge(), self.board.create, time.time()
        def stopped_meanwhile(**fields):
            # Another service instance takes the Stop before this binding commits: it is recorded unbound.
            stopper.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 0.01))
            return create(**fields)
        with patch.object(self.board, "create", side_effect=stopped_meanwhile):
            self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.fixture.make_bridge().recover()
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertEqual(len(self.fixture.tasks()), 1)

    def test_crash_after_binding_leaves_one_ready_task(self):
        with patch.object(self.board, "subscribe", side_effect=ConnectionError("crash after binding")):
            with self.assertRaises(ConnectionError):
                self.bridge.handle_webhook(self.fixture.event())
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        self.assertEqual(self.board.get(task_id).status, "ready")
        restarted = self.fixture.make_bridge()
        restarted.recover()
        restarted.handle_webhook(self.fixture.event())
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.assertEqual(len(self.fixture.tasks()), 1)

    def lost_creation_reply(self):
        create = self.board.create
        def lost(**fields):
            create(**fields)
            raise ConnectionError("lost native creation reply")
        with patch.object(self.board, "create", side_effect=lost):
            with self.assertRaises(ConnectionError):
                self.bridge.handle_webhook(self.fixture.event())
        (task_id,) = [row["id"] for row in self.fixture.tasks()]
        self.assertIsNone(self.store.get(scenarios.ISSUE))
        # Unbound work is never runnable: unassigned, nothing dispatches it until a retry binds it.
        self.assertEqual((self.board.get(task_id).status, self.board.get(task_id).assignee), ("ready", None))
        from hermes_cli.kanban_db_dispatch import dispatch_once
        with self.board.conn() as conn:  # the dispatcher never starts an unassigned card
            result = dispatch_once(conn, dry_run=True)
        self.assertIn(task_id, result.skipped_unassigned)
        self.assertFalse([spawn for spawn in result.spawned if spawn[0] == task_id])
        return task_id

    def test_lost_creation_reply_is_reconciled_by_its_key_without_a_second_task(self):
        task_id = self.lost_creation_reply()
        self.fixture.make_bridge().handle_webhook(self.fixture.event())  # the provider redelivers
        self.assertEqual(self.store.get(scenarios.ISSUE)["task_id"], task_id)
        self.assertEqual([event.kind for event in self.board.history(task_id, 0)], ["created", "assigned"])
        self.assertEqual(len(self.fixture.tasks()), 1)

    def test_newer_stop_after_lost_creation_reply_is_never_undone(self):
        task_id = self.lost_creation_reply()
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.block_task(conn, task_id, reason="newer Stop", kind="needs_input"))
        self.fixture.make_bridge().handle_webhook(self.fixture.event())
        self.fixture.make_bridge().recover()
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertEqual(sum(event.kind == "unblocked" for event in self.board.history(task_id, 0)), 0)

    def initial_block(self, task_id):
        events = self.board.history(task_id, 0)
        self.assertEqual([event.kind for event in events[:2]], ["created", "blocked"])
        return events[1].payload or {}

    def test_bridge_parked_creation_is_a_board_owned_hold_and_a_human_block_is_not(self):
        # The bridge parks a card plainly until it is bound; the reason it checks is core's initial_status.
        bridge_task = self.board.create(title="Parked until bound", initial_status="blocked")
        expected = {"reason": "initial_status", "status": "blocked", "actor": "user"}
        self.assertEqual(self.initial_block(bridge_task.id), expected)
        with self.board.conn() as conn:
            human = scenarios.kb.create_task(conn, title="Human parked", assignee="default", initial_status="blocked")
        self.assertNotIn("source", self.initial_block(human))
        ready = self.board.create(title="Runnable at once")
        self.assertNotIn("blocked", [event.kind for event in self.board.history(ready.id, 0)])

    def test_linking_existing_parked_task_does_not_activate_it_on_upgrade(self):
        task = self.board.create(title="Previously parked", initial_status="blocked")
        self.bridge.track(scenarios.ISSUE, task.id)
        self.bridge.recover()
        self.assertEqual(self.board.get(task.id).status, "blocked")

    def test_status_exposes_verified_local_executor_for_chat_origin_creation(self):
        status = self.bridge.native_status(scenarios.ISSUE)
        self.assertFalse(status["linked"])
        self.assertEqual(status["local"], {"profile": "default", "board": "default"})

    def test_current_linear_stop_stops_initial_queued_work_in_same_second(self):
        stamp = time.time()
        event = self.fixture.event(stamp=stamp)
        self.bridge.handle_webhook(event)
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 0.001))
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.fixture.make_bridge().recover()
        self.assertEqual(self.board.get(task_id).status, "blocked")

    def test_delayed_linear_stop_cannot_override_a_later_native_resume(self):
        stamp = time.time()
        self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.block_task(conn, task_id, reason="native Stop", kind="needs_input"))
            self.assertTrue(scenarios.kb.unblock_task(conn, task_id))
        self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 0.001))
        self.assertEqual(self.board.get(task_id).status, "ready")

    def test_no_row_stop_is_carried_into_a_concurrently_committed_native_binding(self):
        stopper = self.fixture.make_bridge()
        saw_none, continue_stop, stop_done = threading.Event(), threading.Event(), threading.Event()
        get, subscribe = stopper.store.get, self.board.subscribe
        def snapshot(issue_id):
            row = get(issue_id)
            if threading.current_thread().name.startswith("stop") and not saw_none.is_set():
                self.assertIsNone(row)
                saw_none.set()
                self.assertTrue(continue_stop.wait(5))
            return row
        def after_stop(*args, **kwargs):  # the binding has committed; the Stop now reads it
            continue_stop.set()
            self.assertTrue(stop_done.wait(5))
            return subscribe(*args, **kwargs)
        stamp = time.time()
        def stop():
            try:
                stopper.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 0.01))
            finally:
                stop_done.set()
        with patch.object(stopper.store, "get", side_effect=snapshot), patch.object(self.board, "subscribe", side_effect=after_stop):
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stop") as pool:
                request = pool.submit(stop)
                self.assertTrue(saw_none.wait(5))
                self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
                request.result(5)
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        self.fixture.make_bridge().recover()
        self.assertEqual(self.board.get(task_id).status, "blocked")
        with self.board.conn() as conn:
            self.assertIsNone(scenarios.kb.claim_task(conn, task_id, claimer="must-not-start"))

    def test_unavailable_binding_does_not_abort_other_recovery_or_reporting(self):
        from hermes_cli.kanban_db_boards import create_board, remove_board
        create_board("project")
        board = self.board.for_board("project")
        bridge = scenarios.Bridge(self.store, self.fixture.authority.api(scope=None), board, profile="default")
        bridge.handle_webhook(self.fixture.event())
        remove_board("project")
        restarted = self.fixture.make_bridge()
        with patch.object(restarted, "pump_kanban", wraps=restarted.pump_kanban) as pump:
            restarted.recover()
            self.assertEqual(pump.call_count, 1)

    def test_lost_creation_reply_still_accepts_current_same_second_stop(self):
        now = int(time.time()) + 0.1
        create = self.board.create
        def lost(**fields):
            create(**fields)
            raise ConnectionError("lost successful native response")
        with patch("time.time", return_value=now), patch.object(self.board, "create", side_effect=lost):
            with self.assertRaises(ConnectionError):
                self.bridge.handle_webhook(self.fixture.event(stamp=now))
        (task_id,) = [row["id"] for row in self.fixture.tasks()]
        with patch("time.time", return_value=now):
            self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=now + 0.1))  # still unbound
            self.fixture.make_bridge().handle_webhook(self.fixture.event(stamp=now))  # the redelivery is refused
        # HF-917 P3: the Stop is newer than the request, so the redelivered request is answered "not
        # started" and binds nothing. The card its first attempt made stays parked (unassigned, so
        # nothing dispatches it) until a later delegation creates by the same key and binds it.
        self.assertIsNone(self.store.get(scenarios.ISSUE))
        self.assertIn((self.board.get(task_id).status, self.board.get(task_id).assignee),
                      (("ready", None), ("blocked", "default")))
        from hermes_cli.kanban_db_dispatch import dispatch_once
        with self.board.conn() as conn:
            result = dispatch_once(conn, dry_run=True)
        self.assertFalse([spawn for spawn in result.spawned if spawn[0] == task_id])

    def test_same_second_linear_followup_reaches_existing_native_run(self):
        now = int(time.time()) + 0.1
        with patch("time.time", return_value=now):
            self.bridge.handle_webhook(self.fixture.event(stamp=now))
            task_id = self.store.get(scenarios.ISSUE)["task_id"]
            with self.board.conn() as conn:
                native = scenarios.kb.claim_task(conn, task_id, claimer="native-test-worker")
            self.bridge.handle_webhook(self.fixture.event("prompted", body="use the v2 endpoint", stamp=now + 0.1))
        self.assertEqual([comment.body for comment in self.fixture.comments(task_id)], ["use the v2 endpoint"])
        self.assertEqual(self.board.get(task_id).current_run_id, native.current_run_id)

    def test_restart_recovers_creation_receipt_lost_after_binding(self):
        settle = self.store.native_intent_settle
        def lost(key, updates):
            if key == f"create:{scenarios.ISSUE}" and updates.get("state") == "applied":
                raise ConnectionError("crash after binding before creation receipt")
            return settle(key, updates)
        with patch.object(self.bridge.store, "native_intent_settle", side_effect=lost):
            with self.assertRaises(ConnectionError):
                self.bridge.handle_webhook(self.fixture.event())
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        self.fixture.make_bridge().recover()
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.assertEqual(len(self.fixture.tasks()), 1)

    def test_transient_failure_carrying_a_recorded_stop_retries_in_existing_service_loop(self):
        stamp = time.time()
        self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        self.store.record_unbound_stop(scenarios.ISSUE, (stamp + 0.01) * 1000, session_id=scenarios.SESSION,
                                       activity_id=scenarios.ACTIVITY, actor=scenarios.USER)
        restarted = self.fixture.make_bridge()
        with patch.object(restarted, "_pending_assignment_stop", side_effect=scenarios.LinearError("temporary read outage")):
            restarted.recover()
        self.assertEqual(self.board.get(task_id).status, "ready")
        restarted.tick()
        self.assertEqual(self.board.get(task_id).status, "blocked")

    def test_lost_stop_response_cannot_cancel_a_later_native_resume_on_retry(self):
        stamp = time.time()
        self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        event = self.fixture.event("prompted", signal="stop", stamp=stamp + 0.01)
        stop = self.board.stop
        def lost(*args, **kwargs):
            self.assertTrue(stop(*args, **kwargs))
            raise ConnectionError("lost Stop response")
        with patch.object(self.board, "stop", side_effect=lost):
            with self.assertRaises(ConnectionError):
                self.bridge.handle_webhook(event)
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.unblock_task(conn, task_id))
        self.fixture.make_bridge().handle_webhook(event)
        self.assertEqual(self.board.get(task_id).status, "ready")

    def test_recorded_no_row_stop_survives_handler_crash_before_native_control(self):
        stamp = time.time()
        self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        stopper = self.fixture.make_bridge()
        get = stopper.store.get
        reads = []
        def stale(issue_id):
            reads.append(issue_id)
            return None if len(reads) == 1 else get(issue_id)
        with patch.object(stopper.store, "get", side_effect=stale):
            with patch.object(stopper, "_pending_assignment_stop", side_effect=ConnectionError("handler crash")):
                with self.assertRaises(ConnectionError):
                    stopper.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 0.01))
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.fixture.make_bridge().recover()
        self.assertEqual(self.board.get(task_id).status, "blocked")

    def test_changed_creation_is_reported_once_without_restart_notice_spam(self):
        create = self.board.create
        def stopped(**fields):
            task = create(**fields)
            with self.board.conn() as conn:
                self.assertTrue(scenarios.kb.block_task(conn, task.id, reason="operator Stop", kind="needs_input"))
            return task
        with patch.object(self.board, "create", side_effect=stopped):
            self.assign()
        def notices():
            return [row for row in self.store.pending() if
                    (row["payload"].get("content") or {}).get("body", "").startswith("The task changed right after it was created")]
        before = len(notices())
        self.fixture.make_bridge().recover()
        self.fixture.make_bridge().recover()
        self.assertEqual(len(notices()), before)

    # -- Linear Stop reaches the actual work and stays effective --------------

    def claimed_assignment(self, stamp):
        with patch("time.time", return_value=stamp + 0.5):
            self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        with patch("time.time", return_value=stamp + 2), self.board.conn() as conn:
            # An earlier human pause/resume, so no initial-admission inference
            # applies: only real event ordering decides the later Stop.
            self.assertTrue(scenarios.kb.block_task(conn, task_id, reason="earlier pause"))
            self.assertTrue(scenarios.kb.unblock_task(conn, task_id))
        with self.board.conn() as conn:
            # The dispatcher picks the work up after the human clicked Stop
            # (stamp + 5) but before the Stop webhook was processed.
            self.assertIsNotNone(scenarios.kb.claim_task(conn, task_id, claimer="native-test-worker"))
        return task_id

    def test_dispatcher_pickup_after_linear_stop_click_does_not_override_it(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        self.assertTrue(any(event.kind == "claimed" and event.created_at > stamp + 5
                            for event in self.board.history(task_id, 0)))
        self.assertTrue(self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 5)))
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.fixture.make_bridge().recover()
        self.assertEqual(self.board.get(task_id).status, "blocked")

    def test_explicit_resume_after_linear_stop_click_still_supersedes_it(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.block_task(conn, task_id, reason="native Stop", kind="needs_input"))
            self.assertTrue(scenarios.kb.unblock_task(conn, task_id))
        self.assertTrue(self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 5)))
        self.assertEqual(self.board.get(task_id).status, "ready")

    def test_transient_error_on_first_linear_stop_attempt_is_retried(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        event = self.fixture.event("prompted", signal="stop", stamp=stamp + 5)
        with patch.object(self.board, "stop", side_effect=scenarios.LinearError("temporary native outage")):
            self.assertFalse(self.bridge.handle_webhook(event))
        self.assertEqual(self.board.get(task_id).status, "running")
        # Provider redelivery (or a restart) retries the same Stop and applies it.
        self.assertTrue(self.fixture.make_bridge().handle_webhook(event))
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertTrue(self.fixture.make_bridge().handle_webhook(event))
        self.assertEqual(sum(event.kind == "blocked" for event in self.board.history(task_id, 0)), 2)  # pause, Stop (no creation park)

    def test_unverified_stop_recorded_by_input_seam_is_retried(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        binding = self.store.native_binding(scenarios.ISSUE)
        # Exactly what intake.verified_stop records when the first
        # attempt failed before the bridge prepared its own Stop request.
        key = f"stop:{scenarios.ISSUE}:{scenarios.ACTIVITY}"
        self.store.native_intent_prepare(key, {"kind": "stop", "issue_id": scenarios.ISSUE,
            "task_id": binding["task_id"], "profile": binding["profile"], "board": binding["board"],
            "stamp": (stamp + 5) * 1000, "control": "native-event-guard-v1",
            "expected_event_id": None, "run_id": None})
        self.store.native_intent_settle(key, {"state": "reconcile", "reason": "Native task Stop was not verified"})
        self.assertTrue(self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 5)))
        self.assertEqual(self.board.get(task_id).status, "blocked")

    def started_tasks(self, task_id):
        with self.board.conn() as conn:
            child = scenarios.kb.create_task(conn, title="child", assignee="default", creator_task_id=task_id)
            grandchild = scenarios.kb.create_task(conn, title="grandchild", assignee="default", creator_task_id=child)
            finished = scenarios.kb.create_task(conn, title="finished", assignee="default", creator_task_id=task_id)
            self.assertTrue(scenarios.kb.complete_task(conn, finished, result="done"))
            unrelated = scenarios.kb.create_task(conn, title="unrelated", assignee="default")
            self.assertIsNotNone(scenarios.kb.claim_task(conn, child, claimer="native-test-worker"))
        return child, grandchild, finished, unrelated

    def test_linear_stop_reaches_tasks_the_stopped_worker_started(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        child, grandchild, finished, unrelated = self.started_tasks(task_id)
        self.assertTrue(self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 5)))
        status = lambda tid: self.board.get(tid).status
        self.assertEqual([status(task_id), status(child), status(grandchild)], ["blocked"] * 3)
        self.assertEqual(status(finished), "done")
        self.assertEqual(status(unrelated), "ready")
        # A human resuming one started task is final; redelivery never re-stops it.
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.unblock_task(conn, grandchild))
        self.assertTrue(self.fixture.make_bridge().handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 5)))
        self.assertEqual(status(grandchild), "ready")

    def test_started_tasks_are_stopped_on_retry_after_partial_stop(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        child, grandchild, _, _ = self.started_tasks(task_id)
        event = self.fixture.event("prompted", signal="stop", stamp=stamp + 5)
        with patch.object(self.board, "stop_started", side_effect=ConnectionError("crash after parent Stop")):
            with self.assertRaises(ConnectionError):
                self.bridge.handle_webhook(event)
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertEqual(self.board.get(child).status, "running")
        self.assertTrue(self.fixture.make_bridge().handle_webhook(event))
        self.assertEqual([self.board.get(tid).status for tid in (task_id, child, grandchild)], ["blocked"] * 3)


    def stock_block(self):
        """Upstream's ``block_task``: it takes running and ready work only (and a blocked card in place)."""
        block = scenarios.kb.block_task

        def stock(conn, task_id, **kwargs):
            task = scenarios.kb.get_task(conn, task_id)
            if task and task.status in ("todo", "scheduled", "review"):
                return False
            return block(conn, task_id, **kwargs)
        return patch.object(scenarios.kb, "block_task", side_effect=stock)

    def queued_tasks(self, task_id):
        """Tasks the stopped one started that are not running yet, in every state work can queue in."""
        kb = scenarios.kb
        with self.board.conn() as conn:
            gate = kb.create_task(conn, title="someone else's task", assignee="default")
            def started(title, **kwargs):
                return kb.create_task(conn, title=title, assignee="default", creator_task_id=task_id, **kwargs)
            queued = {"ready": started("ready"), "todo": started("todo", parents=(gate,)),
                      "scheduled": started("scheduled"), "timed": started("timed"),
                      "waiting": started("waiting"), "review": started("review")}
            self.assertTrue(kb.schedule_task(conn, queued["scheduled"], reason="later"))
            self.assertTrue(kb.schedule_task(conn, queued["timed"], reason="later", until="2999-01-01T00:00:00Z"))
            self.assertTrue(kb.schedule_task(conn, queued["waiting"], reason="later", until="2999-01-01T00:00:00Z"))
            kb.link_tasks(conn, gate, queued["waiting"])
            self.assertTrue(kb.request_review(conn, queued["review"], summary="check it", reviewer="default"))
        return gate, queued

    def test_linear_stop_reaches_queued_started_tasks_with_stock_block(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        gate, queued = self.queued_tasks(task_id)
        event = self.fixture.event("prompted", signal="stop", stamp=stamp + 5)
        status = lambda name: self.board.get(queued[name]).status
        with self.stock_block():
            self.assertTrue(self.bridge.handle_webhook(event))
        self.assertEqual({name: status(name) for name in queued},
                         {"ready": "blocked", "todo": "scheduled", "scheduled": "blocked",
                          "timed": "blocked", "waiting": "scheduled", "review": "blocked"})
        self.assertIn("Also stopped 6 task(s)", self.pending_contents()[-1]["body"])
        # Nothing the board does by itself lets any of them run.
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.complete_task(conn, gate, result="done"))
            scenarios.kb.recompute_ready(conn)
        self.assertNotIn("ready", {status(name) for name in queued})
        # An unblock resumes each, a review back into review, and redelivery never re-stops it.
        with self.board.conn() as conn:
            for name in queued:
                self.assertTrue(scenarios.kb.unblock_task(conn, queued[name]), name)
        with self.stock_block():
            self.assertTrue(self.fixture.make_bridge().handle_webhook(event))
        self.assertEqual({name: status(name) for name in queued},
                         {name: "review" if name == "review" else "ready" for name in queued})

    def test_linear_stop_names_a_started_task_it_could_not_stop_and_retries(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        gate, queued = self.queued_tasks(task_id)
        event = self.fixture.event("prompted", signal="stop", stamp=stamp + 5)
        with self.stock_block(), patch.object(scenarios.kb, "schedule_task", return_value=False):
            self.assertFalse(self.bridge.handle_webhook(event))
        body = self.pending_contents()[-1]["body"]
        self.assertIn(f"Not stopped yet: \u201ctodo\u201d ({queued['todo']})", body)
        self.assertEqual(self.board.get(queued["todo"]).status, "todo")
        with self.stock_block():
            self.assertTrue(self.fixture.make_bridge().handle_webhook(event))
        self.assertEqual(self.board.get(queued["todo"]).status, "scheduled")
        self.assertNotIn("Not stopped yet", self.pending_contents()[-1]["body"])

    PARKED = {"ready": "blocked", "todo": "scheduled", "scheduled": "blocked",
              "timed": "blocked", "waiting": "scheduled", "review": "blocked"}

    def test_linear_stop_sweeps_started_tasks_when_the_stopped_task_completed_after_the_click(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        _, queued = self.queued_tasks(task_id)
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.complete_task(conn, task_id, result="done"))
        with self.stock_block():
            self.assertTrue(self.bridge.handle_webhook(self.fixture.event("prompted", signal="stop", stamp=stamp + 5)))
        self.assertEqual({name: self.board.get(tid).status for name, tid in queued.items()}, self.PARKED)
        self.assertIn("Also stopped 6 task(s)", self.pending_contents()[-1]["body"])

    def check_stop_on_a_waiting_task(self, task_id, stamp, status, words, finish):
        """The task itself can't be stopped yet; what it started is, and the retry reports it once it can."""
        _, queued = self.queued_tasks(task_id)
        event = self.fixture.event("prompted", signal="stop", stamp=stamp + 5)
        with self.stock_block():
            self.assertFalse(self.bridge.handle_webhook(event))
        self.assertEqual(self.board.get(task_id).status, status)
        self.assertEqual({name: self.board.get(tid).status for name, tid in queued.items()}, self.PARKED)
        body = self.pending_contents()[-1]["body"]
        self.assertIn(f"Not stopped yet: this work is {words}", body)
        self.assertIn("Also stopped 6 task(s)", body)
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.complete_task(conn, finish, result="done"))
        with self.stock_block():
            self.assertTrue(self.fixture.make_bridge().handle_webhook(event))
        body = self.pending_contents()[-1]["body"]
        self.assertIn("Also stopped 6 task(s)", body)
        self.assertNotIn("Not stopped yet", body)
        self.assertIn(self.board.get(task_id).status, ("blocked", "done"))

    def test_linear_stop_on_a_task_in_review_stops_what_it_started(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.request_review(conn, task_id, summary="check it", reviewer="default"))
        self.check_stop_on_a_waiting_task(task_id, stamp, "review", "waiting for review", finish=task_id)

    def test_linear_stop_on_a_todo_task_stops_what_it_started(self):
        stamp = int(time.time()) - 20 + 0.1
        with patch("time.time", return_value=stamp + 0.5):
            self.bridge.handle_webhook(self.fixture.event(stamp=stamp))
        task_id = self.store.get(scenarios.ISSUE)["task_id"]
        with self.board.conn() as conn:
            gate = scenarios.kb.create_task(conn, title="a dependency", assignee="default")
            self.assertTrue(scenarios.kb.link_tasks(conn, gate, task_id))
        self.check_stop_on_a_waiting_task(task_id, stamp, "todo", "waiting for another task", finish=gate)

    def stop_on_a_timed_task(self):
        """The stopped task is itself in a worker's timed wait."""
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        gate, queued = self.queued_tasks(task_id)
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.schedule_task(conn, task_id, reason="later", until="2999-01-01T00:00:00Z"))
        return task_id, gate, queued, self.fixture.event("prompted", signal="stop", stamp=stamp + 5)

    def assert_timed_task_stopped(self, task_id, queued, status):
        """No timer can start it any more, and what it started is stopped."""
        from hermes_cli.kanban_db_schedule import wake_due_scheduled
        with self.board.conn() as conn, scenarios.kb.write_txn(conn):
            wake_due_scheduled(conn, 40_000_000_000)
        self.assertEqual(self.board.get(task_id).status, status)
        self.assertEqual({name: self.board.get(tid).status for name, tid in queued.items()}, self.PARKED)
        body = self.pending_contents()[-1]["body"]
        self.assertIn("Also stopped 6 task(s)", body)
        self.assertNotIn("Not stopped yet", body)

    def test_linear_stop_removes_the_timer_of_a_scheduled_task(self):
        task_id, _, queued, event = self.stop_on_a_timed_task()
        with self.stock_block():
            self.assertTrue(self.bridge.handle_webhook(event))
        self.assert_timed_task_stopped(task_id, queued, "blocked")

    def check_interrupted_timed_stop(self, died_after_unblock):
        kanban = type(self.bridge.kanban)
        unblock = kanban.unblock

        def die(adapter, conn, tid):
            if died_after_unblock:
                unblock(adapter, conn, tid)
            raise RuntimeError("process died")
        task_id, _, queued, event = self.stop_on_a_timed_task()
        with self.stock_block(), patch.object(kanban, "unblock", die), contextlib.suppress(RuntimeError):
            self.assertFalse(self.bridge.handle_webhook(event))
        self.assertEqual(self.board.get(task_id).status, "ready" if died_after_unblock else "scheduled")
        with self.stock_block():
            self.assertTrue(self.fixture.make_bridge().handle_webhook(event))
        self.assert_timed_task_stopped(task_id, queued, "blocked")

    def test_linear_stop_interrupted_before_lifting_a_timer_is_finished_on_retry(self):
        self.check_interrupted_timed_stop(died_after_unblock=False)

    def test_linear_stop_interrupted_after_lifting_a_timer_is_finished_on_retry(self):
        self.check_interrupted_timed_stop(died_after_unblock=True)

    def test_linear_stop_on_a_scheduled_task_with_an_unfinished_parent(self):
        task_id, gate, queued, event = self.stop_on_a_timed_task()
        with self.board.conn() as conn:
            scenarios.kb.link_tasks(conn, gate, task_id)
        with self.stock_block():
            self.assertTrue(self.bridge.handle_webhook(event))
        self.assert_timed_task_stopped(task_id, queued, "scheduled")

    def test_pending_stop_leaves_started_tasks_alone_once_the_stopped_task_resumed(self):
        stamp = int(time.time()) - 20 + 0.1
        task_id = self.claimed_assignment(stamp)
        _, queued = self.queued_tasks(task_id)
        event = self.fixture.event("prompted", signal="stop", stamp=stamp + 5)
        with self.stock_block(), patch.object(scenarios.kb, "schedule_task", return_value=False):
            self.assertFalse(self.bridge.handle_webhook(event))
        with self.board.conn() as conn:
            self.assertTrue(scenarios.kb.unblock_task(conn, task_id))
        with self.stock_block():
            self.fixture.make_bridge().handle_webhook(event)
        self.assertEqual(self.board.get(queued["todo"]).status, "todo")

if __name__ == "__main__":
    unittest.main()
