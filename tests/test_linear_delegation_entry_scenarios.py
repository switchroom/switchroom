"""Entrust from Linear: a delegation starts one tracked native task, with no model turn.

Real upstream Kanban and the registered native Linear adapter's ingest path; the model turn
is a recording stub and Linear is a synthetic authority. Live failures these pin down
(3 Nov 2026 acceptance run): delegations reached the model as a conversation, so the work was
done inline while Linear stayed Backlog (HF-612/614/615), and Linear's own authorless
thread-root comment was read as an @mention with no request in it (HF-617 refusal). HF-917:
every person delegation and every Linear prompt on live work also ran a model turn in a
separate Linear conversation beside the worker; those turns unblocked work and subscribed
themselves for wakes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from linear_fake_api import load_plugin, queue_report, set_work

SOURCE = os.environ.get("HERMES_AGENT_SRC", "")
CORE = None
try:
    if not SOURCE:
        raise ImportError("HERMES_AGENT_SRC is not set")
    sys.path.insert(0, SOURCE)
    from hermes_cli import kanban_db as kb
except Exception as exc:
    CORE = str(exc)

load_plugin()
from hermes_fleet_linear_plugin import chat, diag, intake, senders
from hermes_fleet_linear_plugin.api import LinearError, RateLimited
from hermes_fleet_linear_plugin.bridge import Bridge, Kanban, stable_uuid4
from hermes_fleet_linear_plugin.outcome import POINTER_BODY
from hermes_fleet_linear_plugin.store import Store
from hermes_fleet_linear_plugin.transport import NativeContext
from linear_ingress_fixture import IngressStore, Route
from test_linear_specialist_authorization import Authority, ISSUE, SCOPE, USER, VIEWER

THREAD_ROOT = "This thread is for an agent session with agent."  # Linear writes this; it has no author


class EntryAuthority(Authority):
    """Records Agent Activities by session and tracks delegate writes."""

    def __init__(self):
        super().__init__()
        self.activity_records: list[dict] = []
        self.state_writes: list[str] = []  # every workflow state this app wrote, in order
        self.issues[ISSUE].update(delegate={"id": VIEWER}, description=None, title="Count lines of code per directory",
                                  updatedAt="2026-01-01T00:00:00Z")

    def transport(self, url, body, headers):
        payload = json.loads(body)
        query, variables = payload["query"], payload.get("variables") or {}
        if "agentActivityCreate" in query:
            self.activity_records.append(dict(variables["input"]))
        if "issueUpdate" in query and "delegateId" in (variables.get("input") or {}):
            self.issues[variables["id"]]["delegate"] = {"id": variables["input"]["delegateId"]}
        if "issueUpdate" in query and "stateId" in (variables.get("input") or {}):
            self.state_writes.append(variables["input"]["stateId"])
        return super().transport(url, body, headers)

    def said(self, session_id: str) -> list[str]:
        return [record["content"]["body"] for record in self.activity_records if record["agentSessionId"] == session_id]

    def state(self) -> str:
        return self.issues[ISSUE]["state"]["name"]


@unittest.skipIf(CORE is not None, f"native upstream source unavailable ({CORE})")
class DelegationEntryScenarios(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory(prefix="linear-delegation-entry-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("HERMES_KANBAN_") and key != "HERMES_DELEGATED_CHILD_CONTEXT"}
        environment.update(HERMES_HOME=str(self.home), HERMES_KANBAN_HOME=str(self.home / "board"), HERMES_PROFILE="default")
        self.env = patch.dict(os.environ, environment, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        diag.reset()  # the hourly line cap and repeat limiter are process-wide; these cases read lines
        self.addCleanup(diag.reset)
        self.authority = EntryAuthority()
        self.board = Kanban(profile="default", profile_home=self.home)
        self.bridge = Bridge(Store(self.home / "linear.db"), self.authority.api(scope=None), self.board, profile="default")
        self.bridge.profile_home = self.home
        self.allowed = {USER}  # platforms.linear.allowed_users
        self.enterContext(patch.object(senders, "configured", lambda: self.allowed))
        self.inbox = IngressStore(self.home / "inbox.db")
        self.route = Route("agent", "default", "/unused", self.home / "unused-secret", self.home)

    # -- helpers ---------------------------------------------------------
    def session_event(self, session_id, *, creator: str | None = USER, comment=None, action="created", at=None):
        self.authority.sessions[session_id] = {"id": session_id, "issue": {"id": ISSUE},
                                               "creator": creator and {"id": creator}, "appUser": {"id": VIEWER}}
        stamp = time.time() if at is None else at
        session = {"id": session_id, "issue": {"id": ISSUE}}
        if creator:
            session["creatorId"] = creator
        if comment is not None:
            session["comment"] = comment
        event = {"type": "AgentSessionEvent", "action": action, "appUserId": VIEWER,
                 "createdAt": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
                 "webhookTimestamp": int(stamp * 1000), "agentSession": session}
        if creator is None:  # this app's own delegation: no creator, and the app as the first activity's author
            event["agentActivity"] = {"id": f"first-{session_id}", "agentSessionId": session_id, "userId": VIEWER,
                                      "user": {"id": VIEWER}, "content": {"type": "prompt", "body": THREAD_ROOT}}
        return event

    def delegation(self, session_id="session-1", *, at=None):
        """What Linear sent for HF-617: a person delegated, no prompt, an authorless thread root."""
        return self.session_event(session_id, comment={"id": f"root-{session_id}", "body": THREAD_ROOT, "issueId": ISSUE},
                                  at=at)

    def prompt(self, session_id, activity_id, body, *, user=USER, signal=None):
        """A person's message in an existing Agent Session (Linear's ``prompted`` event)."""
        stamp = time.time()
        at = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        activity = {"id": activity_id, "user": {"id": user}, "createdAt": at, "agentSession": {"id": session_id},
                    "content": {"type": "stop" if signal else "prompt", "body": body}, **({"signal": signal} if signal else {})}
        self.authority.activities[activity_id] = activity
        session = {"id": session_id, "issue": {"id": ISSUE}}
        creator = (self.authority.sessions[session_id].get("creator") or {}).get("id")
        if creator:
            session["creatorId"] = creator
        return {"type": "AgentSessionEvent", "action": "prompted", "createdAt": at,
                "webhookTimestamp": int(stamp * 1000), "agentSession": session,
                "agentActivity": {key: activity[key] for key in ("id", "user", "content", "createdAt", "signal")
                                  if key in activity}}

    def stop(self, session_id, activity_id):
        """A person presses Stop in the session: the bridge's own Stop of the linked task."""
        self.assertTrue(self.bridge.handle_webhook(self.prompt(session_id, activity_id, "Stop", signal="stop")))

    def comments(self, task_id):
        with self.board.read_conn() as conn:
            return [comment.body for comment in sorted(self.board.comments(conn, task_id), key=lambda c: c.id)]

    def activities(self, session_id):
        """(type, body) of every Agent Activity this app posted in the session, oldest first."""
        self.bridge.flush()
        return [(record["content"]["type"], record["content"].get("body")) for record in self.authority.activity_records
                if record["agentSessionId"] == session_id]

    async def ingest(self, event, delivery_id=None):
        """One reporting pass over the inbox. Raises, as the adapter did, while the delivery stays pending."""
        delivery_id = delivery_id or str(uuid.uuid4())
        self.inbox.enqueue(self.route, delivery_id, json.dumps(event, separators=(",", ":")).encode())
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        if self.inbox_status(delivery_id) == "pending":
            raise LinearError("still pending")
        return delivery_id

    def inbox_status(self, delivery_id):
        with self.inbox._connect() as db:
            return db.execute("SELECT status FROM deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()[0]

    def said(self, session_id):
        self.bridge.flush()  # the reporting tick (every 2 s) publishes queued activities
        return self.authority.said(session_id)

    def tasks(self):
        with self.board.conn() as conn:
            return [row["id"] for row in conn.execute("SELECT id FROM tasks")]

    def history(self, task_id):
        return [event.kind for event in self.board.history(task_id, 0)]

    def assert_one_owner(self):
        """Exactly one task carries this issue's idempotency key, and no two of its runs overlap."""
        with self.board.conn() as conn:
            keyed = [row["id"] for row in conn.execute("SELECT id FROM tasks WHERE idempotency_key=?", (f"linear:{ISSUE}",))]
            self.assertEqual(len(keyed), 1, keyed)
            runs = [(row["started_at"], row["ended_at"]) for row in conn.execute(
                "SELECT started_at, ended_at FROM task_runs WHERE task_id=? ORDER BY started_at, id", (keyed[0],))]
        for (_, ended), (started, _) in zip(runs, runs[1:]):
            self.assertIsNotNone(ended, runs)
            self.assertLessEqual(ended, started, runs)
        self.assertEqual(self.tasks(), keyed)
        return keyed[0]

    def chat_context(self):
        return NativeContext(home=str(self.home), profile="default", platform="telegram", source="telegram",
                             session_key="telegram:chat-1:thread-1", session_id="chat-session", user_id="human-1",
                             chat_id="chat-1", chat_type="group", thread_id="thread-1", scope_id="workspace-1")

    def work_on(self, **args):
        reply = json.loads(chat.handle(self.bridge, {"action": "work_on", "issue": ISSUE, **args}, self.chat_context()))
        self.assertTrue(reply["ok"], reply)
        return reply["native"]["task_id"]

    def reconcile(self):
        for _ in range(2):
            self.bridge.pump_kanban()
            self.bridge.flush()

    # -- scenarios -------------------------------------------------------
    async def test_person_delegation_starts_one_task_with_no_model_turn(self):
        # HF-917 (R1-3): a person's delegation used to run a Linear conversation turn beside the worker
        # ("reply briefly that the work is under way"). The bridge starts the work itself and says so.
        delivery = await self.ingest(self.delegation())
        self.assertEqual(self.inbox_status(delivery), "imported")
        task = self.board.get(self.assert_one_owner())
        self.assertEqual(task.status, "ready")  # runnable at once: the dispatcher claims it
        self.assertEqual(self.history(task.id), ["created", "assigned"])  # held unassigned only until bound (HF-889)
        self.assertEqual(task.idempotency_key, f"linear:{ISSUE}")
        # No prompt: the issue title is the request the worker receives.
        self.assertIn("Requested outcome (the issue title): Count lines of code per directory", task.body)
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "session-1")
        # The early acknowledgment, then exactly one fixed "On it" thought; nothing closes the session.
        activities = self.activities("session-1")
        self.assertEqual(activities, [
            ("thought", "Got it. Checking the issue and any existing work now; updates will appear here."),
            ("thought", "On it: this is queued for the next free worker and shows In Progress once one picks it up; "
                        "updates appear here.")])
        # A redelivery of the same delegation starts nothing and says nothing again.
        await self.ingest(self.delegation(), "redelivered")
        self.assertEqual(self.activities("session-1"), activities)
        self.assertEqual(self.history(task.id), ["created", "assigned"])
        # A worker picks it up: In Progress follows the work.
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task.id, claimer="native-test-worker"))
        self.reconcile()
        self.assertEqual(self.authority.state(), "In Progress")
        self.assertEqual(self.tasks(), [task.id])

    async def test_a_delegation_from_a_person_outside_the_allowlist_writes_nothing(self):
        # Core's allowlist gates a delegation as it gates a Stop: before any acknowledgment or task.
        self.allowed.clear()
        delivery = await self.ingest(self.delegation())
        self.assertEqual(self.tasks(), [])
        self.assertIsNone(self.bridge.store.get(ISSUE))
        self.assertIsNone(self.bridge.store.native_intent(f"create:{ISSUE}"))
        self.assertEqual(self.activities("session-1"), [])
        self.assertEqual(self.inbox_status(delivery), "imported")  # answered by nobody, and not retried for a day

    async def test_redelivery_echo_and_second_delegation_never_start_a_second_task(self):
        event = self.delegation()
        await self.ingest(event, "first")
        task_id = self.tasks()[0]
        # The same provider input redelivered (a lost ack, a reconnect): the same task, no second admission.
        await self.ingest(event, "redelivered")
        self.assertEqual(self.tasks(), [task_id])
        self.assertEqual(self.history(task_id), ["created", "assigned"])
        # This app's own delegation echo (no creator) keeps the dispatcher path: the same work.
        echo = await self.ingest(self.session_event("echo-session", creator=None), "echo")
        self.assertEqual(self.inbox_status(echo), "imported")
        # A second person-made delegation of the same issue is answered as the same work, without a turn.
        second = await self.ingest(self.delegation("session-2"), "second")
        self.assertEqual(self.inbox_status(second), "imported")
        self.assertEqual(self.tasks(), [task_id])
        self.assertEqual(self.history(task_id), ["created", "assigned"])
        self.assertEqual(self.said("session-2")[-1],
                         "The agent is already working on this, so nothing new was started.")
        # One owner throughout: the first session still owns it, and no model turn ran on it at all.
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "session-1")
        self.assertEqual(self.assert_one_owner(), task_id)

    async def test_chat_started_work_then_human_delegation_is_one_task(self):
        task_id = self.work_on()
        delivery = await self.ingest(self.delegation(), "delegated-after-chat")
        self.assertEqual(self.assert_one_owner(), task_id)
        self.assertEqual(self.history(task_id), ["created", "assigned"])
        self.assertEqual(self.inbox_status(delivery), "imported")
        # The session Linear opened now reports the chat-started work: a thought, never a closing response.
        self.assertIn("Continuing the existing work on this issue, continued from chat", self.said("session-1")[-1])
        kinds = [r["content"]["type"] for r in self.authority.activity_records
                 if r["agentSessionId"] == "session-1"]
        self.assertTrue(kinds)
        self.assertEqual(set(kinds), {"thought"})  # admission ACK and adoption both keep it open
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "session-1")

    # -- one owner, no double run, through the adapter's ingest -------------------------------
    async def test_own_chat_work_reaches_done_when_only_one_person_is_allowed(self):
        """An agent only its owner may instruct: its own delegations name nobody and must keep working, from
        In Progress to Done, while a stranger's Stop on the same work is refused with no effect."""
        from hermes_fleet_linear_plugin import senders
        self.enterContext(patch.object(senders, "configured", senders.configured_real))  # Core's own config reader
        (self.home / "config.yaml").write_text(f"platforms:\n  linear:\n    allowed_users: [{USER}]\n")
        self.assertEqual(senders.configured(), {USER})
        task_id = self.work_on()
        def deliver(delivery_id, event):
            self.inbox.enqueue(self.route, delivery_id, json.dumps(event).encode())
            self.bridge.ingress_profile = "default"
            self.bridge.drain_ingress(self.inbox.database)
            self.assertEqual(self.inbox_status(delivery_id), "imported")
        deliver("own-echo", self.session_event("echo-session", creator=None))
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "echo-session")
        self.assertIn("Continuing the existing work on this issue", self.said("echo-session")[-1])
        with self.board.conn() as conn:
            claim = kb.claim_task(conn, task_id, claimer="native-test-worker")
        self.reconcile()
        self.assertEqual(self.authority.state(), "In Progress")
        deliver("strangers-stop", self.prompt("echo-session", "stop-1", "Stop", user="stranger", signal="stop"))
        self.assertEqual(self.board.get(task_id).status, "running")
        self.assertIsNone(self.bridge.store.native_intent(f"stop:{ISSUE}:stop-1"))
        with self.board.conn() as conn:
            self.assertTrue(kb.complete_task(conn, task_id, expected_run_id=claim.current_run_id, result="Counted."))
        self.reconcile()
        self.assertEqual(self.authority.state(), "Done")
        self.assertEqual(self.assert_one_owner(), task_id)

    async def test_chat_work_then_own_echo_adopts_the_echo_session_through_ingest(self):
        task_id = self.work_on()
        # This app delegated the issue to itself from chat; Linear opens a creator-less session for it.
        echo = await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        self.assertEqual(self.inbox_status(echo), "imported")
        self.assertEqual(self.assert_one_owner(), task_id)
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "echo-session")
        said = self.said("echo-session")
        self.assertIn("Continuing the existing work on this issue, continued from chat", said[-1])
        self.assertEqual({r["content"]["type"] for r in self.authority.activity_records
                          if r["agentSessionId"] == "echo-session"}, {"thought"})  # adoption keeps it open
        # The session reports the work from now on: a worker picking it up shows there.
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
            with kb.write_txn(conn):
                kb._append_event(conn, task_id, "spawned", {"pid": 4242})
        self.reconcile()
        self.assertIn(("action", "Started"), [(r["content"]["type"], r["content"].get("action"))
                                              for r in self.authority.activity_records
                                              if r["agentSessionId"] == "echo-session"])
        self.assertEqual(self.authority.state(), "In Progress")
        self.assertEqual(self.assert_one_owner(), task_id)

    def interrupted_chat_start(self):
        """work_on crashes after binding, before its task's park is lifted: bound, never started."""
        with patch.object(Bridge, "release_parked", side_effect=RuntimeError("service stopped")):
            try:
                chat.handle(self.bridge, {"action": "work_on", "issue": ISSUE}, self.chat_context())
            except RuntimeError:
                pass
        task_id = self.assert_one_owner()
        self.assertEqual(self.history(task_id), ["created"])
        self.reconcile()  # the service loop never starts a chat start by itself
        self.assertEqual(self.history(task_id), ["created"])
        return task_id

    async def test_person_delegation_starts_an_interrupted_chat_start_through_ingest(self):
        task_id = self.interrupted_chat_start()
        delivery = await self.ingest(self.delegation(), "delegated-after-crash")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.assert_one_owner(), task_id)  # the same task, now released: never a second
        self.assertEqual(self.history(task_id), ["created", "assigned"])
        self.assertEqual(self.board.get(task_id).status, "ready")
        said = self.said("session-1")
        self.assertIn("Continuing the existing work on this issue, continued from chat. It is queued", said[-1])
        self.assertFalse(any("paused" in body or "nothing is needed" in body for body in said), said)

    async def test_own_echo_on_an_interrupted_chat_start_says_plainly_it_has_not_started(self):
        task_id = self.interrupted_chat_start()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        self.assertEqual(self.history(task_id), ["created"])  # an echo is no new authority
        said = self.said("echo-session")
        self.assertIn("This work hasn't started yet: its setup was interrupted", said[-1])
        self.assertFalse(any("paused" in body or "nothing is needed" in body for body in said), said)
        # Asking again in chat starts the one task, and says so.
        reply = json.loads(chat.handle(self.bridge, {"action": "work_on", "issue": ISSUE}, self.chat_context()))
        self.assertTrue(reply["ok"], reply)
        self.assertTrue(reply["native"]["admitted"], reply)
        self.assertEqual(self.assert_one_owner(), task_id)
        self.assertEqual(self.board.get(task_id).status, "ready")

    async def test_a_repeated_request_on_a_stopped_parked_chat_start_says_the_stop_holds_it(self):
        task_id = self.interrupted_chat_start()
        with self.board.conn() as conn:
            self.assertTrue(kb.block_task(conn, task_id, reason="linear: stopped by a person", kind="needs_input"))
        reply = json.loads(chat.handle(self.bridge, {"action": "work_on", "issue": ISSUE}, self.chat_context()))
        self.assertFalse(reply["native"]["admitted"], reply)
        self.assertIn("Not started: someone stopped it", reply["message"])
        self.assertEqual(reply["routing"], "held: not started")
        self.assertEqual(self.board.get(task_id).status, "blocked")

    async def test_a_second_session_never_takes_over_a_live_adopted_one_through_ingest(self):
        task_id = self.work_on()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "echo-session")
        await self.ingest(self.session_event("echo-again", creator=None), "own-echo-again")
        await self.ingest(self.delegation("person-session"), "person")
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "echo-session")
        self.assertEqual(self.assert_one_owner(), task_id)
        for session in ("echo-again", "person-session"):
            self.assertIn("nothing new was started", self.said(session)[-1])
            # HF-917 R1.1: the declined second session ends with its answer instead of "Thinking..." forever;
            # the owner session stays open for the work's own updates.
            kinds = [kind for kind, _ in self.activities(session)]
            self.assertEqual((kinds[-1], kinds.count("response")), ("response", 1), kinds)
        self.assertNotIn("response", [kind for kind, _ in self.activities("echo-session")])

    async def test_recorded_done_work_then_own_echo_starts_nothing_through_ingest(self):
        task_id = self.work_on(record_done=True, summary="Counted every directory in the chat.",
                               evidence=["https://example.invalid/report"])
        self.assertEqual(self.board.get(task_id).status, "done")
        echo = await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        self.assertEqual(self.inbox_status(echo), "imported")
        self.assertEqual(self.assert_one_owner(), task_id)
        self.assertEqual(self.board.get(task_id).status, "done")
        self.assertFalse({"claimed", "spawned", "unblocked"} & set(self.history(task_id)))  # never runnable
        answer = self.said("echo-session")[-1]  # points at the finished work's result, not a dead end (FM2)
        self.assertEqual(answer, POINTER_BODY)  # HF-809: the issue comment alone carries the result
        self.assertFalse(any("Counted every directory in the chat." in body for body in self.said("echo-session")))
        self.reconcile()
        self.assertEqual(self.board.get(task_id).status, "done")
        self.assertFalse({"claimed", "spawned", "unblocked"} & set(self.history(task_id)))

    async def test_concurrent_ingests_of_two_sessions_for_one_issue_make_one_task(self):
        create, entered = self.board.create, asyncio.Event()
        loop = asyncio.get_running_loop()
        def slow_create(**fields):  # widen the window: the second ingest arrives while the first creates
            loop.call_soon_threadsafe(entered.set)
            time.sleep(0.5)
            return create(**fields)
        with patch.object(self.board, "create", side_effect=slow_create):
            first = asyncio.ensure_future(self.ingest(self.delegation("session-a"), "a"))
            await asyncio.wait_for(entered.wait(), 10)
            await asyncio.gather(first, self.ingest(self.session_event("session-b", creator=None), "b"))
        task_id = self.assert_one_owner()
        self.assertEqual(self.history(task_id), ["created", "assigned"])
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "session-a")
        self.assertIn("nothing new was started", self.said("session-b")[-1])

    async def test_mention_question_stays_a_conversation_and_starts_nothing(self):
        comment = {"id": "c1", "body": "@agent how many directories are there?", "userId": USER, "issueId": ISSUE}
        self.authority.issues[ISSUE]["delegate"] = None
        delivery = await self.ingest(self.session_event("mention-session", comment=comment))
        self.assertEqual((self.inbox_status(delivery), self.tasks()), ("imported", []))
        self.assertEqual(self.activities("mention-session"), [("response", intake.NOT_DELEGATED)])

    # -- a person's message on live work is a note on its task, never a second model session (HF-917 R1-4) --
    def assert_note_only(self, session_id, task_id, comments, *, before):
        """No model turn ran; the task got exactly ``comments``; the session's newest activity is a thought."""
        self.assertEqual(self.comments(task_id), comments)
        self.assertEqual(self.assert_one_owner(), task_id)
        activities = self.activities(session_id)
        self.assertEqual(len(activities), before + 1, activities)  # one answer, never a second one
        self.assertEqual(activities[-1][0], "thought")  # the session stays open for the work's own updates
        return activities[-1][1]

    async def test_a_prompt_in_the_adopted_echo_session_becomes_a_task_comment_without_a_turn(self):
        task_id = self.work_on()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "echo-session")
        before = len(self.activities("echo-session"))
        prompt = self.prompt("echo-session", "note-1", "Please also count blank lines separately.")
        delivery = await self.ingest(prompt, "note-1")
        self.assertEqual(self.inbox_status(delivery), "imported")
        answer = self.assert_note_only("echo-session", task_id, ["Please also count blank lines separately."], before=before)
        self.assertEqual(answer, "Got it. Your note was passed to the agent working on this; it reads it at its next step.")
        self.assertEqual(self.board.get(task_id).status, "ready")  # nothing about running work changed
        # A redelivered prompt (a lost ack, a second webhook) saves nothing twice and answers once.
        await self.ingest(prompt, "note-1-redelivered")
        self.assert_note_only("echo-session", task_id, ["Please also count blank lines separately."], before=before)
        self.assertEqual(self.inbox_status("note-1-redelivered"), "imported")

    async def test_a_note_redelivered_after_the_work_finished_starts_no_turn(self):
        task_id = self.work_on()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        prompt = self.prompt("echo-session", "note-1", "Please also count blank lines separately.")
        await self.ingest(prompt, "note-1")
        with self.board.conn() as conn:
            claim = kb.claim_task(conn, task_id, claimer="native-test-worker")
            self.assertTrue(kb.complete_task(conn, task_id, expected_run_id=claim.current_run_id, result="Counted."))
        self.reconcile()
        # A second webhook delivery of the same Linear message, after the work finished: it was answered.
        delivery = await self.ingest(prompt, "note-1-late")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.comments(task_id), ["Please also count blank lines separately."])

    async def test_an_at_mention_on_live_work_becomes_a_task_comment_without_a_turn(self):
        task_id = self.work_on()
        comment = {"id": "mention-comment", "body": "@agent use the staging database for this", "userId": USER,
                   "issueId": ISSUE}
        delivery = await self.ingest(self.session_event("mention-session", comment=comment), "mention")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assert_note_only("mention-session", task_id, ["@agent use the staging database for this"], before=0)
        self.assertEqual(self.history(task_id), ["created", "assigned", "commented"])

    async def test_a_prompt_after_the_issue_was_closed_is_answered_once_and_not_retried(self):
        # Plan review point 1: such a reply raised inside followup and was retried for a day.
        task_id = self.work_on()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        self.authority.issues[ISSUE]["state"] = {"id": "state-done", "name": "Done", "type": "completed"}
        before = len(self.activities("echo-session"))
        delivery = await self.ingest(self.prompt("echo-session", "late-note", "One more thing."), "late-note")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.comments(task_id), [])
        self.assertEqual(self.activities("echo-session")[before:],
                         [("thought", "This issue is closed or assigned elsewhere, so your note wasn't passed on.")])

    async def test_a_prompt_from_a_person_outside_the_allowlist_writes_nothing(self):
        task_id = self.work_on()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        before, history = self.activities("echo-session"), self.history(task_id)
        delivery = await self.ingest(self.prompt("echo-session", "stranger-1", "Delete the staging data.",
                                                 user="someone-else"), "stranger")
        self.assertEqual(self.inbox_status(delivery), "imported")  # consumed once, not retried for a day
        self.assertEqual(self.comments(task_id), [])
        self.assertEqual(self.history(task_id), history)
        self.assertEqual(self.activities("echo-session"), before)

    async def test_a_prompt_on_finished_work_keeps_the_conversation(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.finish(task_id)
        delivery = await self.ingest(self.prompt("session-1", "after-done", "How many were there?"), "late")
        self.assertEqual(self.inbox_status(delivery), "imported")
        kind, answer = self.activities("session-1")[-1]
        self.assertEqual(kind, "response")
        self.assertIn("finished", answer)
        self.assertIn("new issue", answer)
        self.assertEqual((self.comments(task_id), self.board.get(task_id).status), ([], "done"))

    async def test_a_reply_to_a_worker_question_resumes_the_same_task(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            claim = kb.claim_task(conn, task_id, claimer="native-test-worker")
            self.assertTrue(kb.block_task(conn, task_id, reason="Which database should the counts use: staging or production?",
                                          kind="needs_input", expected_run_id=claim.current_run_id))
        self.reconcile()
        question = self.activities("session-1")[-1]
        self.assertEqual(question[0], "elicitation")
        self.assertIn("Waiting on you", question[1])
        self.assertIn("reply here", question[1])  # what the person does next, and it is what works
        before = len(self.activities("session-1"))
        delivery = await self.ingest(self.prompt("session-1", "answer-1", "Use staging."), "answer")
        self.assertEqual(self.inbox_status(delivery), "imported")
        answer = self.assert_note_only("session-1", task_id, ["Use staging."], before=before)
        self.assertEqual(answer, "Got it. Your reply was passed to the agent, and the work continues.")
        # The same task continues: unblocked right after the reply, ready for the dispatcher's next claim.
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.assertEqual(self.history(task_id)[-3:], ["blocked", "commented", "unblocked"])

    async def test_a_note_after_a_linear_stop_keeps_the_work_stopped(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
        self.stop("session-1", "stop-1")
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.reconcile()
        before = len(self.activities("session-1"))
        await self.ingest(self.prompt("session-1", "after-stop", "Actually, carry on."), "after-stop")
        answer = self.assert_note_only("session-1", task_id, ["Actually, carry on."], before=before)
        self.assertEqual(answer, "Your note is saved with this work. It was stopped in Linear and stays stopped; "
                                 "delegate the issue to the agent again to resume it.")
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertEqual(self.history(task_id)[-1], "commented")

    async def test_a_late_delegation_made_before_a_stop_never_undoes_it(self):
        await self.ingest(self.delegation(at=time.time() - 60))
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
        self.stop("session-1", "stop-1")
        self.reconcile()
        delivery = await self.ingest(self.delegation("session-old", at=time.time() - 30), "old-session")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.board.get(task_id).status, "blocked")
        self.assertEqual(self.history(task_id)[-1], "blocked")
        self.assertFalse(any("Resumed" in body for body in self.said("session-old")))

    async def test_delegating_stopped_work_again_resumes_the_same_task(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
        self.stop("session-1", "stop-1")
        self.reconcile()
        self.assertEqual(self.board.get(task_id).status, "blocked")
        # Delegating it again is the person's deterministic resume: the same task, no turn.
        delivery = await self.ingest(self.delegation("session-2", at=time.time() + 2), "redelegated")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.assert_one_owner(), task_id)
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.assertEqual(self.history(task_id)[-1], "unblocked")
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "session-2")
        self.assertIn("Resumed", self.said("session-2")[-1])

    def scoped(self, *allowed, basis="agent_session"):
        """The same agent, taking requests in this scope from these people only."""
        scope = {**SCOPE, "requester_basis": basis, "allowed_requester_ids": list(allowed or (USER,))}
        self.bridge = Bridge(self.bridge.store, self.authority.api(scope=scope), self.board, profile="default")
        self.bridge.profile_home = self.home

    async def stopped_work(self):
        """Work in session-1 that a person stopped, with the Stop's answer delivered."""
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
        self.stop("session-1", "stop-1")
        self.reconcile()
        self.assertEqual(self.board.get(task_id).status, "blocked")
        return task_id

    async def test_an_agent_scoped_to_its_requesters_resumes_stopped_work_when_one_delegates_it_again(self):
        """Its replies say to do exactly this. The new session's requester authorizes what the work writes from then on."""
        self.scoped()
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
        self.reconcile()
        # Delegated again while it runs: answered, and the work keeps the session that authorized it.
        await self.ingest(self.delegation("session-2"))
        self.assertEqual((self.bridge.store.get(ISSUE)["owner_ref"], self.board.get(task_id).status), ("session-1", "running"))
        self.stop("session-1", "stop-1")
        self.reconcile()
        self.assertEqual(self.board.get(task_id).status, "blocked")
        # Nobody else can lift the Stop, and a delegation from before it decides nothing.
        await self.ingest(self.session_event("session-3", creator="stranger-1", at=time.time() + 2))
        await self.ingest(self.delegation("session-4", at=time.time() - 60))
        self.assertEqual((self.bridge.store.get(ISSUE)["owner_ref"], self.board.get(task_id).status), ("session-1", "blocked"))
        await self.ingest(self.delegation("session-5", at=time.time() + 2))
        self.assertEqual((self.assert_one_owner(), self.board.get(task_id).status), (task_id, "ready"))
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "session-5")
        self.assertIn("Resumed", self.said("session-5")[-1])
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
            kb.block_task(conn, task_id, reason="Which size?", kind="needs_input")
        self.reconcile()
        self.assertIn("Which size?", self.activities("session-5")[-1][1])
        await self.ingest(self.prompt("session-5", "answer-1", "Large"))
        self.assertEqual(self.board.get(task_id).status, "ready")
        self.reconcile()
        self.assertEqual(self.bridge.store.pending(), [])
        # Its writes stand on session-5's requester alone: once that person may not ask, nothing more is sent.
        self.authority.sessions["session-5"]["creator"] = {"id": "stranger-1"}
        self.assertFalse(self.bridge.authorize_specialist_effect(ISSUE))

    async def test_another_allowed_person_takes_over_stopped_work_and_the_first_is_no_longer_needed(self):
        self.scoped(USER, "user-2")
        self.allowed.add("user-2")
        task_id = await self.stopped_work()
        await self.ingest(self.session_event("session-2", creator="user-2", at=time.time() + 2))
        self.assertEqual((self.bridge.store.get(ISSUE)["owner_ref"], self.board.get(task_id).status), ("session-2", "ready"))
        self.reconcile()
        self.scoped("user-2")
        self.allowed.discard(USER)
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
            kb.block_task(conn, task_id, reason="Which size?", kind="needs_input")
        self.reconcile()
        self.assertIn("Which size?", self.activities("session-2")[-1][1])
        await self.ingest(self.prompt("session-2", "answer-1", "Large", user="user-2"))
        self.assertEqual((self.board.get(task_id).status, self.comments(task_id)), ("ready", ["Large"]))
        self.reconcile()
        self.assertEqual((self.bridge.store.pending(), self.bridge.store.scope_fenced(ISSUE)), ([], False))

    async def taken_over_with_a_write_left(self):
        """user-2 took over work that USER stopped while one comment of the first session still waits for its retry."""
        self.scoped(USER, "user-2")
        self.allowed.add("user-2")
        real = self.authority.transport

        def transport(url, body, headers):
            if b"commentCreate" in body:
                raise TimeoutError("timed out")
            return real(url, body, headers)
        with patch.object(self.bridge.api, "transport", transport):
            task_id = await self.stopped_work()
            await self.ingest(self.session_event("session-2", creator="user-2", at=time.time() + 2))
        self.assertEqual((self.bridge.store.get(ISSUE)["owner_ref"], self.board.get(task_id).status), ("session-2", "ready"))
        self.bridge.flush()
        [left] = self.bridge.store.pending()
        self.assertEqual((left["kind"], left["payload"]["requester_sessions"]), ("comment", {ISSUE: "session-1"}))
        return task_id, left["id"]

    async def test_a_write_left_from_a_removed_persons_session_fails_alone_after_a_takeover(self):
        """It used to fence the issue for good, with the second person's work on it."""
        task_id, left = await self.taken_over_with_a_write_left()
        self.scoped("user-2")
        self.allowed.discard(USER)
        self.bridge.clock = lambda: time.time() + 60
        self.reconcile()
        left = self.bridge.store.outbox_row(left)
        self.assertEqual((left["state"], self.bridge.store.scope_fenced(ISSUE)), ("failed", False))
        self.assertIn("reports to another one", left["payload"]["authorization_error"])
        with self.board.conn() as conn:
            self.assertIsNotNone(kb.claim_task(conn, task_id, claimer="native-test-worker"))
            kb.block_task(conn, task_id, reason="Which size?", kind="needs_input")
        self.reconcile()
        self.assertIn("Which size?", self.activities("session-2")[-1][1])
        self.assertEqual((self.authority.state(), self.bridge.store.pending()), ("Blocked", []))
        self.assertFalse([query for query in self.authority.mutations if "Stop requested" in json.dumps(query)])

    async def test_a_refused_project_or_the_works_own_session_still_fences_after_a_takeover(self):
        for refused in ("project", "session"):
            with self.subTest(refused=refused):
                await self.asyncSetUp()
                await self.taken_over_with_a_write_left()
                if refused == "project":  # seen by the first session's write, whose own person is still allowed
                    self.authority.issues[ISSUE]["project"] = {"id": "project-foreign"}
                else:
                    self.scoped(USER)
                    self.allowed.discard("user-2")
                    queue_report(self.bridge, "status", ISSUE, state="in_progress")
                self.bridge.clock = lambda: time.time() + 60
                self.bridge.flush()
                self.assertTrue(self.bridge.store.scope_fenced(ISSUE))

    async def test_a_takeover_cut_off_after_the_resume_is_finished_by_the_retry(self):
        """Linear's limit, or the gateway ending, between lifting the Stop and moving the work to the new session."""
        self.scoped()
        task_id = await self.stopped_work()
        redelegated = self.delegation("session-2", at=time.time() + 2)
        with patch.object(self.bridge.store, "adopt_session", side_effect=RateLimited(time.time() + 1)):
            with self.assertRaises(LinearError):
                await self.ingest(redelegated, "redelegated")
        self.assertEqual((self.bridge.store.get(ISSUE)["owner_ref"], self.board.get(task_id).status), ("session-1", "ready"))
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.inbox_status("redelegated"), "imported")
        self.assertEqual((self.assert_one_owner(), self.board.get(task_id).status), (task_id, "ready"))
        self.assertEqual(self.bridge.store.get(ISSUE)["owner_ref"], "session-2")
        self.assertEqual({kind for kind, _ in self.activities("session-2")}, {"thought"})  # it stays open for the work

    async def test_one_failed_read_never_turns_a_mention_into_a_resume(self):
        """A mention keeps a Stop and is saved as a note, whichever of its reads Linear fails; the retry saves it."""
        self.scoped()
        task_id = await self.stopped_work()
        real, said = self.authority.transport, []
        for basis in ("agent_session", "issue_creator"):
            for failing in range(1, 30):
                self.scoped(basis=basis)
                reads = []

                def transport(url, body, headers):
                    reads.append(body)
                    return (503, {}, b"{}") if len(reads) == failing else real(url, body, headers)
                name = f"{basis}-{failing}"
                said.append(f"@agent keep this stopped please ({name})")
                comment = {"id": f"comment-{name}", "body": said[-1], "userId": USER, "issueId": ISSUE}
                self.inbox.enqueue(self.route, name, json.dumps(
                    self.session_event(name, comment=comment, at=time.time() + 2)).encode())
                with self.subTest(name), patch.object(self.bridge.api, "transport", transport):
                    self.bridge.drain_ingress(self.inbox.database, retry_now=True)
                    self.bridge.drain_ingress(self.inbox.database, retry_now=True)
                    self.assertEqual((self.inbox_status(name), self.board.get(task_id).status), ("imported", "blocked"))
                    self.assertEqual(self.comments(task_id)[-1], said[-1])
                if len(reads) < failing:
                    break  # every read of this mention has failed once
            self.assertGreater(failing, 4)
        self.assertEqual((self.comments(task_id), self.bridge.store.get(ISSUE)["owner_ref"]), (said, "session-1"))

    async def test_an_old_plan_or_chat_reply_the_store_could_not_settle_is_never_posted(self):
        """Opening the store settles both unsent. If the database is locked just then, sending refuses them instead."""
        await self.ingest(self.delegation())
        task_id, store = self.assert_one_owner(), self.bridge.store
        rows = {"plan": ("comment", {"task_id": task_id, "body": "OLD PLAN", "native_plan_section": {"steps": []}}),
                "reply": ("activity", {"session_id": "session-1", "native_reply_version": 1, "content_action": True,
                                       "unlinked_content": True, "requester_sessions": {ISSUE: "session-1"},
                                       "content": {"type": "response", "body": "OLD REPLY"}})}
        with store._tx() as db:
            for row_id, (kind, payload) in rows.items():
                db.execute("INSERT INTO outbox (id, kind, payload, next_at) VALUES (?, ?, ?, 0)", (row_id, kind, json.dumps(
                    {"issue_id": ISSUE, "write_started": False, "enqueued_at": 1, **payload})))
        settle = Store._retire_unsent

        class Locked:
            def __init__(self, db):
                self.db = db

            def execute(self, sql, *args):
                if sql.startswith("UPDATE outbox"):
                    raise sqlite3.OperationalError("database is locked")
                return self.db.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(self.db, name)

        with (patch.object(Store, "_retire_unsent", staticmethod(lambda db: settle(Locked(db)))),
              self.assertLogs(level="WARNING") as logs):
            self.bridge.store = Store(store.path)
        self.assertTrue([line for line in logs.output if "reason=retired_unsettled" in line and "OperationalError" in line], logs.output)
        self.assertEqual({self.bridge.store.outbox_row(row_id)["state"] for row_id in rows}, {"pending"})
        self.assertNotIn("OLD REPLY", self.said("session-1"))  # flushes the queue
        self.assertFalse([c for c in self.authority.comment_records.values() if "OLD PLAN" in c["body"]])
        self.assertEqual([(row["state"], row["payload"]["applied"]) for row in map(self.bridge.store.outbox_row, rows)], [("sent", 0)] * 2)

    async def test_a_staged_task_with_no_redelivery_is_released_by_the_service_loop(self):
        from hermes_fleet_linear_plugin.bridge import TASK_BODY
        stamp = time.time() * 1000
        task = self.board.create(title="OPS-1: Count lines of code per directory", created_by="linear",
                                 body=TASK_BODY.format(ident="OPS-1", url="", context="Count the lines."),
                                 idempotency_key=f"linear:{ISSUE}", completion_contract="local-only", hold="unassigned")
        self.bridge.store.native_intent_prepare(f"create:{ISSUE}", {
            "kind": "create", "issue_id": ISSUE, "profile": "default", "board": "default",
            "external_key": f"linear:{ISSUE}", "title": task.title, "body": task.body, "created_by": "linear",
            "completion_contract": "local-only", "source_ms": stamp, "parked": True, "hold": "unassigned"})
        self.assertTrue(self.bridge.store.bind_native(ISSUE, task.id, "default", "default", owner_ref="session-1",
                                                      completion_scope=Bridge._completion_scope(self.board, task, "outcome"),
                                                      at=stamp))
        self.bridge.store.native_intent_settle(f"create:{ISSUE}", {"state": "applied", "task_id": task.id})
        self.authority.sessions["session-1"] = {"id": "session-1", "issue": {"id": ISSUE}, "creator": {"id": USER},
                                                "appUser": {"id": VIEWER}}
        restarted = Bridge(Store(self.home / "linear.db"), self.authority.api(scope=None), self.board, profile="default")
        restarted.recover(None)  # the service's first pass after a restart
        self.assertEqual(self.history(task.id), ["created", "assigned"])
        self.assertEqual(self.board.get(task.id).status, "ready")

    async def test_start_failure_explains_the_wait_once_and_the_retry_starts_one_task(self):
        event = self.delegation()
        with patch.object(self.board, "discover", side_effect=OSError("board is locked")), \
                self.assertLogs("hermes_plugins.linear", logging.WARNING) as logs:
            with self.assertRaises(LinearError):
                await self.ingest(event, "held")
        self.assertEqual(self.tasks(), [])
        self.assertEqual(self.inbox_status("held"), "pending")  # retried by the inbox, never dropped
        said = self.said("session-1")
        self.assertEqual(said, ["Got it. Checking the issue and any existing work now; updates will appear here.",
                                "This work couldn't start yet. The agent retries on its own and updates appear here; "
                                "nothing is running yet."])
        self.assertTrue(any("action=session.admit outcome=held reason=admission_failed" in line for line in logs.output),
                        logs.output)
        # The retry starts the one task; neither the acknowledgment nor the wait is repeated.
        await self.ingest(event, "held")
        self.assertEqual(len(self.tasks()), 1)
        said = self.said("session-1")
        self.assertEqual(sum("couldn't start yet" in body for body in said), 1)
        self.assertEqual(sum(body.startswith("Got it.") for body in said), 1)
        wait = self.bridge.store.outbox_row(stable_uuid4("native-delegation-wait", "default", ISSUE, "session-1"))
        self.assertEqual(wait["state"], "sent")

    def age_delivery(self, delivery_id, *, attempts, seconds):
        """The inbox's own retry bookkeeping for a delivery tried ``attempts`` times over ``seconds``."""
        with self.inbox._connect() as db:
            db.execute("UPDATE deliveries SET attempts=?, received_at=? WHERE delivery_id=?",
                       (attempts, time.time() - seconds, delivery_id))

    async def test_a_board_lock_at_start_is_retried_then_parked_with_one_notice(self):
        # HF-917 (plan review point 8): a 0.1 s board read timeout used to answer the person with a final
        # "couldn't safely act" and consume the delegation. It is transient: the inbox retries it.
        from hermes_fleet_linear_plugin.api import LinearError
        locked = LinearError("Existing native history is unavailable; inspect it before admitting replacement work",
                             retryable=False)
        event = self.delegation()
        with patch.object(self.board, "discover", side_effect=locked):
            with self.assertRaises(LinearError):
                await self.ingest(event, "locked")
        self.assertEqual(self.inbox_status("locked"), "pending")
        self.assertEqual(self.tasks(), [])
        self.assertEqual(self.said("session-1"), [
            "Got it. Checking the issue and any existing work now; updates will appear here.",
            "This work couldn't start yet. The agent retries on its own and updates appear here; nothing is running yet."])
        # The lock clears: the next try starts the one task, and nobody was told it had failed.
        await self.ingest(event, "locked")
        self.assertEqual(self.inbox_status("locked"), "imported")
        self.assertEqual(len(self.tasks()), 1)
        self.assertFalse(any("couldn't safely act" in body for body in self.said("session-1")))

    async def test_a_start_held_for_ten_minutes_is_parked_and_said_once(self):
        from hermes_fleet_linear_plugin.api import LinearError
        locked = LinearError("Existing native history is unavailable; inspect it before admitting replacement work",
                             retryable=False)
        event = self.delegation()
        with patch.object(self.board, "discover", side_effect=locked):
            with self.assertRaises(LinearError):
                await self.ingest(event, "stuck")
            # Four tries, but the first was only seconds ago: still retried.
            self.age_delivery("stuck", attempts=4, seconds=30)
            with self.assertRaises(LinearError):
                await self.ingest(event, "stuck")
            self.assertEqual(self.inbox_status("stuck"), "pending")
            # Ten minutes and five tries later it is set aside for an operator, and the person is told once.
            self.age_delivery("stuck", attempts=4, seconds=601)
            await self.ingest(event, "stuck")
        self.assertEqual(self.inbox_status("stuck"), "failed")
        self.assertEqual(self.tasks(), [])
        said = self.said("session-1")
        self.assertEqual(sum("still couldn't start" in body for body in said), 1, said)
        self.assertIn("Delegate the issue again", said[-1])
        # Doing what it says starts the one task.
        await self.ingest(self.delegation("session-2", at=time.time()), "again")
        self.assertEqual(self.inbox_status("again"), "imported")
        self.assertEqual(len(self.tasks()), 1)

    async def test_a_delegation_reassigned_while_it_starts_is_answered_once_and_consumed(self):
        # Decided, not transient: the delegate changed between the start's first read and its re-read.
        discover = self.board.discover
        def reassigned_meanwhile(issue):
            self.authority.issues[ISSUE]["delegate"] = {"id": "another-agent"}
            return discover(issue)
        with patch.object(self.board, "discover", side_effect=reassigned_meanwhile):
            delivery = await self.ingest(self.delegation(), "reassigned-meanwhile")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.tasks(), [])
        said = self.said("session-1")
        self.assertEqual(said[-1], "Not starting: this issue is closed or assigned elsewhere.")
        self.assertFalse(any("couldn't start yet" in body for body in said), said)

    async def test_a_stop_before_the_start_is_answered_once_and_consumed(self):
        self.allowed.add("*")  # only an open list lets this app start untracked work by itself
        # Decided: a Stop pressed before the work existed holds it. The answer is final for both a
        # person's delegation and this app's own creator-less session.
        from hermes_fleet_linear_plugin.bridge import event_ms
        event = self.session_event("automation-session", creator=None)
        self.bridge.store.record_unbound_stop(ISSUE, event_ms(event) + 1000, session_id="automation-session",
                                              activity_id="early-stop", actor=USER)
        delivery = await self.ingest(event, "stopped-first")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.tasks(), [])
        self.assertEqual(self.said("automation-session"),
                         ["Not started: a Stop came in while the task was being set up. Ask the agent to resume when ready."])

    async def test_redelegation_after_finished_work_reaches_the_agent_instead_of_a_dead_end(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.finish(task_id)
        await self.ingest(self.delegation("session-2"), "redelegated")
        self.assertEqual(self.activities("session-2")[-1][0], "response")
        self.assertEqual(self.tasks(), [task_id])

    async def test_retried_session_linked_to_existing_board_work_answers_once(self):
        issue = self.authority.issues[ISSUE]
        existing = self.board.create(title="OPS-1: earlier task", created_by="chat",
                                     body=f"Linear issue OPS-1: {issue['url']}\nCount the directories.")
        event = self.delegation()
        for delivery in ("first", "retry-1", "retry-2"):
            await self.ingest(event, delivery)
        self.assertEqual(self.tasks(), [existing.id])
        said = self.said("session-1")
        self.assertEqual(sum(body.startswith("Linked to the agent's existing task") for body in said), 1, said)
        self.assertFalse(any("nothing new was started." in body and not body.startswith("Linked") for body in said), said)

    async def test_rate_limit_wait_says_so_in_plain_words(self):
        # Linear answers the session reads, then rate-limits the admission's own reads.
        with patch.object(self.bridge, "_start", side_effect=RateLimited(time.time() + 60)):
            with self.assertRaises(LinearError):
                await self.ingest(self.delegation(), "limited")
        self.assertEqual(self.tasks(), [])
        wait = self.bridge.store.outbox_row(stable_uuid4("native-delegation-wait", "default", ISSUE, "session-1"))
        self.assertEqual(wait["payload"]["content"]["body"],
                         "Linear is limiting requests right now, so this work hasn't started yet. The agent retries on "
                         "its own and updates appear here; nothing is running yet.")
        # Once Linear answers again the queued wait is published with the rest of the outbox.
        self.assertIn(wait["payload"]["content"]["body"], self.said("session-1"))

    async def test_closed_or_reassigned_delegation_is_answered_without_a_model_turn(self):
        self.authority.issues[ISSUE]["delegate"] = {"id": "another-agent"}
        delivery = await self.ingest(self.delegation(), "reassigned")
        self.assertEqual(self.tasks(), [])
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.said("session-1")[-1], "Not starting: this issue is closed or assigned elsewhere.")

    async def test_refused_creatorless_delegation_is_answered_once_and_not_retried(self):
        self.allowed.add("*")  # only an open list lets this app start untracked work by itself
        # A refusal is a final answer: the delivery is consumed, not retried every 15 minutes
        # for a day with another refusal each time.
        self.authority.issues[ISSUE]["delegate"] = {"id": "another-agent"}
        delivery = await self.ingest(self.session_event("session-2", creator=None), "refused-creatorless")
        self.assertEqual(self.inbox_status(delivery), "imported")
        self.assertEqual(self.tasks(), [])
        self.assertEqual(self.said("session-2"), ["Not starting: this issue is closed or assigned elsewhere."])

    async def test_issue_delegated_to_this_app_logs_that_a_session_is_awaited(self):
        # HF-613: Linear sent the Issue create (delegate = this app) but never the Agent Session.
        event = {"type": "Issue", "action": "create", "createdAt": datetime.now(timezone.utc).isoformat(),
                 "webhookTimestamp": int(time.time() * 1000), "actor": {"id": USER},
                 "data": {"id": ISSUE, "delegateId": VIEWER}}
        with self.assertLogs("hermes_plugins.linear", logging.INFO) as logs:
            self.bridge.handle_webhook(event)
        self.assertTrue(any("reason=delegated_awaiting_session" in line for line in logs.output), logs.output)
        self.assertEqual(self.tasks(), [])

    # -- a person closing the issue in Linear ends its unfinished work (HF-917; live HF-912) -----------
    LINEAR_TYPES = {"Canceled": "canceled", "Duplicate": "duplicate", "Done": "completed", "Todo": "unstarted"}
    CLOSED_NOTICE = ("Closed in Linear ({state}): the agent stopped this work and archived its task unfinished. "
                     "Reopen the issue and delegate it again to start fresh work.")

    def move_in_linear(self, name, *, actor=USER):
        """A person moves the issue to ``name`` in Linear; this is the Issue update webhook Linear sends."""
        issue = self.authority.issues[ISSUE]
        before = issue["state"]["id"]
        issue["state"] = {"id": f"state-{name.lower()}", "name": name, "type": self.LINEAR_TYPES[name]}
        issue["updatedAt"] = datetime.now(timezone.utc).isoformat()
        return {"type": "Issue", "action": "update", "createdAt": issue["updatedAt"],
                "webhookTimestamp": int(time.time() * 1000), "actor": {"id": actor},
                "data": {"id": ISSUE, "stateId": issue["state"]["id"], "state": dict(issue["state"]),
                         "updatedAt": issue["updatedAt"]},
                "updatedFrom": {"stateId": before}}

    def closed_in_linear(self, name, *, actor=USER):
        self.bridge.handle_webhook(self.move_in_linear(name, actor=actor))

    async def delegated_and_running(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            run = kb.claim_task(conn, task_id, claimer="native-test-worker").current_run_id
        self.reconcile()
        self.assertEqual(self.authority.state(), "In Progress")
        return task_id, run

    def closing_comment(self, state):
        return f"Archived because the Linear issue was closed as {state}: this work was stopped, not completed."

    async def test_a_canceled_issue_ends_its_parked_work_and_writes_no_status_to_linear(self):
        # Live HF-912: Canceled in Linear at 11:29, and its task was still blocked three hours later. The
        # bridge only reported Kanban to Linear; closing the issue never reached its native work.
        task_id, run = await self.delegated_and_running()
        with self.board.conn() as conn:
            self.assertTrue(kb.block_task(conn, task_id, reason="Which database should the counts use?",
                                          kind="needs_input", expected_run_id=run))
        self.reconcile()
        self.assertEqual(self.authority.state(), "Blocked")
        writes, said = list(self.authority.state_writes), self.activities("session-1")
        self.closed_in_linear("Canceled")
        self.assertEqual(self.board.get(task_id).status, "archived")  # never completed: that would claim a delivery
        self.assertEqual(self.history(task_id)[-3:], ["blocked", "commented", "archived"])
        self.assertEqual(self.history(task_id).count("blocked"), 1)  # parked already: no run left to stop
        self.assertEqual(self.comments(task_id), [self.closing_comment("Canceled")])  # the reason, on the task
        self.reconcile()
        self.assertEqual(self.authority.state(), "Canceled")  # the person's state stands
        self.assertEqual(self.authority.state_writes, writes)  # no status written back to Linear
        self.assertEqual(self.activities("session-1")[len(said):],
                         [("response", self.CLOSED_NOTICE.format(state="Canceled"))])

    async def test_a_canceled_issue_stops_the_running_worker_then_archives_its_task(self):
        task_id, run = await self.delegated_and_running()
        writes = list(self.authority.state_writes)
        self.closed_in_linear("Canceled")
        events = self.board.history(task_id, 0)
        self.assertEqual([event.kind for event in events][-3:], ["blocked", "commented", "archived"])
        # A Linear Stop's own native path: the block fenced on the live run, so that run ends and its worker exits.
        stop = events[-3]
        self.assertEqual((stop.run_id, stop.payload["reason"]),
                         (run, "linear: stopped by closing the issue in Linear (Canceled)"))
        with self.board.read_conn() as conn:
            self.assertEqual(conn.execute("SELECT outcome FROM task_runs WHERE id=?", (run,)).fetchone()[0], "blocked")
        self.assertEqual(self.board.get(task_id).status, "archived")
        self.reconcile()
        self.assertEqual(self.authority.state(), "Canceled")
        self.assertEqual(self.authority.state_writes, writes)

    # Live, after HF-917 R1: Linear's GitHub integration set Done 1-2 s after a linked PR merged, attributed to
    # whoever merged it, and that Done stopped and archived the worker mid deploy and smoke check. A Done, set
    # by anyone, never touches native work; only Canceled or Duplicate end it.
    MERGER = "github-merger"  # Linear attributes the integration's Done to the GitHub user who merged

    async def work_in(self, status):
        task_id, run = await self.delegated_and_running()
        with self.board.conn() as conn:
            if status == "review":
                self.assertTrue(kb.request_review(conn, task_id, summary="Implementation ready for review",
                                                  reviewer="default", expected_run_id=run))
            elif status == "scheduled":
                self.assertTrue(kb.schedule_task(conn, task_id, reason="Waiting for the scheduled time",
                                                 expected_run_id=run))
        self.reconcile()
        self.assertEqual(self.board.get(task_id).status, status)
        return task_id

    def assert_done_leaves_the_work_alone(self, task_id, done):
        task, history, comments = self.board.get(task_id), self.history(task_id), self.comments(task_id)
        writes, said = list(self.authority.state_writes), self.activities("session-1")
        records, thread = len(self.authority.activity_records), list(self.authority.comments.get(ISSUE, []))
        done()
        for _ in range(2):  # and the safety net's next full reads
            self.bridge.recheck(force=True)
            self.reconcile()
        after = self.board.get(task_id)
        self.assertEqual((after.status, after.current_run_id), (task.status, task.current_run_id))
        self.assertEqual(self.history(task_id), history)  # no block, no comment, no archive
        self.assertEqual(self.comments(task_id), comments)
        self.assertFalse(self.bridge.closed_in_linear(ISSUE, task_id))
        self.assertEqual(self.authority.state(), "Done")  # Linear keeps the Done
        # Nothing written to Linear: no state, no activity, no comment.
        self.assertEqual(self.authority.state_writes, writes)
        self.assertEqual(self.activities("session-1"), said)
        self.assertEqual(len(self.authority.activity_records), records)
        self.assertEqual(self.authority.comments.get(ISSUE, []), thread)

    def done_by_webhook(self):
        event = self.move_in_linear("Done", actor=self.MERGER)
        self.bridge.handle_webhook(event)
        # A later edit whose data still carries the Done, with no state change, is no closing hint either.
        self.bridge.handle_webhook({**event, "updatedFrom": {"title": "Old title"}})

    def done_unreported(self):
        """Linear set Done but its webhook never arrived: only the recheck's batch read sees it."""
        self.authority.issues[ISSUE]["state"] = {"id": "state-done", "name": "Done", "type": "completed"}

    async def test_done_from_a_pr_merge_never_stops_running_work(self):
        task_id = await self.work_in("running")
        self.assert_done_leaves_the_work_alone(task_id, self.done_by_webhook)

    async def test_done_seen_only_by_the_recheck_never_stops_running_work(self):
        task_id = await self.work_in("running")
        self.assert_done_leaves_the_work_alone(task_id, self.done_unreported)

    async def test_done_from_a_pr_merge_leaves_work_in_review_alone(self):
        task_id = await self.work_in("review")
        self.assert_done_leaves_the_work_alone(task_id, self.done_by_webhook)

    async def test_done_seen_only_by_the_recheck_leaves_work_in_review_alone(self):
        task_id = await self.work_in("review")
        self.assert_done_leaves_the_work_alone(task_id, self.done_unreported)

    async def test_done_from_a_pr_merge_leaves_scheduled_work_alone(self):
        task_id = await self.work_in("scheduled")
        self.assert_done_leaves_the_work_alone(task_id, self.done_by_webhook)

    async def test_done_seen_only_by_the_recheck_leaves_scheduled_work_alone(self):
        task_id = await self.work_in("scheduled")
        self.assert_done_leaves_the_work_alone(task_id, self.done_unreported)

    async def test_a_duplicate_issue_stops_the_running_worker_then_archives_its_task(self):
        task_id, run = await self.delegated_and_running()
        writes = list(self.authority.state_writes)
        self.closed_in_linear("Duplicate")
        events = self.board.history(task_id, 0)
        self.assertEqual([event.kind for event in events][-3:], ["blocked", "commented", "archived"])
        self.assertEqual((events[-3].run_id, events[-3].payload["reason"]),
                         (run, "linear: stopped by closing the issue in Linear (Duplicate)"))
        self.assertEqual(self.comments(task_id), [self.closing_comment("Duplicate")])
        self.reconcile()
        self.assertEqual(self.authority.state(), "Duplicate")
        self.assertEqual(self.authority.state_writes, writes)
        self.assertEqual(self.activities("session-1")[-1], ("response", self.CLOSED_NOTICE.format(state="Duplicate")))

    async def test_a_cancel_no_webhook_reported_is_applied_by_the_recheck(self):
        task_id, run = await self.delegated_and_running()
        self.authority.issues[ISSUE]["state"] = {"id": "state-canceled", "name": "Canceled", "type": "canceled"}
        self.bridge.recheck(force=True)
        events = self.board.history(task_id, 0)
        self.assertEqual([event.kind for event in events][-3:], ["blocked", "commented", "archived"])
        self.assertEqual(events[-3].run_id, run)
        self.assertEqual(self.comments(task_id), [self.closing_comment("Canceled")])

    async def test_done_from_this_apps_own_closeout_leaves_the_finished_work_alone(self):
        task_id, run = await self.delegated_and_running()
        with self.board.conn() as conn:
            self.assertTrue(kb.complete_task(conn, task_id, expected_run_id=run, result="Counted every directory."))
        self.reconcile()
        self.assertEqual(self.authority.state(), "Done")  # this app's closeout after the native completion
        history = self.history(task_id)
        echo = self.move_in_linear("Done", actor=VIEWER)
        self.bridge.handle_webhook(echo)  # that write echoing back
        self.bridge.handle_webhook({**echo, "actor": {"id": USER}})  # a person's later edit of the closed issue
        self.bridge.recheck(force=True)  # and the next full recheck
        self.reconcile()
        self.assertEqual(self.board.get(task_id).status, "done")
        self.assertEqual(self.history(task_id), history)
        self.assertEqual(self.comments(task_id), [])

    async def test_a_redelivered_close_webhook_or_a_later_recheck_does_nothing_more(self):
        task_id, _ = await self.delegated_and_running()
        event = self.move_in_linear("Canceled")
        self.bridge.handle_webhook(event)
        history, comments, said = self.history(task_id), self.comments(task_id), self.activities("session-1")
        self.assertEqual(history[-1], "archived")
        for _ in range(2):
            self.bridge.handle_webhook(event)  # the same delivery again
            self.bridge.recheck(force=True)  # and the safety net's next read
            self.reconcile()
        self.assertEqual(self.history(task_id), history)
        self.assertEqual(self.comments(task_id), comments)
        self.assertEqual(self.activities("session-1"), said)
        self.assertEqual([body for _, body in said if body.startswith("Closed in Linear")],
                         [self.CLOSED_NOTICE.format(state="Canceled")])
        self.assertEqual(self.authority.state(), "Canceled")

    async def test_a_close_interrupted_before_its_archive_is_finished_by_the_next_recheck(self):
        task_id, _ = await self.delegated_and_running()
        before = len(self.activities("session-1"))
        with patch.object(Kanban, "archive", side_effect=LinearError("board locked for a moment")):
            self.closed_in_linear("Canceled")
        self.assertEqual(self.board.get(task_id).status, "blocked")  # its run stopped; the archive is still to come
        self.bridge.recheck(force=True)
        self.assertEqual(self.board.get(task_id).status, "archived")
        self.assertEqual(self.history(task_id).count("blocked"), 1)  # stopped once
        self.assertEqual(self.comments(task_id), [self.closing_comment("Canceled")])  # its reason, once
        self.assertEqual(self.activities("session-1")[before:],
                         [("response", self.CLOSED_NOTICE.format(state="Canceled"))])

    async def test_a_session_closed_in_linear_ends_with_one_response_not_thinking(self):
        # Live HF-923: Canceled in Linear stopped and archived the work, but the session's last activity was a
        # thought, so Linear showed "Thinking..." forever. A response ends it, once, whatever is redelivered.
        task_id, _ = await self.delegated_and_running()
        before = len(self.activities("session-1"))
        event = self.move_in_linear("Canceled")
        self.bridge.handle_webhook(event)
        self.assertEqual(self.board.get(task_id).status, "archived")
        closing = self.activities("session-1")[before:]
        self.assertEqual(closing, [("response", self.CLOSED_NOTICE.format(state="Canceled"))])
        for _ in range(2):  # the same webhook again, and the safety net's next reads
            self.bridge.handle_webhook(event)
            self.bridge.recheck(force=True)
            self.reconcile()
        self.assertEqual(self.activities("session-1")[before:], closing)
        self.assertEqual(self.activities("session-1")[-1][0], "response")  # the session is no longer active
        # Delivered as an ordinary final answer: sent once, never held or turned into a lifecycle repair.
        rows = [self.bridge.store.outbox_row(row_id) for row_id in self.close_rows("session-1")]
        self.assertEqual([row["state"] for row in rows if row["payload"]["content"]["body"] == closing[0][1]], ["sent"])
        self.assertFalse(any(row.get("hold_reason") or row["payload"].get("lifecycle_repair_of") for row in rows), rows)

    def close_rows(self, session):
        with self.bridge.store._tx() as db:
            return [row[0] for row in db.execute(
                "SELECT id FROM outbox WHERE json_extract(payload, '$.session_id')=? AND "
                "json_extract(payload, '$.content.type')='response'", (session,))]

    async def test_a_note_on_live_work_still_gets_a_thought_after_the_close_change(self):
        task_id, _ = await self.delegated_and_running()
        before = len(self.activities("session-1"))
        await self.ingest(self.prompt("session-1", "note-live", "Use the staging copy."), "note-live")
        self.assertEqual(self.activities("session-1")[before:],
                         [("thought", "Got it. Your note was passed to the agent working on this; it reads it at its next step.")])
        self.assertEqual(self.board.get(task_id).status, "running")

    async def test_work_archived_on_the_board_with_no_outcome_ends_its_session_with_a_response(self):
        # Archived by an operator, unfinished: nothing more runs, so the session must not show "Thinking..."
        # forever. The issue thread stays quiet (#262); only the session is answered.
        task_id, _ = await self.delegated_and_running()
        before, comments = len(self.activities("session-1")), list(self.authority.comments.get(ISSUE, []))
        with self.board.conn() as conn:
            self.assertTrue(kb.archive_task(conn, task_id))
        for _ in range(2):
            self.reconcile()
            self.bridge.recheck(force=True)
        self.assertEqual(self.activities("session-1")[before:],
                         [("response", "The agent's task was archived before it finished, so no more work runs on it.")])
        self.assertEqual(self.authority.comments.get(ISSUE, []), comments)

    async def test_delegating_again_after_its_finished_task_was_deleted_starts_one_new_task(self):
        # HF-924: a finished binding is closed and no longer rechecked, and the recheck was what retired a
        # binding whose task was deleted (``hermes kanban gc``). The next delegation frees the issue itself.
        await self.ingest(self.delegation())
        old = self.assert_one_owner()
        with self.board.conn() as conn:
            kb.claim_task(conn, old, claimer="native-test-worker")
            self.assertTrue(kb.complete_task(conn, old, result="Verified investigation found the precise bounded outcome"))
        self.reconcile()
        with self.board.conn() as conn:
            kb.create_task(conn, title="Unrelated work", assignee="default")  # a board with tasks: a real deletion
            self.assertTrue(kb.delete_task(conn, old))
        self.closed_in_linear("Todo")  # its Done moved the issue to a closed state: a person reopens it first
        delivery = await self.ingest(self.delegation("session-2", at=time.time() + 2), "redelegated")
        self.assertEqual(self.inbox_status(delivery), "imported")
        with self.board.conn() as conn:
            keyed = [row[0] for row in conn.execute("SELECT id FROM tasks WHERE idempotency_key=?", (f"linear:{ISSUE}",))]
        self.assertEqual(len(keyed), 1, keyed)
        self.assertEqual(self.bridge.store.get(ISSUE)["task_id"], keyed[0])
        self.assertEqual(self.history(keyed[0]), ["created", "assigned"])

    async def test_reopening_a_canceled_issue_and_delegating_it_again_starts_one_new_task(self):
        await self.ingest(self.delegation())
        old = self.assert_one_owner()
        self.closed_in_linear("Canceled")
        self.assertEqual(self.board.get(old).status, "archived")
        self.closed_in_linear("Todo")  # reopened: nothing to stop
        delivery = await self.ingest(self.delegation("session-2", at=time.time() + 2), "redelegated")
        self.assertEqual(self.inbox_status(delivery), "imported")
        def keyed():
            with self.board.conn() as conn:
                return {row[0]: row[1] for row in conn.execute(
                    "SELECT id, status FROM tasks WHERE idempotency_key=?", (f"linear:{ISSUE}",))}
        new = next((task for task in keyed() if task != old), None)
        self.assertEqual(keyed(), {old: "archived", new: "ready"})  # Core's key lookup skips the archived task
        self.assertEqual(self.history(new), ["created", "assigned"])
        row = self.bridge.store.get(ISSUE)
        self.assertEqual((row["task_id"], row["owner_ref"]), (new, "session-2"))
        self.assertTrue(self.said("session-2")[-1].startswith("On it"), self.said("session-2"))
        # The same delegation redelivered starts no third task.
        await self.ingest(self.delegation("session-2", at=time.time() + 2), "redelegated-again")
        self.assertEqual(keyed(), {old: "archived", new: "ready"})
        self.assertEqual(sorted(self.tasks()), sorted([old, new]))  # SELECT order follows random task ids

    async def test_work_on_from_chat_after_a_canceled_issue_is_reopened_starts_fresh_work(self):
        old = self.work_on()
        self.closed_in_linear("Canceled")
        self.assertEqual(self.board.get(old).status, "archived")
        refused = json.loads(chat.handle(self.bridge, {"action": "work_on", "issue": ISSUE}, self.chat_context()))
        self.assertFalse(refused["ok"], refused)  # still closed: nothing starts
        self.closed_in_linear("Todo")
        new = self.work_on()
        self.assertNotEqual(new, old)
        self.assertEqual((self.board.get(old).status, self.board.get(new).status), ("archived", "ready"))
        self.assertEqual(self.bridge.store.get(ISSUE)["task_id"], new)

    # -- a request is never dropped, and an answer is never untrue -------------
    def finish(self, task_id, result="Counted every directory."):
        with self.board.conn() as conn:
            claim = kb.claim_task(conn, task_id, claimer="native-test-worker")
            self.assertTrue(kb.complete_task(conn, task_id, expected_run_id=claim.current_run_id, result=result))
        self.reconcile()

    async def test_an_unreadable_linear_keeps_every_kind_of_request_until_it_answers(self):
        task_id = self.work_on()
        await self.ingest(self.session_event("echo-session", creator=None), "own-echo")
        for final in (LinearError("GraphQL error", retryable=False), LinearError("Linear unreachable")):
            for name, event in (("delegation", self.delegation("session-9")), ("note", self.prompt("echo-session", "n1", "Use blue.")),
                                ("stop", self.prompt("echo-session", "s1", "Stop", signal="stop"))):
                with self.subTest(name), patch.object(self.bridge.api, "agent_session", side_effect=final):
                    with self.assertRaises(LinearError):
                        await self.ingest(event, f"{name}-{final.retryable}")
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.comments(task_id), ["Use blue."])
        self.assertEqual(self.board.get(task_id).status, "blocked")  # the Stop took effect
        self.assertEqual(self.assert_one_owner(), task_id)

    async def test_an_unverified_stop_is_retried_until_it_stops_the_task(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        with self.board.conn() as conn:
            kb.claim_task(conn, task_id, claimer="native-test-worker")
        with patch.object(self.bridge, "_stop", return_value=False), self.assertRaises(LinearError):
            await self.ingest(self.prompt("session-1", "stop-1", "Stop", signal="stop"), "stop")
        self.assertEqual((self.board.get(task_id).status, self.inbox_status("stop")), ("running", "pending"))
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual((self.board.get(task_id).status, self.inbox_status("stop")), ("blocked", "imported"))

    async def test_a_stop_on_an_issue_given_to_someone_else_is_answered_and_never_stops_later_work(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.authority.issues[ISSUE]["delegate"] = {"id": "another-agent"}
        await self.ingest(self.prompt("session-1", "stop-1", "Stop", signal="stop"), "stop")
        self.assertEqual(self.inbox_status("stop"), "imported")
        self.assertIn("didn't act on this Stop", self.activities("session-1")[-1][1])
        self.assertEqual(self.board.get(task_id).status, "ready")

    async def test_a_stop_from_before_the_work_posts_nothing_when_the_work_is_later_handed_on(self):
        self.authority.sessions["session-0"] = {"id": "session-0", "issue": {"id": ISSUE}, "creator": {"id": USER},
                                                "appUser": {"id": VIEWER}}
        await self.ingest(self.prompt("session-0", "stop-0", "Stop", signal="stop"), "early-stop")
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        said = self.activities("session-0")
        self.authority.issues[ISSUE]["delegate"] = {"id": "another-agent"}
        self.bridge.tick(self.inbox.database)
        self.assertEqual(self.activities("session-0"), said)
        self.assertEqual(self.board.get(task_id).status, "ready")

    async def test_a_message_prepared_but_never_written_is_answered_not_lost(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        comment = {"id": "c1", "body": "@agent use staging", "userId": USER, "issueId": ISSUE}
        requests = {"note": self.prompt("session-1", "n1", "Use blue."),
                    "mention": self.session_event("mention-session", comment=comment)}
        with patch.object(self.board, "comment", side_effect=LinearError("board busy")):
            for name, event in requests.items():
                with self.assertRaises(LinearError):
                    await self.ingest(event, name)
        self.finish(task_id)
        for name, event in reversed(requests.items()):  # the note waits for the mention that arrived with it
            await self.ingest(event, name)
        self.assertEqual(self.comments(task_id), [])
        self.assertIn("your note wasn't passed on", self.activities("session-1")[-1][1])
        self.assertEqual(self.activities("mention-session")[-1][0], "response")

    async def test_a_message_after_the_finished_task_was_archived_says_to_open_a_new_issue(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.finish(task_id)
        with self.board.conn() as conn:
            self.assertTrue(kb.archive_task(conn, task_id))
        await self.ingest(self.prompt("session-1", "n1", "Hello?"), "note")
        self.assertIn("Open a new issue", self.activities("session-1")[-1][1])

    async def test_a_stop_still_works_after_the_delegate_was_removed(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        self.authority.issues[ISSUE]["delegate"] = None
        await self.ingest(self.prompt("session-1", "stop-1", "Stop", signal="stop"), "stop")
        self.assertEqual(self.board.get(task_id).status, "blocked")

    async def test_a_message_sent_before_the_work_started_reaches_its_worker(self):
        with patch.object(self.board, "discover", side_effect=LinearError("board locked", retryable=False)):
            with self.assertRaises(LinearError):
                await self.ingest(self.delegation(), "delegation")
            with self.assertRaises(LinearError):
                await self.ingest(self.prompt("session-1", "n1", "Only count Python files."), "note")
        for _ in range(2):
            self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.comments(self.assert_one_owner()), ["Only count Python files."])
        self.assertEqual(self.inbox_status("note"), "imported")
        self.assertNotIn("response", [kind for kind, _ in self.activities("session-1")])

    async def test_a_message_that_overtakes_its_delegation_waits_a_moment_for_it(self):
        delegation = self.delegation()
        with self.assertRaises(LinearError):
            await self.ingest(self.prompt("session-1", "n1", "Only count Python files."), "note")
        self.assertEqual(self.activities("session-1"), [])
        await self.ingest(delegation, "delegation")
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.comments(self.assert_one_owner()), ["Only count Python files."])

    async def test_a_message_with_no_work_coming_is_answered(self):
        self.delegation()  # its session exists, but nothing ever asked for work on this issue
        self.authority.issues[ISSUE]["delegate"] = None
        await self.ingest(self.prompt("session-1", "n1", "Hello?"), "note")
        self.assertIn("Delegate the issue", self.activities("session-1")[-1][1])

    async def test_a_start_that_keeps_failing_says_so_and_never_promises_a_retry_it_will_not_make(self):
        event = self.delegation()
        with patch.object(self.board, "discover", side_effect=ValueError("bad board")):
            for _ in range(4):
                with self.assertRaises(LinearError):
                    await self.ingest(event, "delegation")
            late = self.bridge.clock() + intake.INTAKE_RETRY_S + 1
            with patch.object(self.bridge, "clock", lambda: late):
                await self.ingest(event, "delegation")
                self.assertEqual(self.activities("session-1")[-1], ("response", intake.START_PARKED))
        self.assertEqual(self.inbox_status("delegation"), "failed")

    async def test_an_older_request_the_work_did_not_come_from_is_answered(self):
        with patch.object(self.board, "discover", side_effect=LinearError("board locked", retryable=False)):
            with self.assertRaises(LinearError):
                await self.ingest(self.delegation("session-1", at=time.time() - 60), "older")
        with self.inbox._connect() as db:
            db.execute("UPDATE deliveries SET status='hold'")
        await self.ingest(self.delegation("session-2"), "newer")
        with self.inbox._connect() as db:
            db.execute("UPDATE deliveries SET status='pending' WHERE delivery_id='older'")
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.bridge.flush()
        self.assertEqual(self.activities("session-1")[-1], ("response", intake.ELSEWHERE))
        self.assert_one_owner()

    async def test_a_mention_that_starts_work_carries_its_words_and_a_redelivery_does_nothing(self):
        comment = {"id": "c1", "body": "@agent count only Python files", "userId": USER, "issueId": ISSUE}
        event = self.session_event("mention-session", comment=comment)
        await self.ingest(event, "mention")
        task_id = self.assert_one_owner()
        self.assertIn("count only Python files", self.board.get(task_id).body)
        again = {**comment, "body": "@agent use staging"}
        event = self.session_event("second-mention", comment=again)
        await self.ingest(event, "noted")
        self.finish(task_id)
        said = self.activities("second-mention")
        await self.ingest(event, "noted-again")
        self.assertEqual((self.activities("second-mention"), self.tasks()), (said, [task_id]))

    async def test_a_message_after_a_closed_issue_reopened_says_how_to_restart(self):
        await self.ingest(self.delegation())
        self.closed_in_linear("Canceled")
        self.closed_in_linear("Todo")
        await self.ingest(self.prompt("session-1", "n1", "Hello?"), "note")
        self.assertIn("Delegate the issue again", self.activities("session-1")[-1][1])

    async def test_a_stop_that_arrives_during_a_long_queue_does_not_wait_for_it(self):
        await self.ingest(self.delegation())
        order = []
        real = intake.take
        def take(bridge, event, *rest):
            order.append(event["agentActivity"]["id"])
            if order == ["n1"]:
                self.inbox.enqueue(self.route, "stop", json.dumps(self.prompt("session-1", "stop-1", "Stop", signal="stop")).encode())
            return real(bridge, event, *rest)
        for name in ("n1", "n2", "n3"):
            self.inbox.enqueue(self.route, name, json.dumps(self.prompt("session-1", name, "Note.")).encode())
        with patch.object(intake, "take", take):
            for _ in range(3):
                self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(order[:2], ["n1", "stop-1"])
        self.assertEqual(sorted(order), ["n1", "n2", "n3", "stop-1"])

    async def test_a_restart_in_the_middle_of_a_request_loses_nothing_and_repeats_nothing(self):
        from hermes_fleet_linear_plugin.bridge import Bridge
        from hermes_fleet_linear_plugin.store import Store
        event = self.delegation()
        with patch.object(self.bridge, "release_parked", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            await self.ingest(event, "interrupted")  # the process dies after the task was created and linked
        self.assertEqual(self.inbox_status("interrupted"), "pending")
        self.bridge = Bridge(Store(self.home / "linear.db"), self.authority.api(scope=None), self.board, profile="default")
        self.bridge.profile_home = self.home
        self.bridge.recover(self.inbox.database)
        self.bridge.drain_ingress(self.inbox.database, retry_now=True)
        self.assertEqual(self.inbox_status("interrupted"), "imported")
        self.assertEqual(self.board.get(self.assert_one_owner()).status, "ready")

    async def test_a_note_older_than_the_last_update_is_still_passed_on(self):
        await self.ingest(self.delegation())
        task_id = self.assert_one_owner()
        set_work(self.bridge.store, ISSUE, last_updated_at=(time.time() + 60) * 1000)
        await self.ingest(self.prompt("session-1", "n1", "Use blue."), "note")
        self.assertEqual(self.comments(task_id), ["Use blue."])


if __name__ == "__main__":
    unittest.main()