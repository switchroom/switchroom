"""A person can find a delegated issue's Agent Session from the issue, and see what the worker is doing in it."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_linear_delegation_entry_scenarios as entry_scenarios
from test_linear_delegation_entry_scenarios import CORE, ISSUE
from hermes_fleet_linear_plugin import diag, presence
from hermes_fleet_linear_plugin.api import LinearError, RateLimited
from hermes_fleet_linear_plugin.bridge import Bridge, NOTE_RESUMED, NOTE_STOPPED, RESTARTED_NOTICE
from hermes_fleet_linear_plugin.store import Store
from linear_fake_api import drop_row

if CORE is None:
    from hermes_cli import kanban_db as kb


SLUG = "0123abcd4567e"  # Linear's short id for a session, beside its id in every signed event


def page(session_id):
    return f"https://linear.app/example/agent-session/{session_id}"


def signed_session(session_id, **fields):
    """The session as Linear signs it since 16 December (made-up values): an address, a short id, no thread."""
    return {"id": session_id, "slugId": SLUG, "url": page(session_id), "commentId": None, "sourceCommentId": None,
            "status": "pending", "startedAt": None, "endedAt": None, "summary": None, "plan": None, "externalUrls": [],
            "appUserId": "viewer-1", "organizationId": "org-1", "issueId": ISSUE, **fields}


@unittest.skipIf(CORE is not None, f"native upstream source unavailable ({CORE})")
class VisibleSession(entry_scenarios.DelegationEntryScenarios):
    # The scenarios these fixtures come from run in their own modules.
    for _name in [name for base in entry_scenarios.DelegationEntryScenarios.__mro__ for name in vars(base) if name.startswith("test_")]:
        locals()[_name] = None

    def threadless(self, session_id="session-1", **fields):
        """What Linear sends since 16 December: the session's address and no thread."""
        event = self.session_event(session_id, **fields)
        event["agentSession"] = {**signed_session(session_id), **event["agentSession"]}
        return event

    def on_issue(self):
        self.bridge.flush()
        presence.deliver(self.bridge)  # what tick() does after the ordered writes
        return [c["body"] for c in self.authority.comment_records.values() if c["issue"]["id"] == ISSUE]

    def links(self):
        return [body for body in self.on_issue() if "/agent-session/" in body]

    def event(self, task_id, kind, payload):
        with self.board.conn() as conn, kb.write_txn(conn):
            kb._append_event(conn, task_id, kind, payload)
        self.reconcile()

    async def started(self, **fields):
        await self.ingest(self.threadless(**fields))
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
        self.reconcile()
        return task_id

    def block(self, task_id, reason):
        with self.board.conn() as conn:
            kb.block_task(conn, task_id, reason=reason, kind="needs_input")
        self.reconcile()

    def steps(self, session_id="session-1"):
        self.bridge.flush()
        return [(r["content"]["action"], r["content"]["parameter"], bool(r.get("ephemeral")))
                for r in self.authority.activity_records
                if r["agentSessionId"] == session_id and r["content"]["type"] == "action"]

    # -- the link on the issue ---------------------------------------------
    async def test_a_threadless_session_gets_one_link_through_retry_restart_and_redelivery(self):
        event = self.threadless()
        await self.ingest(event)
        self.assertEqual(self.links(), [presence.link_note(page("session-1"))])
        await self.ingest(event)
        self.bridge = Bridge(Store(self.bridge.store.path), self.authority.api(scope=None), self.board, profile="default")
        self.bridge.profile_home, self.bridge.native_ingress = self.home, None
        await self.ingest(event)
        self.finish(self.assert_one_owner())
        await self.ingest(event)
        self.assertEqual(len(self.links()), 1)

    async def test_linears_own_thread_replaces_the_link(self):
        event = self.threadless()
        event["agentSession"]["commentId"] = "root-1"
        await self.ingest(event)
        self.assertEqual(self.links(), [])
        self.block(self.assert_one_owner(), "Which colour should the banner be?")
        self.assertFalse([body for body in self.on_issue() if "Which colour" in body])

    async def test_a_refused_person_gets_no_link(self):
        self.authority.sessions.clear()
        await self.ingest(self.threadless(creator="stranger"))
        self.assertEqual((self.tasks(), self.links()), ([], []))

    async def test_a_second_session_on_live_work_gets_no_link(self):
        await self.started()
        await self.ingest(self.threadless("session-2"))
        self.assertEqual(self.links(), [presence.link_note(page("session-1"))])

    # -- delivery: nothing waits for these comments, and none is posted late --------------------
    def failing_comments(self, answer=None, land=False):
        """Linear answers 503 to every comment; with ``land`` it had already kept the comment."""
        real = self.authority.transport

        def transport(url, body, headers):
            if b"commentCreate" not in body:
                return real(url, body, headers)
            self.tried.append(json.loads(body)["variables"]["input"]["body"])
            if land:
                real(url, body, headers)
            return answer or (503, {}, b'{"errors": [{"message": "unavailable"}]}')
        self.tried = []
        return patch.object(self.bridge.api, "transport", transport)

    def failing_once(self, words, *, land=False):
        """Linear's answer to the first write with these words is lost; with ``land`` it had already kept it."""
        real, lost = self.authority.transport, []

        def transport(url, body, headers):
            if lost or b"mutation" not in body or words.encode() not in body:
                return real(url, body, headers)
            lost.append(words)
            if land:
                real(url, body, headers)
            raise TimeoutError("timed out")
        return patch.object(self.bridge.api, "transport", transport)

    def shown(self):
        """What the session shows: Linear keeps one activity per id."""
        self.bridge.flush()
        kept = {record["id"]: record["content"] for record in self.authority.activity_records}
        return [(content["type"], content.get("body") or content.get("action")) for content in kept.values()]

    async def test_a_question_whose_answer_from_linear_was_lost_is_shown_once_and_the_work_still_closes(self):
        for land in (False, True):
            with self.subTest(land=land):
                await self.asyncSetUp()
                task_id = await self.started()
                with self.failing_once("Which colour?", land=land):
                    self.block(task_id, "Which colour?")
                self.later(61)
                self.assertEqual([kind for kind, body in self.shown() if "Which colour?" in body], ["elicitation"])
                await self.ingest(self.prompt("session-1", "answer-1", "Blue."))
                self.finish(task_id)
                self.assertEqual((self.shown()[-1][0], self.bridge.store.pending()), ("response", []))

    async def test_a_lost_question_is_not_asked_late_once_the_work_has_moved_on(self):
        task_id = await self.started()
        with self.failing_once("Which colour?"):
            self.block(task_id, "Which colour?")
        with self.board.conn() as conn:
            self.assertTrue(kb.unblock_task(conn, task_id))
        self.later(61)
        self.reconcile()
        self.assertFalse([body for _, body in self.shown() if "Which colour?" in body])
        self.finish(task_id)
        self.assertEqual((self.shown()[-1][0], self.bridge.store.pending()), ("response", []))

    async def test_a_late_question_is_not_asked_after_a_stop_a_close_or_a_handover(self):
        """The person's word is the last one in the session: no "reply here and the agent continues" below it."""
        def stop():
            self.stop("session-1", "stop-1")

        def close():
            self.authority.issues[ISSUE]["state"] = {"id": "canceled", "name": "Canceled", "type": "canceled"}

        def hand_over():
            self.authority.issues[ISSUE]["delegate"] = {"id": "another-agent"}
        for between, sent in ((stop, "lost"), (stop, "landed"), (stop, "not yet"), (close, "lost"), (hand_over, "lost")):
            with self.subTest(between=between.__name__, sent=sent):
                await self.asyncSetUp()
                task_id = await self.started()
                if sent == "not yet":  # its first send still waits for something else
                    with self.board.conn() as conn:
                        kb.block_task(conn, task_id, reason="Which colour?", kind="needs_input")
                    self.bridge.pump_kanban()
                    [question] = [row for row in self.bridge.store.pending() if row["kind"] == "activity"]
                    self.bridge.store.defer_guarded(question["id"], self.bridge.clock())
                else:
                    with self.failing_once("Which colour?", land=sent == "landed"):
                        self.block(task_id, "Which colour?")
                between()
                before = self.shown()
                self.later(61)
                self.reconcile()
                self.assertEqual((self.shown(), self.bridge.store.pending()), (before, []))
                self.assertEqual(before[-1][1].startswith("Stopped."), between is stop)
                self.assertEqual(self.board.get(task_id).status, "blocked")

    async def test_a_question_linear_refuses_does_not_hold_back_the_closing_reply(self):
        real = self.authority.transport

        def refused(url, body, headers):
            if b"agentActivityCreate" in body and b"Which colour?" in body:
                return 200, {}, b'{"errors": [{"message": "Invalid input", "extensions": {"code": "INVALID_INPUT"}}]}'
            return real(url, body, headers)
        task_id = await self.started()
        with patch.object(self.bridge.api, "transport", refused):
            self.block(task_id, "Which colour?")
        await self.ingest(self.prompt("session-1", "answer-1", "Blue."))
        self.finish(task_id)
        self.assertEqual((self.shown()[-1][0], self.bridge.store.pending()), ("response", []))

    async def test_a_lost_progress_line_does_not_hold_back_the_closing_reply(self):
        await self.ingest(self.threadless())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
        with self.failing_once("Reading the ticket"):
            self.event(task_id, "spawned", {"pid": 1})
        self.assertNotIn(("action", "Started"), self.shown())
        with self.board.conn() as conn:
            self.assertTrue(kb.complete_task(conn, task_id, expected_run_id=self.board.get(task_id).current_run_id, result="Counted."))
        self.reconcile()
        self.assertEqual((self.shown()[-1][0], self.bridge.store.pending()), ("response", []))

    def later(self, seconds):
        self.bridge.clock = lambda now=self.bridge.clock() + seconds: now

    async def test_a_failing_link_or_issue_copy_holds_back_nothing_else(self):
        with self.failing_comments():
            task_id = await self.started()
            self.assertEqual(self.on_issue(), [])
            self.assertEqual(self.authority.issues[ISSUE]["state"]["name"], "In Progress")
            self.block(task_id, "Which colour?")
            self.assertEqual(self.on_issue(), [])
            self.assertEqual([kind for kind, body in self.activities("session-1") if "Which colour" in (body or "")], ["elicitation"])
            self.assertEqual(self.authority.issues[ISSUE]["state"]["name"], "Blocked")
            self.assertEqual(self.bridge.store.pending(ISSUE), [])
        self.later(61)
        self.assertEqual([("Follow along" in body, "Which colour" in body) for body in self.on_issue()], [(True, False), (False, True)])

    async def test_an_uncertain_question_is_never_created_after_its_answer(self):
        for land in (False, True):
            with self.subTest(landed=land):
                task_id = self.tasks()[0] if self.tasks() else await self.started()
                self.on_issue()
                if land:
                    with self.board.conn() as conn:
                        kb.claim_task(conn, task_id, claimer="native-test-worker")
                question = f"Which colour, {land}?"
                self.block(task_id, question)
                with self.failing_comments(land=land):
                    self.on_issue()
                self.assertEqual(len(self.tried), 1)
                await self.ingest(self.prompt("session-1", f"answer-{land}", "Blue"))
                self.later(61)
                with self.failing_comments():  # counts any second attempt
                    shown = [body for body in self.on_issue() if question in body]
                self.assertEqual((len(shown), self.tried), (int(land), []))
                self.assertIsNone(self.bridge.store.begin_notice(self.bridge.clock() + 3600))  # settled

    async def test_an_uncertain_question_still_open_is_posted_once(self):
        task_id = await self.started()
        self.on_issue()
        self.block(task_id, "Which colour?")
        real = self.authority.transport

        def transport(url, body, headers):  # Linear's answer for a comment it already has
            if b"commentCreate" in body and (known := json.loads(body)["variables"]["input"]["id"]) in self.authority.comment_records:
                return 200, {}, json.dumps({"data": None, "errors": [{"message": "conflict on insert of Comment", "extensions": {
                    "code": "INPUT_ERROR", "userPresentableMessage": f"id {known} already exists"}}]}).encode()
            return real(url, body, headers)
        with self.failing_comments(land=True):
            self.on_issue()
        with patch.object(self.bridge.api, "transport", transport):
            for _ in range(2):
                self.later(4000)
                self.assertEqual(len([body for body in self.on_issue() if "Which colour" in body]), 1)
        with self.bridge.store._tx() as db:
            self.assertEqual({row[0] for row in db.execute("SELECT state FROM issue_notices")}, {"sent"})

    async def test_a_question_stopped_before_its_issue_copy_went_out_is_not_posted(self):
        task_id = await self.started()
        self.on_issue()
        time.sleep(1.1)  # board events keep whole seconds
        self.block(task_id, "Which colour?")
        self.stop("session-1", "stop-1")
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertFalse([body for body in self.on_issue() if "Which colour" in body])

    async def test_a_link_survives_every_brief_failure_and_a_quota_pause(self):
        self.bridge._link_session(signed_session("session-1"), ISSUE)  # told before the work exists
        self.assertEqual(self.links(), [])
        await self.started()
        self.later(61)
        for name, error in (("_effect_issue", LinearError("unavailable")), ("_binding_adapter", sqlite3.OperationalError("locked"))):
            with patch.object(self.bridge, name, side_effect=error), self.assertLogs(diag.LOGGER_NAME, "WARNING") as logs:
                presence.deliver(self.bridge)
            self.assertEqual(len([line for line in logs.output if "issue_notice" in line]), 1, logs.output)
            self.later(700)
        until = self.bridge.clock() + 90
        with patch.object(self.bridge, "_effect_issue", side_effect=RateLimited(until)):
            presence.deliver(self.bridge)
        self.assertEqual(self.links(), [])
        self.later(91)
        self.assertEqual(self.links(), [presence.link_note(page("session-1"))])

    async def test_a_link_never_sent_is_given_up_after_a_day_and_logged(self):
        with self.failing_comments():
            await self.started()
            self.on_issue()
            self.later(86_401)
            with self.assertLogs(diag.LOGGER_NAME, "WARNING") as logs:
                self.on_issue()
        self.assertEqual(len(self.tried), 1)
        self.assertTrue([line for line in logs.output if "issue_notice" in line and "outcome=gave_up" in line], logs.output)

    async def test_the_service_tick_delivers_after_the_ordered_writes(self):
        task_id = await self.started()
        self.block(task_id, "Which colour?")
        with patch.object(self.bridge, "flush", side_effect=lambda: self.assertEqual(self.authority.comment_records, {})):
            self.bridge.tick()
        self.assertEqual(len(self.authority.comment_records), 2)
        with patch.object(self.bridge.store, "begin_notice", side_effect=sqlite3.OperationalError("locked")):
            self.bridge.tick()

    async def test_a_step_refused_by_an_unsettled_status_never_delays_a_question(self):
        task_id = await self.started()
        self.bridge.store.enqueue("status", {"issue_id": ISSUE, "task_id": task_id, "state": "in_progress"})
        row = self.bridge.store.pending(ISSUE)[-1]
        self.bridge.store.rewrite(row["id"], {**row["payload"], "write_started": True}, self.bridge.clock() + 3600)
        with self.board.conn() as conn, kb.write_txn(conn):
            kb._append_event(conn, task_id, "heartbeat", {"note": presence.TESTS})
        self.bridge.pump_kanban()
        self.assertEqual(self.bridge.store.get(ISSUE)["last_event_id"], self.board.history(task_id, 0)[-1].id)
        self.assertEqual(self.steps(), [])
        drop_row(self.bridge.store, row["id"])  # the status settles: the question goes at once, on no backoff
        self.block(task_id, "Which colour?")
        self.assertEqual([kind for kind, body in self.activities("session-1") if "Which colour" in (body or "")], ["elicitation"])

    async def test_a_run_that_ends_without_evidence_says_so_on_the_issue(self):
        task_id = await self.started()
        with self.board.conn() as conn:
            self.assertTrue(kb.complete_task(conn, task_id, expected_run_id=self.board.get(task_id).current_run_id, result="done"))
        self.reconcile()
        self.assertEqual(len([body for body in self.on_issue() if "ended without evidence" in body]), 1)
        self.assertEqual(self.authority.issues[ISSUE]["state"]["name"], "Blocked")

    def test_only_this_sessions_own_page_is_ever_linked(self):
        good = signed_session("s-1")
        self.assertEqual(presence.session_link(good), page("s-1"))
        self.assertEqual(presence.session_link({**good, "url": page(SLUG)}), page(SLUG))
        # The address is the parsed one: what a parser drops never reaches the comment.
        self.assertEqual(presence.session_link({**good, "url": page("s-1").replace("example", "exam\nple") + "#"}), page("s-1"))
        for url in (page("s-2"), page(""), page("None"), page("s-1") + "/more", page("s-1") + "?x=1", page("s-1") + "#a",
                    "http" + page("s-1")[5:], page("s-1").replace("linear.app", "linear.app.example.com"),
                    "https://a@linear.app/example/agent-session/s-1", page("s-1") + ")[x](https://example.com",
                    "https://[linear.app", None, "", 3, {}):
            self.assertEqual(presence.session_link({**good, "url": url}), "", url)
        self.assertEqual(presence.session_link({"url": page("None")}), "")

    async def test_an_unusable_address_is_logged_and_questions_still_reach_the_issue(self):
        for number, (url, reason) in enumerate(((None, "session_address_missing"), (page("other"), "session_address_rejected"))):
            with self.subTest(reason=reason):
                event = self.threadless()
                event["agentSession"]["url"] = url
                if number:  # the same session told again, as a redelivery
                    with self.assertLogs(diag.LOGGER_NAME, "WARNING") as logs:
                        self.bridge._link_session(event["agentSession"], ISSUE)
                else:
                    with self.assertLogs(diag.LOGGER_NAME, "WARNING") as logs:
                        await self.ingest(event)
                lines = [line for line in logs.output if "session_link" in line]
                self.assertEqual(len(lines), 1, logs.output)
                self.assertIn("reason=" + reason, lines[0])
                self.assertNotIn("linear.app", lines[0])
        self.assertEqual(self.links(), [])
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id, claimer="native-test-worker")
        self.block(task_id, "Which colour should the banner be?")
        asked = [body for body in self.on_issue() if "Which colour" in body]
        self.assertEqual(len(asked), 1)
        self.assertIn("after a reply in the agent session, the agent continues", asked[0])

    # -- questions ----------------------------------------------------------
    async def test_a_question_is_asked_in_the_session_and_on_the_issue_once(self):
        task_id = await self.started()
        self.block(task_id, "Which colour should the banner be?")
        self.reconcile()
        asked = [body for body in self.on_issue() if "Which colour" in body]
        self.assertEqual(len(asked), 1)
        self.assertIn(f"after a reply in the [agent session]({page('session-1')}), the agent continues", asked[0])
        self.assertNotRegex(asked[0], "(?i)reply here|waiting on you")  # most readers cannot answer it
        self.assertEqual([kind for kind, body in self.activities("session-1") if "Which colour" in (body or "")], ["elicitation"])
        self.assertEqual(self.bridge.store.session_page("another-issue", "session-1"), "")

    async def test_every_later_question_is_asked_and_its_answer_continues_the_same_task(self):
        """Core sends the second question in a row to triage; to the people here it is one more question."""
        task_id, landed = await self.started(), []
        for number, question in enumerate(("Which colour?", "Which font?", "Which size?", "Which border?")):
            if number:
                with self.board.conn() as conn:
                    self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
                self.reconcile()
            self.block(task_id, question)
            landed.append(self.board.get(task_id).status)
            self.assertEqual([kind for kind, body in self.activities("session-1") if question in (body or "")], ["elicitation"])
            self.assertEqual(len([body for body in self.on_issue() if question in body]), 1)
            await self.ingest(self.prompt("session-1", f"answer-{number}", "Blue"))
            self.assertEqual(self.board.get(task_id).status, "ready", question)
            self.assertEqual(self.activities("session-1")[-1][1], NOTE_RESUMED)
            self.reconcile()
        self.assertEqual(landed, ["blocked", "triage", "blocked", "triage"])
        self.assertEqual(self.tasks(), [task_id])
        self.assertFalse([body for body in self.on_issue() if "same problem came back" in body])

    async def test_a_stop_on_a_second_question_still_holds_against_a_reply(self):
        task_id = await self.started()
        self.block(task_id, "Which colour?")
        await self.ingest(self.prompt("session-1", "answer-1", "Blue"))
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id, claimer="native-test-worker")
        self.block(task_id, "Which font?")
        time.sleep(1.1)  # board events keep whole seconds; a Stop in the same second as the resume is refused as unclear
        self.stop("session-1", "stop-1")
        await self.ingest(self.prompt("session-1", "answer-2", "Serif"))
        self.assertEqual(self.board.get(task_id).status, "triage")
        self.assertEqual(self.activities("session-1")[-1][1], NOTE_STOPPED)

    async def test_a_stop_the_previous_version_left_only_in_the_store_still_holds(self):
        await self.stop_left_in_the_store()

    async def test_so_does_one_whose_first_try_failed(self):
        await self.stop_left_in_the_store(retried=True)

    async def stop_left_in_the_store(self, retried=False):
        """Before 24 December a Stop on work in triage was acknowledged and recorded here, with nothing on the board."""
        task_id = await self.started()
        self.block(task_id, "Which colour?")
        await self.ingest(self.prompt("session-1", "answer-1", "Blue"))
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id, claimer="native-test-worker")
        self.block(task_id, "Which font?")
        time.sleep(1.1)  # as above
        before = time.time()
        event = self.prompt("session-1", "stop-1", "Stop", signal="stop")
        if retried:
            with patch.object(self.bridge, "handle_webhook", return_value=False), self.assertRaises(LinearError):
                await self.ingest(event)
        with patch.object(type(self.board), "comment", return_value=0):
            self.assertTrue(self.bridge.handle_webhook(event))
        saved = self.bridge.store.native_intent(f"stop:{ISSUE}:stop-1")
        self.assertEqual((saved["state"], saved["payload"]["expected_event_id"] is None), ("applied", retried))
        self.assertFalse([body for body in self.comments(task_id) if "stopped by" in body])
        self.bridge = Bridge(Store(self.bridge.store.path), self.authority.api(scope=None), self.board, profile="default")
        self.bridge.profile_home, self.bridge.native_ingress = self.home, None
        await self.ingest(self.prompt("session-1", "answer-2", "Serif"))
        self.assertEqual(self.board.get(task_id).status, "triage")
        self.assertEqual(self.activities("session-1")[-1][1], NOTE_STOPPED)
        # Delegating it before the Stop decides nothing; delegating it again after the Stop resumes it.
        await self.ingest(self.delegation("session-2", at=before - 0.5))
        self.assertEqual(self.board.get(task_id).status, "triage")
        await self.ingest(self.delegation("session-3", at=time.time() + 2))
        self.assertEqual((self.board.get(task_id).status, self.tasks()), ("ready", [task_id]))
        # That Stop is spent: the next question is answered as usual, even if all of it fell in the Stop's second.
        stopped = self.board.history(task_id, 0)[-1].id - 1
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id, claimer="native-test-worker")
        self.block(task_id, "Which size?")
        with self.board.conn() as conn, kb.write_txn(conn):
            conn.execute("UPDATE task_events SET created_at=? WHERE task_id=? AND id>?",
                         (int(event["webhookTimestamp"] // 1000), task_id, stopped))
        await self.ingest(self.prompt("session-3", "answer-3", "Large"))
        self.assertEqual(self.board.get(task_id).status, "ready")

    def restarted(self, task_id, times):
        """The gateway was restarted under the worker, as the core records it; nothing has read it yet."""
        with self.board.conn() as conn, kb.write_txn(conn):
            kb._append_event(conn, task_id, "spawned", {"pid": 100})
            for pid in range(times):
                kb._append_event(conn, task_id, "crashed", {"exit_code": 130, "owner_interrupted": True, "retry_status": "ready"})
                kb._append_event(conn, task_id, "spawned", {"pid": 101 + pid})

    async def test_a_worker_picked_up_after_a_restart_says_so_once_in_the_session(self):
        """The gateway's own stop cut the worker short; the core records that and starts the same task again."""
        task_id, restarts = await self.started(), lambda: [b for _, b in self.activities("session-1") if b == RESTARTED_NOTICE]
        interrupted = {"exit_kind": "nonzero_exit", "exit_code": 130, "owner_interrupted": True, "retry_status": "ready"}
        self.event(task_id, "spawned", {"pid": 1})
        self.event(task_id, "crashed", {"exit_kind": "nonzero_exit", "exit_code": 1, "retry_status": "ready"})
        self.event(task_id, "spawned", {"pid": 2})
        self.assertEqual(restarts(), [])  # a worker's own crash is not a restart
        comments = self.on_issue()
        self.event(task_id, "crashed", interrupted)
        self.assertEqual(restarts(), [])  # nothing is carrying on yet
        self.event(task_id, "spawned", {"pid": 3})
        self.reconcile()
        self.assertEqual(restarts(), [RESTARTED_NOTICE])
        self.assertEqual((self.on_issue(), self.tasks()), (comments, [task_id]))
        self.event(task_id, "crashed", interrupted)
        self.event(task_id, "spawned", {"pid": 4})
        self.assertEqual(len(restarts()), 2)  # each restart says it once
        self.restarted(task_id, 3)
        self.reconcile()
        self.assertEqual(len(restarts()), 3)  # but several read in one pass say it once between them
        # A Stop in Linear also ends a worker that way, but parks the task: delegating again says "Resumed" instead.
        for kind, payload in (("blocked", {"reason": "Stopped by the user"}), ("crashed", interrupted), ("unblocked", {}), ("spawned", {"pid": 5})):
            self.event(task_id, kind, payload)
        self.assertEqual(len(restarts()), 3)

    async def test_a_stop_pressed_before_the_restart_line_is_sent_has_the_last_word(self):
        for held_by_a_retry in (False, True):  # or it waits behind the In Progress write, which Linear answered with a 503
            with self.subTest(held_by_a_retry=held_by_a_retry):
                await self.asyncSetUp()
                down, send = [held_by_a_retry], self.bridge.api.transport

                def transport(url, body, headers):
                    if down[0] and "issueUpdate" in json.loads(body)["query"]:
                        return 503, {}, json.dumps({"errors": [{"message": "service unavailable"}]}).encode()
                    return send(url, body, headers)
                self.bridge.api.transport = transport
                await self.ingest(self.threadless())
                task_id = self.assert_one_owner()
                with self.board.conn() as conn:
                    self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
                self.restarted(task_id, 1)
                self.bridge.pump_kanban()  # one pass queues the line and In Progress
                if held_by_a_retry:
                    self.bridge.flush()
                self.assertIn(RESTARTED_NOTICE, [row["payload"].get("content", {}).get("body") for row in self.bridge.store.pending()])
                self.stop("session-1", "stop-1")
                down[0], now = False, self.bridge.clock
                for later in (0, 60, 3600):
                    self.bridge.clock = lambda later=later: now() + later
                    self.reconcile()
                said = [body for _, body in self.activities("session-1")]
                self.assertEqual((self.board.get(task_id).status, said.count(RESTARTED_NOTICE)), ("blocked", 0))
                self.assertIn("Stopped", said[-1])

    async def test_a_technical_problem_that_repeats_still_goes_to_an_operator(self):
        task_id = await self.started()
        with self.board.conn() as conn:
            kb.block_task(conn, task_id, reason="No login", kind="capability")
            kb.unblock_task(conn, task_id)
            kb.claim_task(conn, task_id, claimer="native-test-worker")
            kb.block_task(conn, task_id, reason="No login", kind="capability")
        self.reconcile()
        self.assertEqual(len([body for body in self.on_issue() if "same problem came back" in body]), 1)
        await self.ingest(self.prompt("session-1", "answer-1", "Try again"))
        self.assertEqual(self.board.get(task_id).status, "triage")

    async def test_the_issue_copy_of_a_question_masks_keys(self):
        task_id = await self.started()
        keys = ("lin_api_" + "Ab1" * 12, "lin_oauth_" + "Cd2" * 12, "ghp_" + "Ef3" * 12)
        self.block(task_id, f"Should the key be {keys[0]}, {keys[1]} or {keys[2]}?")
        copies = [body for body in self.on_issue() if "Should the key be" in body]
        self.assertEqual(len(copies), 1)
        shown = copies[0] + repr(self.activities("session-1"))
        for key in keys:
            self.assertNotIn(key[8:20], shown)

    async def test_a_question_already_answered_is_not_put_on_the_issue(self):
        task_id = await self.started()
        with self.board.conn() as conn:
            kb.block_task(conn, task_id, reason="Which colour should the banner be?", kind="needs_input")
            kb.unblock_task(conn, task_id)
        self.reconcile()
        self.assertFalse([body for body in self.on_issue() if "Which colour" in body])

    async def test_a_question_in_a_session_with_a_thread_stays_one_record(self):
        await self.ingest(self.delegation())  # the older event shape: the thread's root comment itself
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id, claimer="native-test-worker")
        self.block(task_id, "Which colour should the banner be?")
        self.assertFalse([body for body in self.on_issue() if "Which colour" in body])

    # -- steps ----------------------------------------------------------------
    async def test_steps_are_kept_spaced_and_not_repeated(self):
        task_id = await self.started()
        now = int(time.time())
        for at, note in ((0, presence.READING), (10, presence.TESTS), (40, presence.READING), (41, presence.TESTS),
                         (80, presence.CODE), (700, presence.READING)):
            self.bridge._task_event(self.bridge.store.get(ISSUE), SimpleNamespace(
                id=self.board.history(task_id, 0)[-1].id + at + 1, kind="heartbeat", payload={"note": note},
                created_at=now + at), "running", {})
        self.assertEqual(self.steps(), [("Reading", "the files", False), ("Running", "the tests", False),
                                        ("Checking", "the code", False), ("Reading", "the files", False)])
        self.assertFalse([body for body in self.on_issue() if "the tests" in body])  # steps are session-only

    async def test_a_busy_session_slows_down(self):
        await self.started()
        store, now = self.bridge.store, 1_000_000
        for n in range(presence.BUSY):
            self.assertTrue(store.step_due(ISSUE, "session-1", "Doing", f"thing {n}", now + 30 * n))
            store.enqueue("activity", {"issue_id": ISSUE, "session_id": "session-1", "kept_step_at": now + 30 * n,
                                       "content": {"type": "action", "action": "Doing", "parameter": f"thing {n}"}})
        last = now + 30 * (presence.BUSY - 1)
        self.assertFalse(store.step_due(ISSUE, "session-1", "Doing", "more", last + 299))
        self.assertTrue(store.step_due(ISSUE, "session-1", "Doing", "more", last + 300))
        self.assertTrue(store.step_due(ISSUE, "session-2", "Doing", "more", last))

    async def test_a_workers_own_note_loses_commands_paths_and_secrets(self):
        task_id = await self.started()
        self.event(task_id, "heartbeat", {"note": "Compared three suppliers. Ran git push --force to /opt/data/x."})
        self.assertEqual(self.steps(), [("Working", "Compared three suppliers", False)])
        for note in ("git push --force", "ran `cat /etc/passwd`", "", None, 7 * " "):
            self.assertEqual(self.bridge._step(self.bridge.store.get(ISSUE), {}, note, int(time.time()) + 90), [])
        secret = "Signed in with token: ghp_abcdefghijklmnopqrstuvwxyz0123456789"
        shown = self.bridge._step(self.bridge.store.get(ISSUE), {}, secret, int(time.time()) + 90)
        self.assertNotIn("abcdefghij", repr(shown))

    async def test_a_step_not_sent_when_the_work_stops_is_dropped(self):
        task_id = await self.started()
        with self.board.conn() as conn, kb.write_txn(conn):
            kb._append_event(conn, task_id, "heartbeat", {"note": presence.TESTS})
        self.bridge.pump_kanban()
        with self.board.conn() as conn:
            kb.block_task(conn, task_id, reason="Which colour?", kind="needs_input")
        self.reconcile()
        self.assertEqual(self.steps(), [])

    async def test_a_real_worker_tool_start_becomes_a_step_for_its_own_linked_task_only(self):
        from agent.delegation_context import non_dispatcher_owned_context
        await self.ingest(self.threadless())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            run = kb.claim_task(conn, task_id, claimer="native-test-worker").current_run_id
        database = self.bridge.store.path
        secret = {"command": "cd /opt/private && TOKEN=hunter2 pytest tests/secret_name.py"}
        env = {"HERMES_KANBAN_TASK": task_id, "HERMES_KANBAN_RUN_ID": str(run)}

        def notes():
            return [(e.payload or {}).get("note") for e in self.board.history(task_id, 0) if e.kind == "heartbeat"]

        timers = []

        def use(database, *calls):
            """A worker process of its own: its tools start, then its timers fire."""
            with patch.object(presence.threading, "Timer", lambda wait, call, args: timers.append(
                    lambda: call(*args)) or SimpleNamespace(start=lambda: None)):
                hook = presence.observer(lambda: database)
                for tool, args in calls:
                    hook(tool_name=tool, args=args, session_id="s", tool_call_id="c")
            fired = len(timers)
            while timers:
                timers.pop(0)()
            return fired
        self.assertEqual(use(database, ("terminal", secret)), 0)  # not a worker
        with patch.dict(os.environ, env):
            with non_dispatcher_owned_context():
                self.assertEqual(use(database, ("terminal", secret)), 0)  # a helper inside the worker
            self.assertEqual(use(self.home / "missing.db", ("terminal", secret)), 1)
            with patch.dict(os.environ, HERMES_KANBAN_RUN_ID=str(run + 1)):
                self.assertEqual(use(database, ("terminal", secret)), 1)  # a run that no longer owns the task
            self.assertEqual(notes(), [])
            use(database, ("kanban_show", {}), ("terminal", secret), ("terminal", secret))
        self.assertEqual(notes(), [presence.TESTS])
        self.reconcile()
        self.assertEqual(self.steps(), [("Running", "the tests", False)])
        self.assertNotIn("hunter2", repr(self.authority.activity_records) + repr(self.authority.comment_records))

    async def test_the_plugin_registers_the_stock_hook(self):
        from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest, VALID_HOOKS
        from hermes_fleet_linear_plugin import register
        seen = []
        with patch.object(PluginContext, "register_hook", lambda self, name, call: seen.append(name)), \
                patch.object(PluginContext, "get_config", lambda self, key, default=None: True if key == "enabled" else default):
            register(PluginContext(PluginManifest(name="linear", source="user", kind="standalone"),
                                   PluginManager(scope_key=str(self.home))))
        self.assertIn("on_tool_start", VALID_HOOKS)
        self.assertEqual(seen.count("on_tool_start"), 1)


class Phrases(unittest.TestCase):
    def test_a_command_only_selects_a_fixed_phrase(self):
        for command, said in (("cd /x && git pull && python -m pytest -q", presence.TESTS),
                              ("timeout 60 sleep 300", "Waiting for a timed step"), ("echo sleep", presence.COMMAND),
                              ("ls -la | grep x", presence.READING), ("/opt/x/bin/python - <<E", "Running a script"),
                              ("A=b git push", "Working in the code repository"), ("", presence.COMMAND),
                              ("npm test", presence.TESTS), ("npm run test:unit", presence.TESTS), ("make -j4 test", presence.TESTS),
                              ("uv run pytest", presence.TESTS), ("npm run lint", presence.CODE), ("make all", "Building the project"),
                              ("sleep 5\npytest", presence.TESTS), ("git commit -m 'run pytest;\nmake test'", "Working in the code repository"),
                              ("git commit -m \"$(cat <<'EOF'\nit's pytest\npytest\nEOF\n)\"", "Working in the code repository"),
                              ("cat > x <<E\npytest\nE\npython x", "Running a script"), ("git log 'unclosed", "Working in the code repository")):
            self.assertEqual(presence.phrase("terminal", {"command": command}), said, command)
        for args in (None, {}, {"command": 3}, "x"):
            self.assertEqual(presence.phrase("terminal", args), presence.COMMAND)
        for tool in ("kanban_complete", "clarify", "some_private_tool", "", None):
            self.assertIsNone(presence.phrase(tool, {"command": "pytest"}))
        self.assertEqual(presence.phrase("mcp_supplier_name_lookup", {}), presence.SERVICE)

    def test_no_command_text_is_slow_to_read(self):
        for text in ("\n" * 4000, " " * 4000, "'" * 3999, "<<A\n" * 1000, "a=b " * 1000, "(" * 4000, "\\\"" * 2000, "\n" * 5_000_000):
            began = time.process_time()
            presence.phrase("terminal", {"command": text})
            self.assertLess(time.process_time() - began, 0.2)

    def test_every_phrase_reads_as_words_after_an_action(self):
        for said in presence.PHRASES:
            action, parameter = presence.step_content(said)
            self.assertRegex(action, r"^[A-Z][a-z]+ing$")
            self.assertRegex(parameter, r"^[a-zA-Z ]+$")


class Spacing(unittest.TestCase):
    def setUp(self):
        self.now, self.written, self.timers = 0.0, [], []
        test = self

        class Timer:
            def __init__(self, wait, call, args):
                test.timers.append((test.now + wait, lambda: call(*args)))

            def start(self):
                if test.no_threads:
                    raise RuntimeError("can't start new thread")
        self.no_threads = False
        self.steps = presence.Steps(lambda said: self.written.append((self.now, said)) or True, lambda: self.now, Timer)

    def start(self, at, tool):
        self.until(at)
        self.steps.started(tool, {})

    def until(self, at):
        while self.timers and self.timers[0][0] <= at:
            due, call = self.timers.pop(0)
            self.now = max(self.now, due)
            call()
        self.now = max(self.now, at)

    def test_the_step_still_running_when_the_wait_ends_is_the_one_written(self):
        self.start(0, "read_file")
        for at, tool in ((1, "web_search"), (2, "read_file"), (3, "execute_code")):
            self.start(at, tool)
        self.until(100)
        self.assertEqual(self.written, [(0, presence.READING), (35, "Running a script")])
        self.start(200, "read_file")
        self.start(200, "read_file")
        self.until(599)
        self.assertEqual(len(self.written), 2)
        self.start(601, "read_file")
        self.until(602)
        self.assertEqual(self.written[2:], [(601, presence.READING)])

    def test_a_thread_that_cannot_start_does_not_silence_later_steps(self):
        self.no_threads = True
        self.start(0, "read_file")
        self.timers.clear()
        self.no_threads = False
        self.start(5, "read_file")
        self.until(6)
        self.assertEqual(self.written, [(5, presence.READING)])

    def test_a_failed_write_is_quiet_and_the_next_step_still_goes_out(self):
        self.steps.write, good = (lambda said: 1 / 0), self.steps.write
        self.start(0, "read_file")
        self.until(1)
        self.steps.write = good
        self.start(50, "read_file")
        self.until(51)
        self.assertEqual(self.written, [(50, presence.READING)])


if __name__ == "__main__":
    unittest.main()
