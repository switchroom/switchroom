"""Slack thread hygiene on stock Hermes, through public plugin seams only.

* Thread-parent bookkeeping (``register_platform_handler``): Slack re-emits ``message_changed`` for a
  thread PARENT whenever a reply lands (``reply_count`` / ``latest_reply`` / ``reply_users``), with
  the root's text unchanged. Core's in-memory processed-message guard forgets after a restart or LRU
  eviction, so a weeks-old root would come back as a fresh turn and be answered again. A Bolt global
  middleware acknowledges and drops those events before any listener sees them; a genuine human
  edit of the root still goes through.
* Thread participation: with ``plugins.config.slack-threads.thread_participation_channels`` set (and
  the agent's own ``strict_mention`` / ``thread_require_mention`` off), an un-addressed thread reply
  is kept only in those channels, and there only when Core's own wake rules say the agent is part of
  the thread (it posted the root, was mentioned in the thread, or has a session there). Core applies
  those rules itself in channels that need a mention; in a free-response channel the middleware calls
  them. In every other channel, and in every group DM, a thread reply still needs an @-mention.
  The middleware is bound to each app's adapter and drops replies (edited ones and commands too, as
  the fork's gate did) that name no bot user, before Core does any work. ``pre_gateway_dispatch`` is
  the backstop for whatever it passes on (a missing bot id, mention patterns), judged on Core's own
  ``reply_expected``.

Disabling the plugin takes effect when the gateway restarts: Core does not remove middleware from a
running Bolt app.
"""
from __future__ import annotations

import json
import logging
import os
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
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, (list, tuple, set, frozenset)):
        logger.warning("slack-threads: thread_participation_channels is not a list; no channel participates")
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


# Plain posts (and file shares) a person writes into a thread; edits and other subtypes go to the hook.
_PLAIN_SUBTYPES = (None, "", "thread_broadcast", "file_share")


def _bot_user_ids(body: dict, context: Any) -> set[str]:
    ids = set()
    try:
        uid = context.get("bot_user_id") if hasattr(context, "get") else getattr(context, "bot_user_id", None)
    except Exception:  # noqa: BLE001 - an odd context object only loses the fast path
        uid = None
    if uid:
        ids.add(str(uid))
    for auth in body.get("authorizations") or ():
        if isinstance(auth, dict) and auth.get("is_bot") and auth.get("user_id"):
            ids.add(str(auth["user_id"]))
    return ids


def _group_thread(raw: Any) -> str | None:
    """``"mpim"`` or ``"channel"`` for a thread reply in a group DM or a channel, else None."""
    if not _thread_reply(raw):
        return None
    channel_type = raw.get("channel_type")
    if channel_type == "mpim":
        return "mpim"
    return "channel" if channel_type in ("channel", "group") else None


def needs_mention(kind: str | None, chat_id: str, channels: frozenset[str] | None) -> bool:
    """Whether an un-addressed thread reply of ``kind`` in ``chat_id`` must be dropped."""
    if kind is None or channels is None:
        return False  # not a group thread reply, or the rule is off
    return kind == "mpim" or chat_id not in channels  # group DMs never participate (as before)


def unaddressed_thread_reply(event: Any, bot_ids: set[str]) -> bool:
    """A plain thread reply that cannot be addressed to this bot: its id nowhere in its text or
    blocks. A leading ``!``/``/`` command counts as plain, as under the fork's gate, which dropped an
    un-mentioned command in a thread the agent was not part of. Anything unsure is left to the hook."""
    if not isinstance(event, dict) or event.get("type") != "message" or event.get("subtype") not in _PLAIN_SUBTYPES:
        return False
    if not bot_ids or event.get("bot_id") or _group_thread(event) is None:
        return False
    # Any appearance of the bot id (``<@U…>`` text, a Block Kit ``user`` element, a quote) is left to Core.
    payload = json.dumps([event.get("text"), event.get("blocks")], ensure_ascii=False)
    return not any(uid in payload for uid in bot_ids)


def _has_mention_patterns(adapter: Any) -> bool:
    """Whether this agent has wake-word patterns, which only Core can match. Unsure counts as yes."""
    method = getattr(adapter, "_slack_mention_patterns", None)
    if callable(method):
        try:
            return bool(method())
        except Exception:  # noqa: BLE001 - unsure: leave the message to Core
            return True
    extra = getattr(getattr(adapter, "config", None), "extra", None)
    return bool((extra or {}).get("mention_patterns") if isinstance(extra, dict) else False) or bool(
        (os.environ.get("SLACK_MENTION_PATTERNS") or "").strip())


async def _core_would_skip_in_free_channel(adapter: Any, event: dict, team_id: str) -> bool:
    """In a listed channel that admits everything (free response), apply Core's own wake rules to an
    un-addressed thread reply, as the fork did: keep it only when the agent posted the root, was
    mentioned in the thread, or has a session there. Elsewhere Core applies those rules itself."""
    is_free = getattr(adapter, "_slack_is_free_channel", None)
    should_wake = getattr(adapter, "_should_wake_on_unmentioned_message", None)
    if not callable(is_free) or not callable(should_wake):
        _warn_once("slack-threads: this Core has no Slack wake check; listed free channels follow Core")
        return False
    channel = str(event.get("channel") or "")
    if not is_free(channel):
        return False
    wake = await should_wake(event_thread_ts=event.get("thread_ts"), channel_id=channel,
                             user_id=str(event.get("user") or ""), is_thread_reply=True,
                             team_id=team_id, chat_type="group")
    return not wake


