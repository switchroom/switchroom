"""Excerpt of the pinned plastic-labs/honcho hermes-plugin-honcho __init__.py at 1502534 (plugin 1.3.2): the
first-turn recall waits of HonchoMemoryProvider, verbatim. ``# [...]`` marks elided source."""

from __future__ import annotations

import logging
import time

from agent.memory_provider import MemoryProvider
from agent.skill_commands import extract_user_instruction_from_skill_message
from .dialectic import DialecticMixin

logger = logging.getLogger(__name__)


class HonchoMemoryProvider(DialecticMixin, MemoryProvider):
    """Honcho AI-native memory with dialectic Q&A and persistent user modeling."""

    # [...]

    def _first_turn_wait(self, base: float) -> float:
        """Turn-1 wait budget: a short request timeout may tighten, but never expand, it."""
        request_timeout = getattr(self._config, "timeout", None)
        return max(
            0.0,
            base if request_timeout is None else min(base, max(0.0, request_timeout)),
        )

    def _first_turn_dialectic_wait(self, query: str) -> None:
        """Turn 1 only: reuse an in-flight prewarm or start one dialectic, then wait briefly.
        Unfinished work stays async and surfaces on a later turn."""
        if self._hermes_resumed:
            return
        with self._prefetch_lock:
            prewarm_landed = bool(self._prefetch_result)
        if prewarm_landed and self._last_dialectic_turn == -999:
            self._last_dialectic_turn = self._turn_count
        if self._last_dialectic_turn != -999 or not query:
            return

        dia_wait = self._first_turn_wait(self._FIRST_TURN_DIALECTIC_CAP)
        if not self._thread_is_live():
            self._spawn_dialectic(
                query,
                thread_name="honcho-prefetch-first",
                fired_at=self._turn_count,
                log_label="first-turn dialectic",
            )
        if (live := self._prefetch_thread) is not None:
            live.join(timeout=dia_wait)
        if self._prefetch_thread and self._prefetch_thread.is_alive():
            logger.debug(
                "Honcho first-turn dialectic still running after %.1fs — will surface on next turn",
                dia_wait,
            )

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """What Honcho's chat answered about the user, refreshed every turn, plus a one-time status notice
        when memory is paused."""
        if self._cron_skipped:
            return self._log_injection("cron")

        # on_turn_start() normally does the turn-1 waits; this covers a caller that skipped it.
        waited = self._recall_waited_turn == self._turn_count
        first_turn_base_deadline = (
            time.monotonic() + self._first_turn_wait(self._FIRST_TURN_BASE_TIMEOUT)
            if self._turn_count <= 1 and not waited
            else None
        )

        if not self._session_ready():
            # Only turn 1 may wait for session init; later turns fail open.
            self._start_session_init_background()
            if first_turn_base_deadline is not None and self._init_thread is not None:
                self._init_thread.join(
                    timeout=max(0.0, first_turn_base_deadline - time.monotonic())
                )
            if not self._session_ready():
                # A failed init still owes the user its one-time notice.
                return self._log_injection(
                    "session-not-ready",
                    self._credits_notice()
                    or self._auth_notice()
                    or self._pop_peer_notice(),
                )

        # Trivial turns start no work, but may consume a ready pending result.
        if self._is_trivial_prompt(query):
            return self._log_injection(
                "trivial-prompt", self._consume_pending_dialectic()
            )

        # One-time notices, relayed by the model, that memory is paused: credits used up, or auth dead.
        parts = [
            self._credits_notice() or self._auth_notice(),
            self._migration_notice(),
        ]
        if not self._auto_recall():
            parts = [p for p in parts if p]
            return self._log_injection(
                "injected" if parts else "auto-recall-off", "\n\n".join(parts)
            )
        if not waited:
            self._first_turn_dialectic_wait(query)
        # Consume only results that are already ready; later turns never wait.
        parts.append(self._consume_pending_dialectic())
        parts = [p for p in parts if p and p.strip()]
        if not parts:
            return self._log_injection("fetched-but-empty")
        return self._log_injection("injected", "\n\n".join(parts))

    def _wait_for_first_recall(self, message: str, *, resumed: bool) -> bool:
        """Wait for this process's first recall: session init within 3s, then one dialectic within 2s. False
        when it could not run yet (no session, or nothing to recall on), so a later turn tries again.

        A process that resumes a session at turn N fires the refresh that turn N-1 would have queued in a
        long-lived process. Both run here rather than in prefetch(), which the memory manager abandons after
        a few seconds."""
        fired_at = self._turn_count - 1 if resumed else self._turn_count
        base_deadline = time.monotonic() + self._first_turn_wait(
            self._FIRST_TURN_BASE_TIMEOUT
        )
        if not self._session_ready():
            self._start_session_init_background()
            if self._init_thread is not None:
                self._init_thread.join(
                    timeout=max(0.0, base_deadline - time.monotonic())
                )
            if not self._session_ready():
                return False
        # Recall on what the user typed, as prefetch() does: Hermes strips slash-skill scaffolding there.
        query = extract_user_instruction_from_skill_message(message)
        if not self._auto_recall():
            return True
        if not query or self._is_trivial_prompt(query):
            return False
        if not resumed:
            self._first_turn_dialectic_wait(query)
            return True
        # Same cadence gate as the refresh this replaces. The process-start prewarm ran a generic
        # query; a newer dialectic supersedes it, and its landed result stays if this one comes back empty.
        if fired_at - self._last_dialectic_turn < self._effective_cadence():
            return True
        dia_wait = self._first_turn_wait(self._FIRST_TURN_DIALECTIC_CAP)
        thread = self._spawn_dialectic(
            query,
            thread_name="honcho-resume-dialectic",
            fired_at=fired_at,
            log_label="resumed-session dialectic",
        )
        thread.join(timeout=dia_wait)
        if thread.is_alive():
            logger.debug(
                "Honcho resumed-session dialectic still running after %.1fs", dia_wait
            )
        return True

    # [...]

    def on_turn_start(self, turn_number: int, message: str, **kwargs) -> None:
        """Track turn count for cadence, and record who wrote this turn: a shared session carries
        several participants, and the peer resolved at session init only names whoever opened it."""
        self._recall_generation = object()
        self._turn_count = turn_number
        self._turn_author = {
            "id": kwargs.get("author_id") or None,
            "name": kwargs.get("author_name") or None,
            "is_bot": bool(kwargs.get("author_is_bot")),
        }
        if self._api_author_pending:
            self._adopt_api_author()
        if self._first_turn_seen is None:
            self._first_turn_seen = turn_number
        self._refresh_agent_model_header(kwargs.get("model"))
        resumed = (
            self._first_turn_seen > 1 or self._hermes_resumed
        ) and not self._first_recall_done
        if (
            (turn_number <= 1 or resumed)
            and not self._cron_skipped
            and self._wait_for_first_recall(message, resumed=resumed)
        ):
            self._first_recall_done = True
            self._recall_waited_turn = turn_number
        self._show_cli_status()

