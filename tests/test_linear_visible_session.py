"""A person can find a delegated issue's Agent Session from the issue, and see what the worker is doing in it."""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_linear_delegation_entry_scenarios as entry_scenarios
import test_linear_intake_scenarios as intake_scenarios
from test_linear_intake_scenarios import CORE, ISSUE
from hermes_fleet_linear_plugin import diag, presence
from hermes_fleet_linear_plugin.api import LinearError
from hermes_fleet_linear_plugin.bridge import Bridge, NOTE_RESUMED, NOTE_STOPPED
from hermes_fleet_linear_plugin.store import Store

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
class VisibleSession(intake_scenarios.IntakeScenarios):
    # The scenarios these fixtures come from run in their own modules.
    for _name in [name for base in intake_scenarios.IntakeScenarios.__mro__ for name in vars(base) if name.startswith("test_")]:
        locals()[_name] = None

    def threadless(self, session_id="session-1", **fields):
        """What Linear sends since 16 December: the session's address and no thread."""
        event = self.session_event(session_id, **fields)
        event["agentSession"] = {**signed_session(session_id), **event["agentSession"]}
        return event

    def on_issue(self):
        self.bridge.flush()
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

    async def test_a_link_that_cannot_be_saved_never_undoes_the_start(self):
        with patch.object(self.bridge, "_binding_adapter", side_effect=LinearError("unavailable")):
            self.bridge._link_session(signed_session("session-1"), ISSUE)  # no binding yet
        task_id = await self.started()
        self.bridge.store.drop(self.bridge._link_id(ISSUE, "session-1"))
        with patch.object(self.bridge, "_binding_adapter", side_effect=LinearError("unavailable")):
            self.bridge._link_session(signed_session("session-1"), ISSUE)
        self.assertEqual(self.tasks(), [task_id])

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
        self.assertFalse(self.bridge.store.outbox_row(self.bridge._link_id("another-issue", "session-1")))
        self.assertEqual(self.bridge._session_link({"issue_id": "another-issue", "owner_ref": "session-1"}), "")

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
                patch("hermes_fleet_linear_plugin.native_input.register_platform"):
            register(PluginContext(PluginManifest(name="linear", source="user", kind="standalone"),
                                   PluginManager(scope_key=str(self.home))))
        self.assertIn("on_tool_start", VALID_HOOKS)
        self.assertEqual(seen.count("on_tool_start"), 1)


@unittest.skipIf(CORE is not None, f"native upstream source unavailable ({CORE})")
class VisibleSessionWithTheChatOn(entry_scenarios.DelegationEntryScenarios):
    for _name in [name for name in vars(entry_scenarios.DelegationEntryScenarios) if name.startswith("test_")]:
        locals()[_name] = None

    async def test_the_conversation_path_posts_the_same_one_link(self):
        event = self.session_event("session-1")
        event["agentSession"] = {**signed_session("session-1"), **event["agentSession"]}
        await self.ingest(event)
        await self.ingest(event)
        self.reconcile()
        self.assertEqual([c["body"] for c in self.authority.comment_records.values() if "/agent-session/" in c["body"]],
                         [presence.link_note(page("session-1"))])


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
                pass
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
