#!/usr/bin/env python3
"""Stop Honcho deriving the user side of Kanban-dispatched sessions (HF-757).

A Kanban worker's "user" turns are the dispatcher's task brief, not a person
talking. Plugin 1.3.0 joins every session peer with ``observe_self()``
(``observe_me=True, observe_others=False``), and a session-level
``SessionPeerConfig`` wins over any peer-level ``observe_me=false`` on the server.
The deriver would then record the brief as things the person said.

The managed Kanban worker builds its agent with ``platform="kanban"``, and that
reaches the deferred ``_do_session_init`` kwargs. This script:

- marks the session manager in ``_do_session_init`` (``__init__.py``) when the
  platform is Kanban, and
- makes ``_configure_session_peers`` (``session.py``) join the user peer with
  ``observe_me=False`` for a marked manager, also on an existing session.

Messages are still saved, so session context and search keep working, and the AI
peer keeps observing itself. Cron is already skipped by the plugin itself.

Fails closed when the pinned plugin no longer has an expected anchor.
"""
from __future__ import annotations

import sys
from pathlib import Path

MARKER = 'if kwargs.get("platform") == "kanban":'
FLAG = "_hf757_kanban_user_unobserved"
SESSION_MARKER = f'_cfg_for(peer, _unobserved=getattr(self, "{FLAG}", False))'

_INIT_ANCHOR = (
    '            runtime_user_peer_name_alt=kwargs.get("user_id_alt") or None,\n'
    "        )\n"
)
_INIT_PATCHED = (
    _INIT_ANCHOR
    + f"        {MARKER}\n"
    "            # HF-757: a Kanban run's user turns are the dispatcher's brief, not a person. Keep them\n"
    "            # saved (context, search) but never derive a representation from that peer.\n"
    f"            self._manager.{FLAG} = True\n"
)

_SESSION_ANCHOR = (
    "            peers = (user_peer, assistant_peer)\n"
    '            self._authed_call("session peer setup",\n'
    "                              lambda: self._sdk_session(session_id).add_peers([(peer, observe_self()) for peer in peers]))\n"
    "            if existing:\n"
    '                self._authed_call("session peer configuration", lambda: [\n'
    "                    self._sdk_session(session_id).set_peer_configuration(peer, observe_self()) for peer in peers])\n"
)
_SESSION_PATCHED = (
    "            peers = (user_peer, assistant_peer)\n"
    "            # HF-757: a Kanban session's user peer is the dispatcher's brief; never observe it.\n"
    f"            def {SESSION_MARKER}:\n"
    "                if _unobserved and peer is user_peer:\n"
    "                    from honcho.session import SessionPeerConfig\n"
    "                    return SessionPeerConfig(observe_me=False, observe_others=False)\n"
    "                return observe_self()\n"
    '            self._authed_call("session peer setup",\n'
    "                              lambda: self._sdk_session(session_id).add_peers([(peer, _cfg_for(peer)) for peer in peers]))\n"
    "            if existing:\n"
    '                self._authed_call("session peer configuration", lambda: [\n'
    "                    self._sdk_session(session_id).set_peer_configuration(peer, _cfg_for(peer)) for peer in peers])\n"
)


def _patch(source: str, marker: str, anchor: str, patched: str, what: str) -> str:
    if marker in source:
        return source  # already patched
    if source.count(anchor) != 1:
        raise SystemExit(f"honcho plugin: expected {what} anchor not found once; review the pin")
    return source.replace(anchor, patched, 1)


def patch_source(source: str) -> str:
    """Patch the plugin ``__init__.py``: mark a Kanban session's manager."""
    return _patch(source, MARKER, _INIT_ANCHOR, _INIT_PATCHED, "_do_session_init manager")


def patch_session(source: str) -> str:
    """Patch the plugin ``session.py``: join a marked manager's user peer unobserved."""
    return _patch(source, SESSION_MARKER, _SESSION_ANCHOR, _SESSION_PATCHED, "_configure_session_peers")


def main(argv: list[str]) -> int:
    init = Path(argv[1] if len(argv) > 1 else "/opt/hermes/plugins/memory/honcho/__init__.py")
    session = init.with_name("session.py")
    new_init = patch_source(init.read_text(encoding="utf-8"))
    new_session = patch_session(session.read_text(encoding="utf-8"))
    init.write_text(new_init, encoding="utf-8")
    session.write_text(new_session, encoding="utf-8")
    print(f"patched {init} and {session}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
