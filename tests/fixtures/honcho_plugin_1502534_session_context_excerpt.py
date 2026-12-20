"""Excerpt of the pinned plastic-labs/honcho hermes-plugin-honcho session_context.py at 1502534 (plugin 1.3.2):
dialectic_query, verbatim. ``# [...]`` marks elided source. The plugin is MIT licensed;
honcho_plugin_1502534_LICENSE is its notice."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .session_auth import HonchoAuthError

logger = logging.getLogger("plugins.memory.honcho.session")

# [...]

# Automatic injection: Honcho's chat answer is clipped to this, and a query to this.
_INJECTION_MAX_CHARS, _DIALECTIC_MAX_INPUT_CHARS = 600, 10000


class SessionContextMixin:
    """Peer card / representation / search / conclusion / chat operations against Honcho."""

    # [...]

    def dialectic_query(
        self,
        session_key: str,
        query: str,
        reasoning_level: str | None = None,
        peer: str = "user",
        apply_injection_cap: bool = True,
        raise_errors: bool = False,
        scope: str | list[str] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Ask Honcho's chat endpoint about a peer, from that peer's own view (an LLM call on the backend; run
        off-thread). ``reasoning_level`` defaults to low. ``apply_injection_cap`` clips the answer for automatic
        injection; explicit tool calls pass False. ``raise_errors`` re-raises backend failures instead of
        returning "" so a tool call can tell a timeout from an empty answer (#36098). ``scope`` limits the
        answer to sessions in those scopes; ``timeout`` overrides the client's for this call. Raises
        HonchoAuthError when credentials are rejected after a forced refresh and one retry."""
        session = self._cached_session(session_key)
        target_peer_id = self._resolve_peer_id(session, peer) if session else None
        if target_peer_id is None:
            return ""
        if len(query) > _DIALECTIC_MAX_INPUT_CHARS:
            query = query[:_DIALECTIC_MAX_INPUT_CHARS].rsplit(" ", 1)[0]
        kwargs: dict[str, Any] = {"reasoning_level": reasoning_level or "low"}
        if scope:
            kwargs["scope"] = scope
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            result = self._authed_call(
                "dialectic query",
                lambda: (
                    self._get_or_create_peer(target_peer_id).chat(query, **kwargs) or ""
                ),
            )
            cap = _INJECTION_MAX_CHARS if apply_injection_cap else 0
            return (
                result[:cap].rsplit(" ", 1)[0] + " …"
                if result and cap and len(result) > cap
                else result
            )
        except HonchoAuthError:
            raise
        except Exception as e:
            logger.warning("Honcho dialectic query failed: %s", e)
            if raise_errors:
                raise
            return ""
