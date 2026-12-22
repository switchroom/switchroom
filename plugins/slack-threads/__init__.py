"""Slack thread hygiene on stock Hermes, through public plugin seams only.

* Thread-parent bookkeeping (``register_platform_handler``): Slack re-emits ``message_changed`` for a
  thread PARENT whenever a reply lands (``reply_count`` / ``latest_reply`` / ``reply_users``), with
  the root's text unchanged. Core's in-memory processed-message guard forgets after a restart or LRU
  eviction, so a weeks-old root would come back as a fresh turn and be answered again. A Bolt global
  middleware acknowledges and drops those events before any listener sees them; a genuine human
  edit of the root still goes through.
* Thread participation (``pre_gateway_dispatch``): with
  ``plugins.config.slack-threads.thread_participation_channels`` set (and the agent's own
  ``strict_mention`` / ``thread_require_mention`` off), an un-addressed thread reply is kept only in
  those channels, where Core's own wake rules decide (the agent posted the root, was mentioned in the
  thread, or has a session there); in every other channel a thread reply still needs an @-mention.

Disabling the plugin restores upstream behaviour exactly.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

PLUGIN_ID = "slack-threads"
_WIRED = "_slack_threads_wired"
# Slack stamps a human edit within seconds of the event; an older stamp predates this event.
EDIT_FRESH_S = 120


def _settings() -> dict:
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
    except Exception:  # noqa: BLE001 - config errors are reported by the gateway itself
        return {}
    plugins = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
    config = plugins.get("config") if isinstance(plugins.get("config"), dict) else {}
    section = config.get(PLUGIN_ID)
    return section if isinstance(section, dict) else {}


def participation_channels(settings: dict | None = None) -> frozenset[str] | None:
    """The configured channel ids, or None when the rule is off (key unset)."""
    value = (_settings() if settings is None else settings).get("thread_participation_channels")
    if value is None:
        return None
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    if not isinstance(value, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(str(item).strip() for item in value if str(item).strip())


def is_thread_parent_bookkeeping(event: Any) -> bool:
    """True for a ``message_changed`` of a thread root that is not a genuine human edit."""
    if not isinstance(event, dict) or event.get("type") != "message" or event.get("subtype") != "message_changed":
        return False
    message = event.get("message")
    if not isinstance(message, dict):
        return False
    ts = str(message.get("ts") or "")
    parent = bool(ts) and (str(message.get("thread_ts") or "") == ts
                           or any(message.get(key) for key in ("reply_count", "latest_reply", "reply_users")))
    if not parent:
        return False
    edited = message.get("edited")
    edited_ts = str(edited.get("ts") or "") if isinstance(edited, dict) else ""
    if not edited_ts:
        return True
    previous = event.get("previous_message")
    if isinstance(previous, dict) and "text" in previous:
        return previous.get("text") == message.get("text")
    try:
        return abs(float(event.get("event_ts") or event.get("ts") or 0) - float(edited_ts)) > EDIT_FRESH_S
    except (TypeError, ValueError):
        return True


async def drop_thread_parent_bookkeeping(body: dict, next: Any) -> Any:  # noqa: A002 - Bolt's argument name
    """Bolt global middleware: acknowledge and drop thread-parent bookkeeping, pass everything else."""
    try:
        event = body.get("event") if isinstance(body, dict) else None
        if is_thread_parent_bookkeeping(event):
            from slack_bolt.response import BoltResponse
            logger.debug("slack-threads: dropped thread-parent message_changed ts=%s",
                         (event.get("message") or {}).get("ts"))
            return BoltResponse(status=200, body="")  # acked, so Slack does not retry it
    except Exception as exc:  # noqa: BLE001 - never block Slack delivery
        logger.warning("slack-threads: bookkeeping check failed, passing the event on: %s", exc)
    return await next()


def wire(native: Any, adapter: Any) -> None:
    """``register_platform_handler`` factory: one middleware per Bolt app."""
    if native is None or getattr(native, _WIRED, False):
        return
    native.use(drop_thread_parent_bookkeeping)
    setattr(native, _WIRED, True)


def _thread_reply(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    thread_ts = str(raw.get("thread_ts") or "")
    return bool(thread_ts) and thread_ts != str(raw.get("ts") or "")


def on_pre_gateway_dispatch(event: Any = None, **_: Any) -> dict | None:
    """Keep an un-addressed channel thread reply only in a participation channel."""
    try:
        source = getattr(event, "source", None)
        platform = getattr(getattr(source, "platform", None), "value", None)
        if platform != "slack" or getattr(source, "chat_type", None) != "group":
            return None
        if getattr(event, "reply_expected", None) is True or not _thread_reply(getattr(event, "raw_message", None)):
            return None  # addressed to the agent, or not a thread reply
        channels = participation_channels()
        if channels is None or source.chat_id in channels:
            return None
        return {"action": "skip", "reason": "slack_thread_reply_needs_mention"}
    except Exception as exc:  # noqa: BLE001 - a hook must never stop dispatch
        logger.warning("slack-threads: participation check failed: %s", exc)
        return None


def register(ctx: Any) -> None:
    ctx.register_platform_handler("slack", wire)
    ctx.register_hook("pre_gateway_dispatch", on_pre_gateway_dispatch)
