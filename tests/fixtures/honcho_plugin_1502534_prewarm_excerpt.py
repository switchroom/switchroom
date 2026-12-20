"""Excerpt of the pinned plastic-labs/honcho hermes-plugin-honcho __init__.py at 1502534 (plugin 1.3.2): the
session-start dialectic prewarm, verbatim. ``# [...]`` marks elided source. The plugin is MIT licensed;
honcho_plugin_1502534_LICENSE is its notice."""

# [...]

_PREWARM_QUERY = "Summarize what you know about this user. Focus on preferences, current projects, and working style."


class HonchoMemoryProvider(DialecticMixin, MemoryProvider):
    """Honcho AI-native memory with dialectic Q&A and persistent user modeling."""

    # [...]

    def _prewarm(self) -> None:  # fixture wrapper: the lines below are the tail of _do_session_init
        if not self._auto_recall():
            logger.debug("Honcho dialectic prewarm skipped: autoRecall is off")
        elif self._hermes_resumed:
            logger.debug(
                "Honcho dialectic prewarm skipped: Hermes is continuing session %s",
                self._session_key,
            )
        else:
            self._spawn_dialectic(
                _PREWARM_QUERY,
                thread_name="honcho-prewarm-dialectic",
                fired_at=0,
                log_label="dialectic prewarm",
            )
            logger.debug(
                "Honcho dialectic prewarm started for session: %s", self._session_key
            )

