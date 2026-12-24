"""One Agent Session on one delegated issue: Core's real session runtime and board, a finite Linear and its inbox."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
import sys
import unittest
from unittest.mock import patch

if os.environ.get("HERMES_AGENT_SRC"):
    sys.path.insert(0, os.environ["HERMES_AGENT_SRC"])


class LinearSession(unittest.IsolatedAsyncioTestCase):
    """Driven by a scenario's own ``asyncSetUp``; it defines no tests."""

    async def asyncSetUp(self):
        from linear_native_runtime_fixture import NativeRuntimeFixture
        self.fixture = NativeRuntimeFixture()
        await self.fixture.asyncSetUp()
        self.addCleanup(self.fixture.doCleanups)
        self.home, self.runner, self.authority = self.fixture.home, self.fixture.runner, self.fixture.authority
        self.enterContext(patch.dict(os.environ, HERMES_HOME=str(self.home),
                                     HERMES_KANBAN_HOME=str(self.home / "board"), HERMES_PROFILE="default"))
        from linear_fake_api import load_plugin
        load_plugin()
        from linear_ingress_fixture import IngressStore, Route
        from test_linear_specialist_authorization import Authority, ISSUE, SESSION, USER, VIEWER
        from hermes_fleet_linear_plugin import senders
        from hermes_fleet_linear_plugin.bridge import Bridge, Kanban
        from hermes_fleet_linear_plugin.store import Store
        self.USER, self.ISSUE, self.SESSION = USER, ISSUE, SESSION
        self.enterContext(patch.object(senders, "configured", lambda: {USER}))
        self.provider = Authority()
        self.provider.issues[ISSUE]["delegate"] = {"id": VIEWER}
        self.board = Kanban(profile="default", profile_home=self.home)
        self.bridge = Bridge(Store(self.home / "linear.db"), self.provider.api(scope=None), self.board,
                             profile="default", clock=lambda: 1900000000.0)
        self.bridge.profile_home = self.home
        self.inbox = IngressStore(self.home / "inbox.db")
        self.inbox_route = Route("provider-fixture", "default", "/unused", self.home / "unused-secret", self.home)

    async def until(self, predicate):
        async with asyncio.timeout(10):
            while not predicate():
                await asyncio.sleep(0.01)

    async def deliver(self, identity, body, *, signal=None, action="prompted"):
        """One signed request from the allowed person, through the inbox drain."""
        stamp = datetime.fromtimestamp(self.bridge.clock(), timezone.utc).isoformat()
        activity = {"id": identity, "user": {"id": self.USER}, "content": {"body": body}, **({"signal": signal} if signal else {})}
        self.provider.activities.setdefault(identity, {"id": identity, "user": {"id": self.USER}, "createdAt": stamp,
                                                       "agentSession": {"id": self.SESSION}})
        event = {"type": "AgentSessionEvent", "action": action, "createdAt": stamp, "agentActivity": activity,
                 "agentSession": {"id": self.SESSION, "issue": {"id": self.ISSUE}, "creatorId": self.USER}}
        with patch("linear_ingress_fixture.time.time", return_value=self.bridge.clock()):
            self.inbox.enqueue(self.inbox_route, identity, json.dumps(event).encode())
        await asyncio.to_thread(self.bridge.drain_ingress, self.inbox.database)

    def inbox_status(self, identity):
        with self.inbox._connect() as db:
            return db.execute("SELECT status FROM deliveries WHERE delivery_id=?", (identity,)).fetchone()[0]

    def said(self, kind):
        return [item["content"]["body"] for item in self.provider.activities.values()
                if item.get("content", {}).get("type") == kind]
