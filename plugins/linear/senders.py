"""Who may instruct this agent from Linear: one fail-closed rule for every Agent Session input.

A refused input ends here. Its words are never passed on: not to a model turn, a session, memory, a task,
another agent or a log, and not later as background on the issue (``readable``). At most the operator's own fixed ``refusal_message`` goes back, once per Agent Session."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import diag
from .api import LinearError, RateLimited

MANAGED_CONFIG = Path("/etc/hermes/config.yaml")  # Hermes' managed config; a fixed path, so no setting can move it
REFUSAL_LIMIT = 2000  # characters of the operator's refusal message
UNOWNED_WAIT_S = 600.0  # this app's own delegation waits this long for its work to be linked here


class SenderRefused(LinearError):
    """The person Linear names as this input's sender may not instruct this agent. Final: never retried."""
    def __init__(self, *, named: bool = True) -> None:
        super().__init__("Linear input sender is not allowed", retryable=False)
        self.named = named  # Linear named the person: only then may the refusal message go back


class Unlinked(LinearError):
    """This app's own delegation arrived before the work it reports to was linked here: retried shortly."""


def _pinned() -> Any:
    """The list an administrator pinned in ``MANAGED_CONFIG``, which the agent cannot edit, or None. It beats
    everything the agent can set. The file is read here, not through Core's reader: an agent's own ``.env`` can
    make that one report an empty managed config (a config backend, the test flag) or forget another folder
    (``HERMES_MANAGED_DIR``, which is therefore not followed). Any doubt about the file raises (retryable)."""
    try:
        from hermes_yaml import safe_load
        value: Any = safe_load(MANAGED_CONFIG.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except Exception as exc:
        raise LinearError("The managed Linear sender allowlist could not be read") from exc
    for key in ("platforms", "linear", "allowed_users"):
        if value is None:
            return None
        if not isinstance(value, dict):
            raise LinearError("The managed Linear sender allowlist could not be read")
        if key not in value:
            return None
        value = value[key]
    return [] if value is None else value


def configured() -> set[str]:
    """The operator's list: the pinned one, else ``LINEAR_ALLOWED_USERS``, else ``platforms.linear.allowed_users``
    (read whether or not that platform is enabled). No list allows nobody. A list that cannot be read raises a retryable error,
    so the input waits: it is neither let through nor lost."""
    from gateway.platforms._shared import decode_json_list_literal, platform_gate_env
    raw: Any = _pinned()
    if raw is None:
        raw = platform_gate_env("LINEAR_ALLOWED_USERS") or None  # this profile's own value, never another's
    if raw is None:
        from hermes_cli.config import load_config_readonly
        config = load_config_readonly()
        # Core serves defaults or the last good config when config.yaml cannot be read.
        if not isinstance(config, dict) or getattr(config, "read_error", None) is not None:
            raise LinearError("The Linear sender allowlist could not be read")
        raw = config
        for key in ("platforms", "linear", "allowed_users"):
            if raw is None:
                return set()
            if not isinstance(raw, dict):
                raise LinearError("The Linear sender allowlist could not be read")
            raw = raw.get(key)
    if raw is None:
        return set()
    raw = decode_json_list_literal(raw)
    entries = raw.split(",") if isinstance(raw, str) else raw
    if not isinstance(entries, list) or any(not isinstance(entry, str) for entry in entries):
        raise LinearError("The Linear sender allowlist is not a list of user ids")
    return {entry.strip() for entry in entries if entry.strip()}


def allowed(user_id: Any, *, own: str | None, scope: dict[str, Any] | None) -> bool:
    """Whether this person may instruct the agent: named exactly, or the operator listed ``*``. The agent's own
    app never may, and specialist scope narrows the list further (its ids are exact, never ``*``)."""
    if not isinstance(user_id, str) or not user_id or user_id != user_id.strip() or user_id in ("*", own):
        return False
    if scope is not None and user_id not in scope.get("allowed_requester_ids", ()):
        return False
    return bool({user_id, "*"} & configured())


def readable(items: list[dict[str, Any]], *, own: str | None, scope: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The comments and activities on an issue that may reach a task or a model: this app's and allowed people's."""
    if scope is None and "*" in configured():
        return items
    keep = {author: author == own or allowed(author, own=own, scope=scope) for author in
            {item.get("user_id") for item in items}}
    return [item for item in items if keep[item.get("user_id")]]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _named(owner: Any, id_key: str, person_key: str) -> list[str]:
    """Every id Linear gives for one person, as sent: ``userId`` beside ``user.id``. A malformed one is ""."""
    owner = _dict(owner)
    person = owner.get(person_key)
    ids = [owner.get(id_key), person.get("id", "") if isinstance(person, dict) else person]
    return [value if isinstance(value, str) else "" for value in ids if value is not None]


def sender(event: dict[str, Any], own: str | None = None) -> str | None:
    """The person a signed Agent Session event names as its sender.

    None: this app's own delegation, which opens a session with no creator and this app as the author of its
    first activity. "": an input whose sender is missing or contradictory, which nobody may send. A follow-up
    is only ever its own author's, never the session creator's."""
    authors = _named(event.get("agentActivity"), "userId", "user")
    if event.get("action") == "created":
        creators = _named(event.get("agentSession"), "creatorId", "creator")
        if not creators:
            return None if own and authors == [own, own] and event.get("appUserId") == own else ""
        authors += creators
    return authors[0] if len(set(authors)) == 1 else ""


def require(bridge: Any, event: Any, received: float, attempts: int) -> None:
    """Refuse an Agent Session input from anyone not allowed, before anything else reads or acts on it.

    This app's own delegation passes when the issue's work is tracked here. That link may be a moment away, so
    an untracked one waits, then is refused too unless the operator allows anyone."""
    if not isinstance(event, dict) or event.get("type") != "AgentSessionEvent" or \
            event.get("action") not in ("created", "prompted"):
        return
    own = bridge._own_viewer()
    person = sender(event, own)
    if person is not None:
        if not bridge.sender_allowed(person):
            raise SenderRefused(named=bool(person) and person != own)
        return
    issue_id = _dict(_dict(event.get("agentSession")).get("issue")).get("id")
    if isinstance(issue_id, str) and bridge.store.get(issue_id):
        return
    if getattr(bridge.api, "specialist_scope", None) is None and "*" in configured():
        return
    if not attempts or bridge.clock() - received < UNOWNED_WAIT_S:
        raise Unlinked("No work here is linked yet to the issue this app delegated to itself")
    raise SenderRefused(named=False)


def refusal_message(value: Any) -> str | None:
    """The optional ``refusal_message`` setting; anything but usable text means refusing silently."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > REFUSAL_LIMIT:
        diag.warn("diag.config", "refused", "not_applied", kind="refusal_message")
        return None
    return value.strip()


def refused(bridge: Any, event: dict[str, Any], delivery: str, exc: SenderRefused) -> None:
    """Record one refusal by type and, when the operator set a message, queue it for that session."""
    session, activity = _dict(event.get("agentSession")), _dict(event.get("agentActivity"))
    issue_id, session_id = _dict(session.get("issue")).get("id"), session.get("id")
    stop = activity.get("signal") == "stop"
    diag.warn("session.admit", "refused", "sender_not_allowed", kind="stop" if stop else event["action"],
              iss=issue_id, evt=delivery)
    if (bridge.refusal_message and exc.named and all(isinstance(item, str) and item for item in (issue_id, session_id))):
        opened = event["action"] == "created" or set(_named(session, "creatorId", "creator")) == {sender(event)}
        bridge.store.queue_refusal(session_id, issue_id, opened, bridge.clock())


def deliver(bridge: Any) -> None:
    """Post due refusal messages. The attempt is saved before the send and the activity id is fixed by the
    session, so a restart or a repeated send never posts a second one. Never raises: reporting goes on."""
    try:
        _deliver(bridge)
    except Exception as exc:  # noqa: BLE001 - the saved attempt retries it
        diag.warn("outbox.retry", "held", "exception", kind="refusal", exc=type(exc).__name__)


def _work_live(bridge: Any, issue_id: str, session_id: str) -> bool:
    """Is the task this session started unfinished? A board that cannot be read raises."""
    row = bridge.store.get(issue_id)
    if not row or row.get("origin") != "native" or row.get("owner_ref") != session_id or not row.get("task_id"):
        return False
    try:
        status = bridge._native_task(issue_id)[1].status
    except RateLimited:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever the board said, ask again later
        raise LinearError("Tracked native work could not be read") from exc
    return bridge._session_completion_pending(row) if status == "done" else status != "archived"


def _deliver(bridge: Any) -> None:
    from .bridge import stable_uuid4
    while row := bridge.store.begin_refusal(bridge.clock()):
        session_id, issue_id = row["session_id"], row["issue_id"]
        if not bridge.refusal_message:
            bridge.store.settle_refusal(session_id, "failed")  # the operator has since removed it
            continue
        try:
            # A response ends the session. One that someone else opened and that is not answered yet, or that
            # live work reports to, gets a thought instead. An unreadable board is retried, never guessed.
            ends = ((row["opened"] or bridge.store.session_answered(issue_id, session_id))
                    and not _work_live(bridge, issue_id, session_id))
            bridge.api.create_refusal(stable_uuid4("refusal", bridge.profile, session_id), session_id, issue_id,
                                      {"type": "response" if ends else "thought", "body": bridge.refusal_message})
        except RateLimited:
            return  # the saved attempt retries it
        except LinearError as exc:
            if not exc.retryable:
                bridge.store.settle_refusal(session_id, "failed")
            diag.warn("outbox.retry", "retry" if exc.retryable else "failed", diag.exc_reason(exc), kind="refusal",
                      iss=issue_id, sess=session_id, attempt=row["attempts"])
        else:
            bridge.store.settle_refusal(session_id, "sent")
            diag.evt("content.write", "applied", kind="refusal", iss=issue_id, sess=session_id)
