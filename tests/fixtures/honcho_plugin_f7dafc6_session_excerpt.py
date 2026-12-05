"""Excerpt of the pinned plastic-labs/honcho hermes-plugin-honcho at f7dafc6 (plugin 1.3.0, pre-HF-757 patch).

Verbatim lines: ``observe_self`` from session_peers.py and ``HonchoSessionManager._configure_session_peers``
from session.py. Tests exec them with stub SDK sessions.
"""

from __future__ import annotations

from typing import Any


def observe_self() -> Any:
    """How every peer joins a session: it observes itself and nobody else, so each peer's memory is its own
    view. Reads therefore go to the peer itself, never to another peer's view of it."""
    from honcho.session import SessionPeerConfig

    return SessionPeerConfig(observe_me=True, observe_others=False)


class HonchoAuthError(Exception):
    pass


logger = None


class HonchoSessionManager:
    def _configure_session_peers(self, session_id: str, user_peer: Any, assistant_peer: Any, *, existing: bool) -> bool:
        """Join both peers to the session observing only themselves: each peer's memory is its own view, and
        nobody observes the other. A session that already had messages may hold older flags (the AI peer used
        to observe the user), and joining keeps stored flags, so those are set explicitly. False when auth died
        mid-way (already recorded by _authed_call)."""
        try:
            peers = (user_peer, assistant_peer)
            self._authed_call("session peer setup",
                              lambda: self._sdk_session(session_id).add_peers([(peer, observe_self()) for peer in peers]))
            if existing:
                self._authed_call("session peer configuration", lambda: [
                    self._sdk_session(session_id).set_peer_configuration(peer, observe_self()) for peer in peers])
        except HonchoAuthError:
            return False
        except Exception as e:
            logger.warning("Honcho session '%s' add_peers failed (non-fatal): %s", session_id, e)
        return True
