"""Human checkpoints this plugin carries itself: a worker's mid-task line for the people following it.

A Kanban worker writes one with ``linear_work_reference`` action ``checkpoint`` (a few plain sentences
and a UUID ``id`` it reuses on retry). It is a stock Kanban comment (``kanban_db.add_comment``) of the
worker's current task, redacted with Core's own redaction, whose author ``linear-checkpoint:<id>``
names it. Retrying the same id writes nothing new; a different body under a used id is refused.

The reporting service in the gateway then, for every card on this agent's boards:

- posts it on the Linear issue through the reporting outbox when the card is linked to one
  (``Bridge._task_event``, the same issue comment or plan note an older Core's checkpoint event got);
- sends it as one line to each Telegram and Slack subscription of the card, linked or not, through
  Core's ``send_message`` (egress check, then a copy in that chat's history). Each line is a row of the
  chat outbox keyed by checkpoint id and chat: the attempt is recorded before the send, so a send cut
  short by a restart is made again (at least once), on the reporting outbox's retry schedule (1 min
  doubling to 1 h, given up after 24 h), and never a second time once it went out.

An older Core wrote checkpoints as its own ``checkpoint`` event and sends those to chats itself; they
are still read for Linear and never sent from here, so no chat gets a line twice.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from . import diag

AUTHOR_PREFIX = "linear-checkpoint:"
BODY_LIMIT = 2000
CHAT_PLATFORMS = ("telegram", "slack")
SEND_WINDOW = 86_400.0  # a checkpoint first seen later than this after it was written is not sent
SEND_BATCH = 50


class Refused(ValueError):
    """The worker's checkpoint request cannot be written as given; the message says why."""


def author(checkpoint_id: str) -> str:
    return AUTHOR_PREFIX + checkpoint_id


def checkpoint_id(value: Any) -> str | None:
    """The checkpoint id an author names, or None when it is not a checkpoint author."""
    text = str(value or "").strip()
    if not text.startswith(AUTHOR_PREFIX):
        return None
    try:
        return normalize_id(text[len(AUTHOR_PREFIX):])
    except Refused:
        return None


def is_checkpoint_event(event: Any) -> bool:
    """An older Core's checkpoint event, or the stock comment event of a checkpoint written here."""
    if getattr(event, "kind", None) == "checkpoint":
        return True
    payload = getattr(event, "payload", None)
    return (getattr(event, "kind", None) == "commented" and isinstance(payload, dict)
            and checkpoint_id(payload.get("author")) is not None)


def normalize_id(value: Any) -> str:
    if not isinstance(value, str):
        raise Refused("checkpoint needs id: a UUID you make once and reuse when retrying the same checkpoint.")
    try:
        parsed = uuid.UUID(value.strip())
    except ValueError:
        raise Refused("checkpoint id must be a UUID (for example 3f2b8c1e-4d5a-4f6b-9c7d-8e9f0a1b2c3d).") from None
    if str(parsed) != value.strip().lower():
        raise Refused("checkpoint id must be a UUID in its usual hyphenated form.")
    return str(parsed)


def prepare_body(value: Any) -> str:
    """The redacted text to store: Core's forced redaction, URL credentials included."""
    if not isinstance(value, str) or not value.strip():
        raise Refused("checkpoint needs body: a few plain sentences for the people following this work.")
    from agent.redact import redact_sensitive_text
    text = redact_sensitive_text(value, force=True, redact_url_credentials=True).strip()
    if not text:
        raise Refused("checkpoint body is empty after redaction; say what changed in plain words.")
    if len(text) > BODY_LIMIT:
        raise Refused(f"checkpoint body is over {BODY_LIMIT} characters; keep it to a few plain sentences.")
    return text


