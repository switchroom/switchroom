"""Who may instruct the agent from Linear: the bridge's one fail-closed rule, and what a refusal may do.

The bridge drains a real inbox against the authoritative Linear fixture, with Core's config stubbed at
``load_config_readonly``. Refused words are a marker string searched for in everything the plugin wrote."""
from __future__ import annotations

import copy
import json
import logging
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from linear_fake_api import load_plugin

load_plugin()
from hermes_fleet_linear_plugin import diag, intake, senders
from hermes_fleet_linear_plugin.api import LinearError
from hermes_fleet_linear_plugin.bridge import Bridge, stable_uuid4
from hermes_fleet_linear_plugin.store import Store
from linear_ingress_fixture import IngressStore, Route
from test_linear_specialist_authorization import Authority, FakeKanban, ISSUE, ORG, SESSION, USER, VIEWER

STRANGER = "stranger-1"
SECRET_WORDS = "PINEAPPLE please do this for me"
REPLY = "Testing only, sorry.\n\n![wave](https://example.test/wave.gif)"
SCOPE = {"all_teams": True, "all_projects": True, "allowed_requester_ids": [USER], "requester_basis": "agent_session"}


TAKE = intake.take


class FailedRead(dict):
    read_error = OSError("synthetic")


class SenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        diag.reset()
        self.addCleanup(diag.reset)
        self.now = [1_800_000_000.0]
        self.authority = Authority()
        self.kanban = FakeKanban()
        self.config = {"platforms": {"linear": {"enabled": True, "allowed_users": [USER]}}}
        module = types.ModuleType("hermes_cli.config")
        module.load_config_readonly = lambda: self.config
        package = types.ModuleType("hermes_cli")
        package.config = module
        hermes_yaml = types.ModuleType("hermes_yaml")
        hermes_yaml.safe_load = json.loads  # these tests write the managed file as JSON
        self.managed = self.home / "managed" / "config.yaml"
        shared = types.ModuleType("gateway.platforms._shared")  # Core's helpers; the real ones run in the scenarios
        shared.platform_gate_env = lambda name: os.environ.get(name, "").strip()
        shared.decode_json_list_literal = lambda raw: json.loads(raw) if isinstance(raw, str) and raw[:1] == "[" else raw
        gateway, platforms = types.ModuleType("gateway"), types.ModuleType("gateway.platforms")
        gateway.platforms, platforms._shared = platforms, shared
        environment = {key: value for key, value in os.environ.items() if key != "LINEAR_ALLOWED_USERS"}
        for patcher in (patch.dict(sys.modules, {"hermes_cli": package, "hermes_cli.config": module, "hermes_yaml": hermes_yaml, "gateway": gateway,
                                                  "gateway.platforms": platforms, "gateway.platforms._shared": shared}),
                        patch.dict(os.environ, environment, clear=True),
                        patch.object(senders, "MANAGED_CONFIG", self.managed),
                        patch.object(senders, "configured", senders.configured_real)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.inbox = self.home / "inbox.db"
        self.producer = IngressStore(self.inbox)
        self.routed = []

    def bridge(self, *, scope=None, message=REPLY, acts=False):
        """``acts``: requests that pass are really handled; otherwise ``routed`` only lists them."""
        bridge = Bridge(Store(self.home / "state.db"), self.authority.api(scope=scope), self.kanban, profile="default",
                        settings={"refusal_message": message} if message is not None else {}, clock=lambda: self.now[0])
        take = TAKE if acts else lambda _bridge, event, *_: self.routed.append(event["test_delivery"]) or True
        patcher = patch.object(intake, "take", take)
        patcher.start()
        self.addCleanup(patcher.stop)
        return bridge

    def event(self, sender=STRANGER, *, action="created", session=SESSION, activity="activity-x", signal=None, body=SECRET_WORDS, first=None):
        """The field shapes Linear really sends (creatorId and creator, userId and user)."""
        person = sender and {"id": sender, "name": "A Person", "email": "person@example.test"}
        opener = person if action == "created" else {"id": USER}
        self.authority.sessions[session] = {"id": session, "issue": {"id": ISSUE, "team": {"id": "team-1", "key": "ABC"},
            "project": None}, "creator": opener and {"id": opener["id"]}, "appUser": {"id": VIEWER}}
        stamp = "2027-01-15T08:00:00.000Z"
        event = {"type": "AgentSessionEvent", "action": action, "createdAt": stamp, "organizationId": ORG,
                 "appUserId": VIEWER, "webhookTimestamp": int(self.now[0] * 1000),
                 "agentSession": {"id": session, "creatorId": opener and opener["id"], "creator": opener, "issueId": ISSUE,
                                  "issue": {"id": ISSUE, "identifier": "ABC-1", "title": body, "description": body}}}
        if action == "created":
            event["agentSession"]["comment"] = {"id": "comment-1", "body": body, "userId": sender}
            if first is not None:  # the session's first activity, when Linear sends one
                event["agentActivity"] = {"id": activity, "agentSessionId": session, "userId": first, "user": {"id": first},
                                          "createdAt": stamp, "content": {"type": "prompt", "body": body}}
            if sender is None:
                del event["agentSession"]["creator"]
        else:
            self.authority.activities[activity] = {"id": activity, "user": person and {"id": sender}, "agentSession": {"id": session}}
            event["agentActivity"] = {"id": activity, "agentSessionId": session, "userId": sender, "user": person, "signal": signal,
                                      "createdAt": stamp, "content": {"type": "prompt", "body": body}}
        return event

    def deliver(self, bridge, delivery, event, *, received=None):
        route = Route("default", "default", "/webhook/default", self.home / "unused", self.inbox)
        self.producer.enqueue(route, delivery, json.dumps({**event, "test_delivery": delivery}).encode())
        with closing(sqlite3.connect(self.inbox)) as db, db:
            db.execute("UPDATE deliveries SET received_at=? WHERE delivery_id=?", (received or self.now[0], delivery))
        bridge.tick(self.inbox)

    def row(self, delivery):
        with closing(sqlite3.connect(self.inbox)) as db:
            return db.execute("SELECT status, attempts FROM deliveries WHERE delivery_id=?", (delivery,)).fetchone()

    def replies(self):
        return [activity for activity in self.authority.activities.values() if "content" in activity]

    def stored(self):
        with closing(sqlite3.connect(self.home / "state.db")) as db:
            return "\n".join(db.iterdump())

    def assert_no_effect(self, bridge):
        self.assertEqual(self.routed, [])
        self.assertEqual((self.kanban.creates, self.kanban.comments, bridge.store.active()), ([], [], []))
        self.assertEqual(bridge.store.pending(), [])
        self.assertFalse([m for m in self.authority.mutations if "agentActivityCreate" not in m], self.authority.mutations)
        self.assertNotIn("PINEAPPLE", self.stored())

    # -- the rule --------------------------------------------------------
    def test_the_list_fails_closed(self):
        def allowed(user=USER, scope=None):
            return senders.allowed(user, own=VIEWER, scope=scope)
        self.assertTrue(allowed())
        for user in (STRANGER, "", None, " " + USER, "*", VIEWER, 7, [USER]):
            self.assertFalse(allowed(user), user)
        for config in ({}, {"platforms": None}, {"platforms": {}}, {"platforms": {"linear": None}},
                       {"platforms": {"linear": {"enabled": True}}}, {"platforms": {"linear": {"allowed_users": []}}},
                       {"platforms": {"linear": {"allowed_users": ["", " "]}}}, {"platforms": {"linear": {"allowed_users": ""}}}):
            self.config = config
            self.assertFalse(allowed(), config)
        for config in (None, FailedRead(self.config), {"platforms": []}, {"platforms": {"linear": "x"}},
                       {"platforms": {"linear": {"allowed_users": {USER: True}}}},
                       {"platforms": {"linear": {"allowed_users": [USER, None]}}}):
            self.config = config
            with self.assertRaises(LinearError) as raised:  # unreadable: the input waits, never passes, never lost
                allowed()
            self.assertTrue(raised.exception.retryable)
        self.config = {"platforms": {"linear": {"allowed_users": json.dumps([USER])}}}  # as `hermes config set` writes it
        self.assertEqual((allowed(), allowed(STRANGER)), (True, False))
        self.config = {"platforms": {"linear": {"enabled": False, "allowed_users": ["*"]}}}  # read with the platform off
        self.assertTrue(allowed(STRANGER))
        self.assertFalse(allowed(VIEWER))  # never this agent's own app, whatever the list says
        self.assertFalse(allowed(STRANGER, scope=SCOPE))  # specialist scope still names exact people
        with patch.dict(os.environ, {"LINEAR_ALLOWED_USERS": f"other, {USER}"}):
            self.assertTrue(allowed())
            self.assertFalse(allowed(STRANGER))  # the environment list replaces the config list, as in Core

    def pin(self, text):
        self.managed.parent.mkdir(exist_ok=True)
        self.managed.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")

    def test_a_pinned_list_cannot_be_widened_from_the_environment_or_the_agents_config(self):
        def allowed(user):
            return senders.allowed(user, own=VIEWER, scope=None)
        def linear(value):
            return {"platforms": {"linear": value}}
        self.config = linear({"allowed_users": ["*"]})
        with patch.dict(os.environ, {"LINEAR_ALLOWED_USERS": "*"}):
            self.assertTrue(allowed(STRANGER), "no managed config: the list is the agent's own, as before")
            self.pin(linear({"allowed_users": [USER]}))
            self.assertEqual((allowed(USER), allowed(STRANGER)), (True, False))
            for nobody in ([], None, ""):
                self.pin(linear({"allowed_users": nobody}))
                self.assertEqual((allowed(USER), allowed(STRANGER)), (False, False), nobody)
            for broken in (linear({"allowed_users": {"a": 1}}), linear({"allowed_users": [1]}), linear({"allowed_users": 7}),
                           linear([USER]), linear(USER), {"platforms": ["linear"]}, {"platforms": USER}, [USER], "{not yaml"):
                self.pin(broken)
                with self.assertRaises(LinearError, msg=broken) as caught:
                    allowed(STRANGER)
                self.assertTrue(caught.exception.retryable)
            for unrelated in ({}, "null", linear({"enabled": True}), linear(None), {"platforms": None}):
                self.pin(unrelated)
                self.assertTrue(allowed(STRANGER), "nothing is pinned")

    def test_an_unreadable_managed_config_holds_the_input_instead_of_using_the_agents_own_list(self):
        self.managed.mkdir(parents=True)  # neither missing nor a file
        with patch.dict(os.environ, {"LINEAR_ALLOWED_USERS": "*"}), self.assertRaises(LinearError) as caught:
            senders.allowed(STRANGER, own=VIEWER, scope=None)
        self.assertTrue(caught.exception.retryable)

    def test_a_missing_or_contradictory_sender_is_nobody(self):
        created, prompted = self.event(USER), self.event(USER, action="prompted")
        self.assertEqual((senders.sender(created), senders.sender(prompted)), (USER, USER))
        created["agentSession"]["creator"] = {"id": STRANGER}
        prompted["agentActivity"]["user"] = {"id": STRANGER}
        self.assertEqual((senders.sender(created), senders.sender(prompted)), ("", ""))
        for broken in ({}, {"action": "prompted", "agentActivity": "x"}, {"action": "created"},
                       {"action": "created", "agentSession": {"creatorId": 5}},
                       {"action": "created", "agentSession": {"creator": {}}}):
            self.assertEqual(senders.sender(broken, VIEWER), "", broken)

    def test_each_real_delivery_shape_names_the_right_sender(self):
        """Counted from the retained inboxes: these are the shapes Linear sends, and the near misses."""
        app = self.event(None, first=VIEWER)  # this app delegating its own chat-started work
        self.assertIsNone(senders.sender(app, VIEWER))
        self.assertEqual(senders.sender(self.event(USER, first=USER), VIEWER), USER)  # a person's delegation
        self.assertEqual(senders.sender(self.event(USER), VIEWER), USER)  # the same, sent without an activity
        self.assertEqual(senders.sender(self.event(STRANGER, action="prompted"), VIEWER), STRANGER)  # not its creator
        def without(*path):
            event = copy.deepcopy(app)
            owner = event
            for key in path[:-1]:
                owner = owner[key]
            del owner[path[-1]]
            return event
        near_misses = {
            "no activity": without("agentActivity"), "no userId": without("agentActivity", "userId"),
            "no user": without("agentActivity", "user"), "no recipient": without("appUserId"),
            "another recipient": {**app, "appUserId": "app-2"},
            "ids disagree": {**app, "agentActivity": {**app["agentActivity"], "user": {"id": STRANGER}}},
            "a stranger's activity": self.event(None, first=STRANGER), "another app's": self.event(None, first="app-2"),
            "an allowed person's activity, no creator": self.event(None, first=USER),
            "allowed creator, another author": self.event(USER, first=STRANGER),
            "allowed creator, app author": self.event(USER, first=VIEWER),
            "a follow-up by this app": {**app, "action": "prompted"},
            "a follow-up nobody wrote": self.event(None, action="prompted")}
        for name, event in near_misses.items():
            expected = VIEWER if name == "a follow-up by this app" else ""  # own app: never allowed
            self.assertEqual(senders.sender(event, VIEWER), expected, name)
        self.assertEqual(senders.sender(app, None), "")  # an unconfigured identity owns nothing
        bridge = self.bridge(scope=None)
        self.config = {"platforms": {"linear": {"allowed_users": ["*"]}}}  # not even an open list, nor tracked work
        bridge.store.bind_native(ISSUE, "task-1", "synthetic", "default", owner_ref="chat", at=0)
        for name, event in near_misses.items():
            with self.assertRaises(senders.SenderRefused) as raised:
                senders.require(bridge, event, self.now[0], 0)
            self.assertFalse(raised.exception.named, name)

    # -- a refusal -------------------------------------------------------
    def test_every_input_from_a_stranger_is_refused_once_with_one_fixed_reply_and_nothing_else(self):
        """The retained live shape: a session the allowed person opened, then a message from someone else."""
        for scope in (None, SCOPE):
            for acts in (True, False):
                for action, signal in (("created", None), ("prompted", None), ("prompted", "stop")):
                    with self.subTest(scope=bool(scope), acts=acts, action=action, signal=signal):
                        self.setUp()
                        bridge = self.bridge(scope=scope, acts=acts)
                        with self.assertLogs("hermes_plugins.linear", "DEBUG") as logs:
                            self.deliver(bridge, "d1", self.event(action=action, signal=signal))
                        self.assertEqual(self.row("d1"), ("imported", 1))  # final: no retry
                        self.assert_no_effect(bridge)
                        [reply] = self.replies()
                        # Only the person who opened the session may end it.
                        self.assertEqual((reply["content"]["type"], reply["content"]["body"]),
                                         ("response" if action == "created" else "thought", REPLY))
                        [line] = [line for line in logs.output if "sender_not_allowed" in line]
                        self.assertIn(f"kind={signal or action}", line)
                        text = "\n".join(logs.output)
                        for private in ("PINEAPPLE", "A Person", "example.test", STRANGER):
                            self.assertNotIn(private, text)
                        self.now[0] += 86_402
                        bridge.tick(self.inbox)
                        self.assertEqual((self.row("d1"), len(self.replies())), (("imported", 1), 1))

    def test_one_reply_per_session_across_repeats_restarts_and_a_lost_answer(self):
        bridge = self.bridge(scope=SCOPE)
        real = bridge.api.create_refusal
        def sent_but_unconfirmed(*args):
            real(*args)
            raise LinearError("Linear unreachable (network error)")
        with patch.object(bridge.api, "create_refusal", side_effect=sent_but_unconfirmed):
            self.deliver(bridge, "d1", self.event(action="prompted"))
        self.assertEqual(len(self.replies()), 1)
        self.now[0] += 61
        bridge = self.bridge(scope=SCOPE)  # a restart: the saved attempt repeats the same activity id
        self.deliver(bridge, "d2", self.event(action="prompted", activity="activity-y"))
        self.deliver(bridge, "d3", self.event("stranger-2", action="prompted", activity="activity-z"))
        self.assertEqual([reply["id"] for reply in self.replies()], [stable_uuid4("refusal", "default", SESSION)])
        self.assertEqual(self.authority.mutations.count(self.authority.mutations[0]), 2)  # the send and its one repeat
        self.deliver(bridge, "d4", self.event(session="session-2"))
        self.assertEqual(len(self.replies()), 2)
        self.assert_no_effect(bridge)

    def test_no_message_configured_or_an_unusable_one_refuses_silently(self):
        for message in (None, "", "   ", 5, "x" * 2001):
            with self.subTest(message=str(message)[:5]):
                self.setUp()
                bridge = self.bridge(message=message)
                self.deliver(bridge, "d1", self.event())
                self.assertEqual((self.row("d1"), self.replies(), self.authority.mutations), (("imported", 1), [], []))

    def test_an_unnamed_sender_or_this_app_itself_gets_no_reply(self):
        bridge = self.bridge()
        contradictory = self.event(USER, action="prompted", activity="activity-y")
        contradictory["agentActivity"]["user"] = {"id": STRANGER}
        for delivery, event in (("d1", self.event(None, action="prompted")), ("d2", contradictory), ("d3", self.event(VIEWER))):
            self.deliver(bridge, delivery, event)
            self.assertEqual(self.row(delivery), ("imported", 1))
        self.assertEqual(self.replies(), [])
        self.assert_no_effect(bridge)

    def test_the_reply_only_goes_to_this_apps_own_session_on_that_issue(self):
        bridge = self.bridge(scope=SCOPE)
        for change in ({"appUser": {"id": "app-2"}}, {"issue": {"id": "issue-2"}}):
            event = self.event()
            self.authority.sessions[SESSION].update(change)
            with self.assertRaises(LinearError):
                bridge.api.create_refusal(stable_uuid4("x"), SESSION, ISSUE, {"type": "response", "body": REPLY})
        self.assertEqual(self.authority.mutations, [])
        # The refusal permit ends with that call: an ordinary write for the same sender is still refused.
        event = self.event()
        bridge.api.create_refusal(stable_uuid4("x"), SESSION, ISSUE, {"type": "response", "body": REPLY})
        with self.assertRaises(LinearError), bridge.api.requester_session(SESSION):
            bridge.api.create_activity(stable_uuid4("y"), SESSION, {"type": "response", "body": "no"}, issue_id=ISSUE)
        self.assertEqual(len(self.replies()), 1)
        self.assertTrue(event)

    def test_a_refused_person_never_ends_someone_elses_open_session(self):
        def reply(opener=USER, *, answered=False, task=None):
            self.setUp()
            bridge = self.bridge()
            event = self.event(action="prompted")
            event["agentSession"].update(creatorId=opener, creator={"id": opener})
            if answered:
                bridge.store.enqueue("activity", {"issue_id": ISSUE, "session_id": SESSION, "unlinked_content": True,
                    "content_action": True, "content": {"type": "response", "body": "Answered."}}, at=0)
                with bridge.store._tx() as db:
                    db.execute("UPDATE outbox SET state='sent', hold_reason=NULL")
            if task:
                bridge.store.bind_native(ISSUE, "task-1", "synthetic", "default", owner_ref=SESSION, at=0)
            with patch.object(bridge, "pump_kanban"), patch.object(bridge, "recheck"), patch.object(bridge, "_recover_stops"), \
                    patch.object(bridge, "_native_task", lambda _issue: (None, types.SimpleNamespace(status=task))), \
                    patch.object(bridge, "_session_completion_pending", lambda _row: False), patch.object(bridge, "flush"):
                self.deliver(bridge, "d1", event)
            [sent] = self.replies()
            self.assertEqual(self.kanban.comments, [])
            return sent["content"]["type"]
        self.assertEqual(reply(), "thought")  # their open conversation or question
        self.assertEqual(reply(answered=True), "response")  # already answered: end it again, or it says "Thinking..."
        self.assertEqual(reply(STRANGER), "response")  # the refused person's own session
        self.assertEqual(reply(task="running"), "thought")
        self.assertEqual(reply(answered=True, task="running"), "thought")
        self.assertEqual(reply(answered=True, task="done"), "response")

    def test_refused_words_never_come_back_as_background_on_the_issue(self):
        """A refused @mention stays on the issue as a comment; an allowed person then delegates that issue."""
        def comment(body, user, at):
            return {"id": f"comment-{at}", "body": body, "createdAt": f"2026-01-01T00:00:0{at}Z", "user": user and {"id": user, "name": "N"}}
        self.authority.comments[ISSUE] = [comment("Use the blue one", USER, 1), comment(SECRET_WORDS, STRANGER, 2),
                                          comment("Agent note", VIEWER, 3), comment(SECRET_WORDS, None, 4)]
        self.authority.issues[ISSUE]["delegate"] = {"id": VIEWER}
        bridge = self.bridge(acts=True)
        self.deliver(bridge, "d1", self.event())
        self.assert_no_effect(bridge)
        self.assertEqual([c["body"] for c in bridge.api.issue_progress(ISSUE)["comments"]], ["Use the blue one", "Agent note"])
        from hermes_fleet_linear_plugin import chat
        progress = chat._recent_progress(bridge, ISSUE)
        self.assertEqual((progress["other_authors_omitted"], progress["history_complete"]), (2, False))
        event = self.event(USER, session="session-2", body="Do it")
        self.deliver(bridge, "d2", event)
        [task] = self.kanban.creates
        self.assertIn("Use the blue one", task["body"])
        self.assertNotIn("PINEAPPLE", json.dumps(self.kanban.creates) + self.stored())
        good, self.config = self.config, FailedRead(self.config)
        with self.assertRaises(LinearError):  # an unreadable list shows nobody's words
            bridge.api.issue_thread(ISSUE)
        self.config = {"platforms": {"linear": {"allowed_users": ["*"]}}}
        self.assertEqual(len(bridge.api.issue_thread(ISSUE)), 4)

    def test_an_odd_typed_refused_input_is_consumed_and_never_blocks_the_inbox(self):
        bridge = self.bridge()
        for number, change in enumerate(({"agentActivity": "x"}, {"agentActivity": ["x"]}, {"agentSession": "x"},
                                         {"agentSession": ["x"]}, {"agentSession": {"id": SESSION, "issue": "x", "creatorId": STRANGER}},
                                         {"agentSession": {"id": 7, "issue": {"id": ["x"]}, "creatorId": STRANGER}})):
            for action in ("created", "prompted"):
                delivery = f"odd-{number}-{action}"
                self.deliver(bridge, delivery, {**self.event(action=action), **change})
                self.assertEqual(self.row(delivery), ("imported", 1), delivery)
        self.assertNotIn("PINEAPPLE", self.stored())
        self.deliver(bridge, "good", self.event(USER, session="session-2"))
        self.assertIn("good", self.routed)

    # -- people and the agent's own work pass ------------------------------
    def test_an_allowed_person_and_this_apps_own_tracked_work_pass(self):
        bridge = self.bridge()
        self.deliver(bridge, "d1", self.event(USER))
        self.deliver(bridge, "d1b", self.event(USER, first=USER, session="session-1b"))
        self.assertEqual((set(self.routed), self.row("d1")), ({"d1", "d1b"}, ("imported", 1)))
        # The other live shape: the app delegated chat-started work to itself, so Linear names nobody.
        bridge.store.bind_native(ISSUE, "task-1", "synthetic", "default", owner_ref="chat", at=0)
        own = self.event(None, session="session-2", first=VIEWER)
        with patch.object(bridge, "pump_kanban"), patch.object(bridge, "recheck"), patch.object(bridge, "_recover_stops"):
            self.deliver(bridge, "d2", own)
        self.assertIn("d2", self.routed)
        self.assertEqual(self.replies(), [])

    def test_this_apps_own_delegation_of_untracked_work_waits_then_is_refused(self):
        bridge = self.bridge()
        started = self.now[0]
        self.deliver(bridge, "d1", self.event(None, first=VIEWER), received=self.now[0] - 3600)  # always one retry
        self.assertEqual((self.row("d1"), self.routed), (("pending", 1), []))
        self.deliver(bridge, "d3", self.event(None, first=VIEWER))
        self.assertEqual((self.row("d3"), self.routed), (("pending", 1), []))
        for _ in range(9):
            self.now[0] += 80
            bridge.tick(self.inbox)
        self.assertGreater(self.now[0] - started, senders.UNOWNED_WAIT_S)
        self.assertEqual((self.row("d1")[0], self.row("d3")[0]), ("imported", "imported"))
        self.assertEqual(self.replies(), [])
        self.assert_no_effect(bridge)
        self.config = {"platforms": {"linear": {"allowed_users": ["*"]}}}  # an open list keeps taking them
        self.deliver(bridge, "d2", self.event(None, session="session-2", first=VIEWER))
        self.assertEqual(self.routed, ["d2"])

    def test_the_payload_cannot_hide_who_linear_says_opened_the_session(self):
        bridge = self.bridge(acts=True)
        bridge.store.bind_native(ISSUE, "task-1", "synthetic", "default", owner_ref="chat", at=0)
        event = self.event(STRANGER)
        event["agentSession"].update(creator=None, creatorId=None)
        event.update(self.event(None, first=VIEWER))
        self.authority.sessions[SESSION]["creator"] = {"id": STRANGER}
        self.deliver(bridge, "d1", event)
        self.assertEqual((self.row("d1"), len(self.replies())), (("imported", 1), 1))
        self.assertEqual((self.kanban.creates, self.kanban.comments), ([], []))

    def test_an_unreadable_list_holds_the_input_until_it_reads_again(self):
        good, self.config = self.config, FailedRead(self.config)
        bridge = self.bridge()
        self.deliver(bridge, "d1", self.event(USER))
        self.assertEqual((self.row("d1"), self.routed, self.replies()), (("pending", 1), [], []))
        self.config, self.now[0] = good, self.now[0] + 6
        bridge.tick(self.inbox)
        self.assertEqual(self.routed, ["d1"])

    def test_issue_and_comment_webhooks_are_not_requests(self):
        bridge = self.bridge()
        for kind in ("Issue", "Comment"):
            self.deliver(bridge, kind, {"type": kind, "action": "create", "actor": {"id": STRANGER, "type": "user"},
                                        "data": {"id": "issue-9", "body": SECRET_WORDS, "title": SECRET_WORDS}})
            self.assertEqual(self.row(kind), ("imported", 1))
        self.assertEqual(self.replies(), [])
        self.assert_no_effect(bridge)

    # -- the set-aside notice -----------------------------------------------
    def park(self, bridge, delivery, event):
        """A genuine failure that outlasts the day of retries."""
        def fail(*_):
            raise LinearError("Linear is unavailable")
        with patch.object(intake, "take", fail), patch.object(bridge, "flush"):
            self.deliver(bridge, delivery, event, received=self.now[0] - 86_402)
        self.assertEqual(self.row(delivery)[0], "failed")

    def test_an_allowed_person_is_told_their_message_was_set_aside_without_tracked_work(self):
        for scope in (None, SCOPE):
            for action in ("created", "prompted"):
                with self.subTest(scope=bool(scope), action=action):
                    self.setUp()
                    bridge = self.bridge(scope=scope)
                    self.park(bridge, "d1", self.event(USER, action=action))
                    bridge.flush()
                    [comment] = self.authority.comment_records.values()
                    self.assertIn("could not be processed for 24 hours", comment["body"])
                    self.assertIn("delegate the issue" if action == "created" else "send it again", comment["body"])
                    self.assertNotIn("PINEAPPLE", comment["body"])

    def test_a_stop_that_was_set_aside_says_the_work_may_still_run(self):
        bridge = self.bridge()
        self.park(bridge, "d1", self.event(USER, action="prompted", signal="stop"))
        bridge.flush()
        [comment] = self.authority.comment_records.values()
        self.assertIn("Your Stop could not be processed", comment["body"])
        self.assertIn("may still be running: press Stop again", comment["body"])

    def test_the_notice_checks_its_sender_again_as_it_goes_out(self):
        def list_changed():
            self.config = {"platforms": {"linear": {"allowed_users": [STRANGER]}}}
        def linear_disagrees():
            self.authority.activities["activity-x"]["user"] = {"id": STRANGER}
        def linear_cannot_say():
            self.authority.activities["activity-x"]["user"] = None
        def session_moved():
            self.authority.sessions[SESSION]["issue"] = {"id": "issue-2"}
        for change in (list_changed, linear_disagrees, linear_cannot_say, session_moved):
            with self.subTest(change.__name__):
                self.setUp()
                bridge = self.bridge()
                self.park(bridge, "d1", self.event(USER, action="prompted"))
                change()
                bridge.flush()
                self.now[0] += 90_000
                bridge.flush()
                self.assertEqual((self.authority.comment_records, self.authority.mutations), ({}, []))

    def test_a_notice_an_earlier_build_queued_for_a_refused_sender_stays_held_after_the_upgrade(self):
        """The retained live row: a comment with no task, no sender and no session, already held; and the same
        row not yet held. Neither goes out, and its set-aside delivery is not replayed."""
        path = self.home / "state.db"
        store = Store(path)
        event = self.event(action="prompted")
        route = Route("default", "default", "/webhook/default", self.home / "unused", self.inbox)
        self.producer.enqueue(route, "old", json.dumps(event).encode())
        with closing(sqlite3.connect(self.inbox)) as db, db:
            db.execute("UPDATE deliveries SET status='failed', attempts=104")
        reason = "Unverified retained delivery has no native reporting binding; inspect its original effect history"
        with store._tx() as db:
            for row_id, hold in (("held", reason), ("unheld", None)):
                db.execute("INSERT INTO outbox (id, kind, payload, attempts, next_at, state, hold_reason) VALUES (?,?,?,0,?,?,?)",
                    (row_id, "comment", json.dumps({"issue_id": ISSUE, "body": "Set aside.", "parked_delivery": f"default:{row_id}",
                     "enqueued_at": self.now[0] - 500_000}), self.now[0] - 500_000, "pending", hold))
        before = copy.deepcopy(store.outbox_row("held"))
        for _ in range(3):
            bridge = self.bridge(scope=SCOPE)
            bridge.recover(self.inbox)
            for _ in range(3):
                bridge.tick(self.inbox)
                self.now[0] += 90_000
        self.assertEqual(bridge.store.outbox_row("held"), before)
        self.assertEqual((before["state"], before["attempts"], before["hold_reason"]), ("pending", 0, reason))
        self.assertEqual(bridge.store.outbox_row("unheld")["hold_reason"], reason)
        self.assertEqual(self.row("old"), ("failed", 104))
        self.assertEqual((self.authority.mutations, self.replies(), self.routed), ([], [], []))
        # Even a row that names its task cannot go out without a recorded sender.
        self.assertFalse(bridge._parked_notice_allowed({"issue_id": ISSUE, "task_id": "task-1", "parked_delivery": "x"}))


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
