"""Do not answer an old Slack thread again after a restart.

When a reply lands in a thread, Slack re-sends the first message as ``message_changed`` with a new
reply count. Hermes remembers which messages it has handled only in memory, so after a restart it
can take that old message as a new one and answer it again. This adds a Slack Bolt middleware that
drops the re-sent message before any listener sees it. A real edit of the first message still goes
through. Delete this plugin once Hermes does the same itself.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping

logger = logging.getLogger(__name__)

# Without ``previous_message``, an edit stamp this much older than the event is not this event's edit.
FRESH_EDIT_SECONDS = 120


def is_resent_thread_root(event: object) -> bool:
    """True for a ``message_changed`` of a thread's first message that is not a real edit."""
    if not isinstance(event, Mapping) or event.get("type") != "message":
        return False
    message = event.get("message")
    if event.get("subtype") != "message_changed" or not isinstance(message, Mapping):
        return False
    ts = str(message.get("ts") or "")
    if not ts or not (str(message.get("thread_ts") or "") == ts
                      or any(message.get(k) for k in ("reply_count", "latest_reply", "reply_users"))):
        return False
    edited = message.get("edited")
    edited_ts = str(edited.get("ts") or "") if isinstance(edited, Mapping) else ""
    if not edited_ts:
        return True
    previous = event.get("previous_message")
    if isinstance(previous, Mapping) and "text" in previous:
        return previous.get("text") == message.get("text")
    try:
        return abs(float(event.get("event_ts") or event.get("ts") or 0) - float(edited_ts)) > FRESH_EDIT_SECONDS
    except (TypeError, ValueError):
        return True


async def drop_resent_thread_root(body, next):  # Bolt passes both by parameter name
    event = body.get("event") if isinstance(body, Mapping) else None
    try:
        resent = is_resent_thread_root(event)
    except Exception:  # never cost a message: let Hermes decide
        logger.warning("slack-thread-root: could not read a Slack event", exc_info=True)
        resent = False
    if not resent:
        await next()
        return None
    from slack_bolt.response import BoltResponse

    logger.info("slack-thread-root: ignored a re-sent thread root ts=%s", event["message"].get("ts"))
    return BoltResponse(status=200, body="")  # 200 so Slack does not send it again


def _wire(app, adapter) -> None:
    app.use(drop_resent_thread_root)


def register(ctx) -> None:
    ctx.register_platform_handler("slack", _wire)