def write(board: str, task_id: str, run_id: int, checkpoint: str, body: str) -> dict:
    """Write the checkpoint comment on the worker's own running task, once per id."""
    from hermes_cli import kanban_db, kanban_db_connect
    name = author(checkpoint)
    with closing(kanban_db_connect.connect(board=board)) as conn:
        with kanban_db.write_txn(conn):
            task = conn.execute("SELECT status, current_run_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None or task[0] != "running" or task[1] != run_id:
                raise Refused("This run no longer owns its task, so the checkpoint was not written.")
            existing = conn.execute("SELECT id, body FROM task_comments WHERE task_id=? AND author=? ORDER BY id",
                                    (task_id, name)).fetchall()
            if existing:
                if existing[0][1] != body:
                    raise Refused("That checkpoint id was already used for different text; use a new id.")
                return {"comment_id": int(existing[0][0]), "repeated": True}
            comment = kanban_db.add_comment(conn, task_id, name, body)
    return {"comment_id": int(comment), "repeated": False}


def target(platform: str, chat_id: str, thread_id: str) -> str:
    """The ``send_message`` target of one subscription: ``platform:chat`` or ``platform:chat:thread``."""
    return f"{platform}:{chat_id}" + (f":{thread_id}" if thread_id else "")


def send_line(platform: str, chat_id: str, thread_id: str, text: str) -> str | None:
    """Send one line through Core's ``send_message``; None when it went out, else the error."""
    from gateway.outbound.send import send_message_tool
    reply = send_message_tool({"action": "send", "target": target(platform, chat_id, thread_id), "message": text})
    try:
        result = json.loads(reply)
    except (TypeError, ValueError):
        return "send_message gave an unreadable reply"
    if isinstance(result, dict) and result.get("success") is True:
        return None
    error = result.get("error") if isinstance(result, dict) else None
    return str(error or "send_message did not send")[:300]


def line_id(checkpoint: str, platform: str, chat_id: str, thread_id: str) -> str:
    return hashlib.sha256(json.dumps([checkpoint, platform, chat_id, thread_id]).encode()).hexdigest()[:32]


def deliver(bridge: Any) -> None:
    """Queue new checkpoints' chat lines, then send the due ones. Never raises: Linear reporting goes on."""
    for step in (_queue, _send_due):
        try:
            step(bridge)
        except Exception as exc:  # noqa: BLE001 - a chat line is retried on the next tick
            diag.warn("checkpoint.send", "held", "exception", exc=type(exc).__name__)


def _boards(kanban: Any) -> list[str]:
    own = kanban.board or "default"
    try:
        names = [str(meta["slug"]) for meta in kanban.kb.list_boards(include_archived=False)]
    except Exception:  # noqa: BLE001 - the service's own board is still read
        names = []
    return list(dict.fromkeys([own, *names]))


def _queue(bridge: Any) -> None:
    for slug in _boards(bridge.kanban):
        try:
            _queue_board(bridge, slug)
        except Exception as exc:  # noqa: BLE001 - one unreadable board never holds another board's lines
            diag.warn("checkpoint.send", "held", "board_unavailable", exc=type(exc).__name__)


def _queue_board(bridge: Any, slug: str) -> None:
    """Queue the chat lines of checkpoints written on ``slug`` since its cursor; skip an unchanged board."""
    from .bridge import file_signature
    kanban, store = bridge.kanban, bridge.store
    seen = bridge.__dict__.setdefault("_checkpoint_boards", {})
    path = Path(kanban.kb.kanban_db_path(board=slug))
    signature = file_signature(path)
    if signature == (None, None) or seen.get(slug) == signature:
        return
    adapter = kanban if slug == (kanban.board or "default") else kanban.for_board(slug)
    store_cursor = cursor = store.checkpoint_cursor(slug)
    lines, oldest = [], time.time() - SEND_WINDOW
    with adapter.read_conn() as conn:
        top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM task_comments").fetchone()[0]
        if top < cursor:
            cursor = 0  # a replaced board: its checkpoints are found again, and line ids and age keep them single
        rows = conn.execute("SELECT id, task_id, author, body, created_at FROM task_comments "
                            "WHERE id > ? AND author LIKE ? ORDER BY id", (cursor, AUTHOR_PREFIX + "%")).fetchall()
        for row in rows:
            checkpoint = checkpoint_id(row["author"])
            if checkpoint is None or not str(row["body"] or "").strip() or int(row["created_at"] or 0) < oldest:
                continue
            for sub in kanban.kn.list_notify_subs(conn, row["task_id"], notifier_profiles=[kanban.executor_profile],
                                                  include_unowned=True):
                platform = str(sub.get("platform") or "").lower()
                if platform not in CHAT_PLATFORMS or not sub.get("chat_id"):
                    continue
                chat, thread = str(sub["chat_id"]), str(sub.get("thread_id") or "")
                lines.append({"id": line_id(checkpoint, platform, chat, thread), "checkpoint_id": checkpoint,
                              "board": slug, "task_id": row["task_id"], "platform": platform,
                              "chat_id": chat, "thread_id": thread, "body": str(row["body"]).strip()})
    if lines or int(top) != store_cursor:
        queued = store.queue_chat_lines(slug, lines, cursor=max(int(top), cursor), at=bridge.clock())
        if queued:
            diag.count("chat_queued", queued)
    seen[slug] = signature


def _send_due(bridge: Any) -> None:
    store = bridge.store
    for row in store.due_chat_lines(bridge.clock(), limit=SEND_BATCH):
        attempt = store.begin_chat_line(row["id"], bridge.clock())
        if attempt is None:
            diag.warn("checkpoint.send", "gave_up", "give_up_24h", task=row["task_id"], row=row["id"],
                      kind=row["platform"])
            continue
        try:
            error = send_line(row["platform"], row["chat_id"], row["thread_id"], row["body"])
        except Exception as exc:  # noqa: BLE001 - an uncertain send is made again after its backoff
            error = f"send raised {type(exc).__name__}"
        store.settle_chat_line(row["id"], error)
        if error is None:
            diag.count("chat_sent")
            diag.evt("checkpoint.send", "applied", task=row["task_id"], row=row["id"], attempt=attempt,
                     kind=row["platform"])
        else:
            diag.count("retry")
            diag.warn("checkpoint.send", "retry", "delivery_failed", task=row["task_id"], row=row["id"],
                      attempt=attempt, kind=row["platform"])
