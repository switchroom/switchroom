#!/usr/bin/env python3
"""Make the pinned Honcho plugin's automatic recall ask about the user's message, in the current chat.

Every few turns the plugin asks Honcho's chat endpoint (``peer.chat``) about the
user and injects the answer into the next turn. In plugin 1.3.x that request
never carries the turn:

* ``DialecticMixin._run_dialectic(query)`` (``dialectic.py``) receives the
  user's message, already stripped of skill scaffolding, and ignores it. It
  sends one of two fixed questions ("Who is this person? ..." until a first
  answer lands, then "Given what's been discussed in this session so far ...").
* ``dialectic_query`` (``session_context.py``) calls ``peer.chat`` with no
  session. The server reads a chat's recent history, and searches its
  messages, only when a session is named, so "this session so far" names
  nothing.

Honcho's prefetch searches stored conclusions by the meaning of the question,
so a fixed question brings back the same conclusions every time: on one
self-hosted server, 258 of 646 recall requests in a week were byte-identical.
The injected answer was a rewrite of the profile card the system prompt
already holds.

This script changes three reviewed spots and nothing else:

1. ``_run_dialectic`` appends the user's message (first 2,000 characters) to
   the fixed question, inside ``<user_message>`` tags, with an instruction not
   to answer it. With no message (the session-start prewarm) the fixed
   question goes alone, as before.
2. ``dialectic_query`` takes ``recall_session=False``; when true and no
   ``scope`` is given it passes the plugin's Honcho session id as
   ``session``. Only the automatic recall sets it, so the ``honcho_chat`` tool
   stays unscoped. An explicit scope wins (the SDK refuses both together).
3. The session-start prewarm passes an empty message instead of its own
   question text, which ``_run_dialectic`` never sent, so it is not quoted
   back as if the user had typed it.

What naming the session changes on the server: up to
``DIALECTIC_SESSION_HISTORY_MAX_TOKENS`` (4,096) tokens of this chat's recent
messages go into the request, and message search tools look inside this chat.
Stored conclusions are still searched across the workspace.

It fails closed: each spot must appear exactly once in the reviewed shape, or
the bake stops. A second run changes nothing.
"""
from __future__ import annotations

import sys
from pathlib import Path

MARK = "recall_session"

_RUN_OLD = '''        return (
            self._manager.dialectic_query(
                self._session_key,
                self._dialectic_prompt(is_cold),
                reasoning_level=level,
                peer="user",
            )
            or ""
        )
'''
_RUN_NEW = '''        # Fleet patch (patch-honcho-recall-query.py): ask about what the user just wrote, in this chat.
        return (
            self._manager.dialectic_query(
                self._session_key,
                self._recall_prompt(self._dialectic_prompt(is_cold), query),
                reasoning_level=level,
                peer="user",
                recall_session=True,
            )
            or ""
        )

    # Fleet patch: how much of the user's message the automatic recall quotes.
    _RECALL_MESSAGE_MAX_CHARS = 2000

    @classmethod
    def _recall_prompt(cls, prompt: str, message: str) -> str:
        """The fixed recall question plus the user's latest message, or the question alone when there is none."""
        message = (message or "").strip()
        if not message:
            return prompt
        if len(message) > cls._RECALL_MESSAGE_MAX_CHARS:
            message = message[: cls._RECALL_MESSAGE_MAX_CHARS].rsplit(" ", 1)[0] + " …"
        return (
            f"{prompt}\\n\\nThe user's latest message is below. Do not answer it; say what you know about the "
            f"user that bears on it.\\n\\n<user_message>\\n{message}\\n</user_message>"
        )
'''

_SIGNATURE_OLD = '''        timeout: float | None = None,
    ) -> str:
        """Ask Honcho's chat endpoint about a peer'''
_SIGNATURE_NEW = '''        timeout: float | None = None,
        recall_session: bool = False,
    ) -> str:
        """Ask Honcho's chat endpoint about a peer'''

_KWARGS_OLD = '''        kwargs: dict[str, Any] = {"reasoning_level": reasoning_level or "low"}
        if scope:
            kwargs["scope"] = scope
'''
_KWARGS_NEW = '''        kwargs: dict[str, Any] = {"reasoning_level": reasoning_level or "low"}
        if scope:
            kwargs["scope"] = scope
        elif recall_session and session.honcho_session_id:
            # Fleet patch: name this chat, so Honcho reads its recent history and searches its messages.
            # The SDK refuses a session together with a scope, so an explicit scope wins.
            kwargs["session"] = session.honcho_session_id
'''

_PREWARM_OLD = '''            self._spawn_dialectic(
                _PREWARM_QUERY,
                thread_name="honcho-prewarm-dialectic",'''
_PREWARM_NEW = '''            self._spawn_dialectic(
                "",  # Fleet patch: no user message yet; _run_dialectic sends its cold question alone.
                thread_name="honcho-prewarm-dialectic",'''


def _replace_once(source: str, old: str, new: str, what: str) -> str:
    if source.count(old) != 1:
        raise SystemExit(f"honcho plugin: expected one reviewed {what}; review the pin")
    return source.replace(old, new, 1)


def patch_dialectic(source: str) -> str:
    """``dialectic.py``: the recall request quotes the user's message and names the session."""
    if MARK in source:
        if source.count(_RUN_NEW) != 1:
            raise SystemExit("honcho plugin: dialectic.py is partly patched; review the pin")
        return source
    if not source.endswith(_RUN_OLD):
        raise SystemExit("honcho plugin: _run_dialectic is not the last reviewed method of dialectic.py; review the pin")
    return _replace_once(source, _RUN_OLD, _RUN_NEW, "_run_dialectic request")


def patch_session_context(source: str) -> str:
    """``session_context.py``: ``dialectic_query(recall_session=True)`` passes the plugin's session id."""
    if MARK in source:
        if source.count(_SIGNATURE_NEW) != 1 or source.count(_KWARGS_NEW) != 1:
            raise SystemExit("honcho plugin: session_context.py is partly patched; review the pin")
        return source
    source = _replace_once(source, _SIGNATURE_OLD, _SIGNATURE_NEW, "dialectic_query signature")
    return _replace_once(source, _KWARGS_OLD, _KWARGS_NEW, "dialectic_query chat arguments")


def patch_init(source: str) -> str:
    """``__init__.py``: the prewarm sends no message of its own."""
    if _PREWARM_NEW in source:
        return source
    if source.count("_PREWARM_QUERY") != 2:
        raise SystemExit("honcho plugin: _PREWARM_QUERY is used in a way this patch has not reviewed; review the pin")
    return _replace_once(source, _PREWARM_OLD, _PREWARM_NEW, "prewarm dialectic")


def main(argv: list[str]) -> int:
    plugin = Path(argv[1] if len(argv) > 1 else "/opt/hermes/plugins/memory/honcho")
    files = {name: plugin / name for name in ("dialectic.py", "session_context.py", "__init__.py")}
    for path in files.values():
        if not path.is_file():
            raise SystemExit(f"honcho plugin: {path} not found; review the pin")
    # Patch all three in memory first, so a failed check leaves every file untouched.
    patched = {
        "dialectic.py": patch_dialectic(files["dialectic.py"].read_text(encoding="utf-8")),
        "session_context.py": patch_session_context(files["session_context.py"].read_text(encoding="utf-8")),
        "__init__.py": patch_init(files["__init__.py"].read_text(encoding="utf-8")),
    }
    for name, text in patched.items():
        files[name].write_text(text, encoding="utf-8")
    print(f"patched {plugin}: automatic recall sends the user's message and the session")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