_WARNED: set[str] = set()


def _warn_once(message: str) -> None:
    if message not in _WARNED:
        _WARNED.add(message)
        logger.warning(message)


def _edited_reply(event: Any) -> dict | None:
    """The edited message of a ``message_changed`` as a plain message event, as Core normalises it."""
    if not isinstance(event, dict) or event.get("type") != "message" or event.get("subtype") != "message_changed":
        return None
    message = event.get("message")
    if not isinstance(message, dict):
        return None
    inner = {key: value for key, value in message.items() if key != "subtype"}
    inner["type"] = "message"
    for key in ("channel", "channel_type", "team"):
        if key in event and key not in inner:
            inner[key] = event[key]
    return inner


async def _drops(adapter: Any, body: dict, event: Any, context: Any) -> str | None:
    if is_thread_parent_bookkeeping(event):
        return "thread-parent message_changed"
    event = _edited_reply(event) or event  # an edited reply is gated like the reply itself, as in the fork
    channels = participation_channels()
    if channels is None or not unaddressed_thread_reply(event, _bot_user_ids(body, context)):
        return None
    if _has_mention_patterns(adapter):
        return None
    if needs_mention(_group_thread(event), str(event.get("channel") or ""), channels):
        return "un-addressed thread reply"
    team_id = str(event.get("team") or body.get("team_id") or "")
    if _group_thread(event) == "channel" and await _core_would_skip_in_free_channel(adapter, event, team_id):
        return "un-addressed reply in a thread the agent is not part of"
    return None


def middleware_for(adapter: Any):
    """Bolt global middleware for one Slack app, bound to that app's adapter: acknowledge and drop
    thread-parent bookkeeping and, when the participation rule is on, a plain un-addressed thread reply
    the agent must not take; pass everything else on."""
    async def slack_threads_middleware(body: dict, next: Any, context: Any = None) -> Any:  # noqa: A002 - Bolt's name
        try:
            event = body.get("event") if isinstance(body, dict) else None
            drop = await _drops(adapter, body, event, context)
            if drop:
                from slack_bolt.response import BoltResponse
                logger.debug("slack-threads: dropped %s ts=%s", drop, event.get("ts"))
                return BoltResponse(status=200, body="")  # acked, so Slack does not retry it
        except Exception as exc:  # noqa: BLE001 - never block Slack delivery
            logger.warning("slack-threads: middleware check failed, passing the event on: %s", exc)
        return await next()
    slack_threads_middleware.slack_threads_adapter = adapter
    return slack_threads_middleware


def wire(native: Any, adapter: Any) -> None:
    """``register_platform_handler`` factory: one middleware per Bolt app, bound to that app's adapter."""
    if native is None or getattr(native, _WIRED, False):
        return
    native.use(middleware_for(adapter))
    setattr(native, _WIRED, True)
    try:
        if participation_channels() is not None and any(
                callable(getattr(adapter, name, None)) and getattr(adapter, name)()
                for name in ("_slack_strict_mention", "_slack_thread_require_mention")):
            logger.warning("slack-threads: thread_participation_channels is set but strict_mention or "
                           "thread_require_mention is still on, so Core drops those thread replies first")
    except Exception:  # noqa: BLE001 - advisory only
        pass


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
        if platform != "slack" or getattr(event, "reply_expected", None) is True:
            return None  # not Slack, or addressed to the agent
        raw = getattr(event, "raw_message", None)
        kind = _group_thread(raw)
        if kind is None and getattr(source, "chat_type", None) == "group" and _thread_reply(raw):
            kind = "channel"  # Core's own chat type when the raw event carries no channel_type
        if not needs_mention(kind, source.chat_id, participation_channels()):
            return None
        return {"action": "skip", "reason": "slack_thread_reply_needs_mention"}
    except Exception as exc:  # noqa: BLE001 - a hook must never stop dispatch
        logger.warning("slack-threads: participation check failed: %s", exc)
        return None


def register(ctx: Any) -> None:
    ctx.register_hook("pre_gateway_dispatch", on_pre_gateway_dispatch)
    try:
        ctx.register_platform_handler("slack", wire)
    except Exception as exc:  # noqa: BLE001 - e.g. refused under host isolation; Core disposes a failed plugin
        # Keep the dispatch backstop rather than fail the whole plugin. It is partial (see README): without the
        # middleware, un-mentioned thread commands in unlisted channels and group DMs, un-mentioned replies in
        # threads the agent is not part of in listed free channels, and thread-root replays wherever Core would
        # answer the root as a new message get through.
        logger.warning("slack-threads: platform handler not registered (%s); only the dispatch check runs "
                       "(partial gating; use in-process plugins)", exc)
