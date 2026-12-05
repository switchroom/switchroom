"""Excerpt of the pinned plastic-labs/honcho hermes-plugin-honcho __init__.py at f7dafc6 (plugin 1.3.0, pre-HF-757 patch).

Verbatim lines: the head of ``HonchoMemoryProvider._do_session_init`` through the session get-or-create.
Tests exec it with stub clients.
"""


class HonchoMemoryProvider:
    def _do_session_init(self, cfg, session_id: str, **kwargs) -> None:
        """Shared session initialization for both eager and lazy paths."""
        from .client import get_honcho_client
        from .session import HonchoSessionManager

        self._scopes = self._resolve_scopes(**kwargs)
        self._manager = HonchoSessionManager(
            honcho=get_honcho_client(cfg), config=cfg, scopes=self._scopes,
            runtime_user_peer_name=kwargs.get("user_id") or None,
            runtime_user_peer_name_alt=kwargs.get("user_id_alt") or None,
        )
        # initialize() already resolved this chat's key from the same inputs. Not resolved again here: a /new
        # while this runs has moved _session_key to the new chat, and re-resolving would put it back.
        if not self._session_key:
            self._session_key = self._resolve_session_key(cfg, session_id, **kwargs)
        logger.debug("Honcho session key: %s", self._session_key)

        # The provider is not "ready" until this method returns: background startup sets
        # _manager before get_or_create/prewarm finish, and lifecycle hooks must
        # not treat that partially initialized state as usable.
        self._manager.get_or_create(self._session_key)
