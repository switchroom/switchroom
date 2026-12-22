"""Requests from Linear with no conversation: what the bridge does itself when the Linear platform is off.

A delegation starts, links or resumes the issue's one task; a message on live work becomes a note its worker
reads (and answers a waiting question); a Stop stops it. The person hears back in their Agent Session within
seconds, from fixed text: no model turn runs. A request is consumed only once it is decided, so ``take`` raises
to leave it in the inbox for a retry. Who may send one was already settled (senders.py)."""
from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Callable

from . import diag, senders
from .api import LinearError, RateLimited

# A start the bridge could not decide (a board lock, a race with another write, a refused bind) is
# retried by the inbox, then set aside for an operator once it is this old and has had this many tries
# (the inbox retries 5, 15, 35, 75, 155, 315 and 635 s after receipt: the eighth try parks it).
INTAKE_RETRY_S = 600.0
INTAKE_TRIES = 5
EARLY_S = 60.0
START_PARKED = ("This work still couldn't start, so the agent stopped retrying and nothing is running. An operator "
                "needs to check the agent's Linear inbox and retry it.")
READING = "Got it. Reading your comment now; the reply will appear here."
STARTING = "Got it. Checking the issue and any existing work now; updates will appear here."
WAITING = "This work couldn't start yet. The agent retries on its own and updates appear here; nothing is running yet."
WAITING_RATE = ("Linear is limiting requests right now, so this work hasn't started yet. The agent "
                "retries on its own and updates appear here; nothing is running yet.")
WAIT_KIND = "native-delegation-wait"
ELSEWHERE = "The agent already has this work from another request on this issue. Updates appear there and on the issue."
NOT_DELEGATED = "The agent works on issues delegated to it. Delegate this issue to it to start work."

ACTORLESS_COORDINATION = (
    "This provider assignment has no verified human requester. Do not label it as a human instruction. "
    "Inspect the current authorized issue, native work and saved effects. Coordinate only the remaining "
    "work allowed by this assignment, its completion contract and existing permissions. Reuse existing "
    "execution; keep stopped work stopped and uncertain effects pending. If authorization or a required "
    "capability cannot be established, record that precise boundary instead of claiming completion."
)


class Parked(LinearError):
    """The request waited long enough and its session was told: set the delivery aside for an operator."""


def say(bridge: Any, kind: str, issue_id: str, session_id: str, body: str) -> str:
    """One immediate thought in the session, posted once per session and ``kind``. Best effort: a thought
    that cannot be posted never holds the request."""
    from .bridge import stable_uuid4
    try:
        queued = bridge.store.enqueue("activity", {
            "id": stable_uuid4(kind, bridge.profile, issue_id, session_id), "issue_id": issue_id,
            "session_id": session_id, "one_try": True, "reporting_notice_version": 1,
            "requester_sessions": {issue_id: session_id},
            "content": {"type": "thought", "body": body}}, at=bridge.clock())
        if queued:
            bridge.flush(only_id=queued)
        return queued
    except (LinearError, ValueError) as exc:
        diag.warn("content.write", "failed", diag.exc_reason(exc), kind=kind, iss=issue_id, sess=session_id)
        return ""


def overdue(bridge: Any, tries: int, received: float) -> bool:
    return tries + 1 >= INTAKE_TRIES and bridge.clock() - received >= INTAKE_RETRY_S


def mention_comment(supplied, viewer_id, actor_id):
    """The human comment that started a mention session, or "" for a delegation.

    Linear opens every delegated session on a thread-root comment it writes itself
    ("This thread is for an agent session with ..."); that comment has no author.
    Only a comment a person wrote (its userId, never this app) is a mention.
    """
    comment = supplied.get("comment") if isinstance(supplied.get("comment"), dict) else {}
    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    body, author = comment.get("body"), comment.get("userId") or user.get("id")
    if (isinstance(body, str) and body.strip() and isinstance(author, str) and author.strip()
            and author != viewer_id):
        # The allowed person opened this session under someone else's comment: those words are not theirs.
        return body if author == actor_id else ("You were mentioned in a comment thread on this issue that someone "
                                                "else started. Read the issue, then ask what is needed.")
    return ""


def verified_stop(bridge: Any, event: dict[str, Any], issue_id: str, activity_id: str, stamp: float) -> bool:
    """Stop the linked task, or raise so the delivery is retried until the Stop is verified."""
    with bridge.lock(issue_id):
        binding = bridge.store.native_binding(issue_id)
        accepted = False
        try:
            accepted = bridge.handle_webhook(event)
        finally:
            key = f"stop:{issue_id}:{activity_id}"
            if accepted is not True and binding and bridge.store.native_intent(key) is None:
                # An unreadable/denied first attempt must not acquire a fresh
                # task generation when this same provider control is retried.
                bridge.store.native_intent_prepare(key, {"kind": "stop", "issue_id": issue_id,
                    "task_id": binding["task_id"], "profile": binding["profile"], "board": binding["board"],
                    "stamp": stamp, "control": "native-event-guard-v1",
                    "expected_event_id": None, "run_id": None})
                bridge.store.native_intent_settle(key, {"state": "reconcile", "reason": "Native task Stop was not verified"})
        if accepted is not True:
            raise LinearError("Native task Stop is held or unverified; provider delivery remains pending")
        return True


def take(bridge: Any, event: dict[str, Any], attempts: int, received: float,
         starting: Callable[[str], bool] = lambda issue_id: False) -> Any:
    """Decide one Agent Session request. Returning consumes the delivery; raising leaves it pending.

    ``starting``: is a delegation or mention on this issue still waiting in the inbox?"""
    from .bridge import activation_event_ms
    supplied = event.get("agentSession") or {}
    issue_id, session_id = (supplied.get("issue") or {}).get("id"), supplied.get("id")
    stamp = activation_event_ms(event)
    if (event.get("action") not in ("created", "prompted") or not issue_id or not session_id or stamp is None
            or bridge.activation_cutoff_ms is not None and stamp < bridge.activation_cutoff_ms):
        return bridge.handle_webhook(event)  # ignored or answered there: nothing to act on
    prompted = event["action"] == "prompted"
    activity_id = (event.get("agentActivity") or {}).get("id") if prompted else None
    scoped = (getattr(bridge.api, "specialist_scope", None) or {}).get("requester_basis") == "agent_session"
    with (bridge.api.requester_session(session_id, activity_id=activity_id) if scoped else nullcontext(),
          bridge._priority("essential")):
        # Read here so that a request Linear cannot vouch for right now is retried, never dropped.
        issue, activity = bridge._specialist_session_event(event, issue_id, session_id)
        if activity.get("signal") == "stop" and prompted:
            return verified_stop(bridge, event, issue["id"], str(activity.get("id") or ""), stamp)
        if bridge.store.scope_fenced(issue["id"]):
            return diag.because("scope_fenced", None)
        if prompted:
            with bridge.lock(issue["id"]):
                row, ours = bridge.store.get(issue["id"]), (issue.get("delegate") or {}).get("id") == bridge._own_viewer()
                # Linear may deliver a message before the delegation it follows.
                early = not row and ours and bridge.clock() - received < EARLY_S
                return bridge._prompted(event, issue, session_id, row, activity, wait=early or starting(issue["id"]))
        person = supplied.get("creatorId") or (supplied.get("creator") or {}).get("id")
        words = mention_comment(supplied, bridge._own_viewer(), person) if person else ""
        if words:
            if (bridge.note(issue["id"], session_id, session_id, words)
                    or bridge.store.native_intent(f"comment:{issue['id']}:{session_id}")):
                return True  # passed on now, or by an earlier delivery of this mention
            if not bridge.store.get(issue["id"]) and (issue.get("delegate") or {}).get("id") != bridge._own_viewer():
                bridge._decline(issue["id"], session_id, NOT_DELEGATED, activity_id=session_id)
                return True
        prompt = f"The message that started this work:\n{words}" if words else "" if person else ACTORLESS_COORDINATION
        return _start(bridge, event, issue["id"], session_id, bool(person), prompt, attempts, received)


def _start(bridge: Any, event: dict[str, Any], issue_id: str, session_id: str, person: bool, prompt: str,
           attempts: int, received: float) -> bool:
    key = (issue_id, session_id)
    if person:
        say(bridge, "native-session-ack", issue_id, session_id, STARTING)  # Linear expects a response in seconds
    bridge.session_notices[key] = False
    error, accepted = None, False
    try:
        accepted = bridge.handle_webhook(event, assignment_prompt=prompt)
    except senders.SenderRefused:
        bridge.session_notices.pop(key, None)
        raise
    except Exception as exc:  # noqa: BLE001 - told below, then retried by the inbox
        error = exc
    told = bridge.session_notices.pop(key, False)  # a decline already said what is needed
    if accepted is True:
        row = bridge.store.get(issue_id)
        if (person and not told and row and row.get("owner_ref") != session_id
                and not bridge.store.session_answered(issue_id, session_id)):
            # A newer request started the work while this one waited: end this session too.
            bridge._decline(issue_id, session_id, ELSEWHERE, activity_id=session_id)
        return True
    if (error is None or isinstance(error, (ValueError, TypeError))) and overdue(bridge, attempts, received):
        if not told:
            bridge._decline(issue_id, session_id, START_PARKED, activity_id=session_id)
        raise Parked("Delegated work could not be started")
    diag.warn("session.admit", "held", "admission_failed" if error else "admission_held", iss=issue_id, sess=session_id,
              attempt=attempts + 1, exc=type(error).__name__ if error else None)
    if person and not told:
        say(bridge, WAIT_KIND, issue_id, session_id, WAITING_RATE if isinstance(error, RateLimited) else WAITING)
    if error is not None:
        # Linear's own errors keep their type; any other is retried too, not given up after three tries.
        raise error if isinstance(error, LinearError) else LinearError("Delegated work could not be started") from error
    raise LinearError("Delegated work admission is held; provider delivery remains pending")
