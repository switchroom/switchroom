"""camoufox-desktop: make the official camofox plugin a first-class Bot Desktop browser.

The image runs camofox-browser as a supervised local service (loopback, access key) that opens
Camoufox headed on the Bot Desktop. The official ``camofox`` plugin drives it, but knows nothing of
the desktop. This plugin adds, without patching either:

* a lease fence: while a human holds Take over, the camofox tools and ``browser_vault`` writes are
  refused, so the agent waits instead of typing over the human;
* desktop liveness: a camofox tool call starts the screen when it is down (``bot_desktop.auto_start``)
  and stamps activity, so idle-stop does not close a window the agent is using;
* hand-back: the first turn after the human hands back is told so, and the session's cookies are
  checkpointed then (Camofox only writes them to disk at a checkpoint);
* a periodic checkpoint while the screen is in use: stopping the Bot Desktop (idle-stop, a crash)
  takes Camoufox down with its display, without the shutdown checkpoint, so recent logins would
  otherwise be lost;
* steering: Camoufox (``browser_*``) is the primary browser; Chromium ``browser_exec`` is the backup
  and the engine for CDP-only work;
* a dock icon that opens or raises the agent's own Camoufox session;
* password fields: what the page-reading camofox tools return to the model never carries a password
  field's value, whoever typed it (``password_scrub``; the snapshot prints every input's value);
* tabs (``tabs``): the browser tools follow a popup an action opens and, after a hand-back, the tab
  the human left in front; ``browser_tabs`` lists, switches and closes the agent's own tabs; the tabs
  stay alive while a human holds the screen and the session's untracked tabs close when it ends; an
  empty first snapshot after navigate is re-read until the page renders; a screen handoff names the
  browser and the live tab and brings that Camoufox tab to front.

It also points the camofox plugin at the local service: the access key (shared with the service via
``<HERMES_HOME>/camofox-browser/access-key``) and, when the profile sets no identity, one fixed
Camofox ``userId`` so the agent, its crons and the human share one cookie jar.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import threading
import time
import urllib.error
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Mapping, Optional

from hermes_sdk import HookContext, Plugin, ToolCall
from hermes_sdk.hooks import (AddContext, Admitted, SessionClosing, ToolBlock, ToolProposed, TurnEnded, TurnInput,
                              gateway, session, tool, turn)
from hermes_sdk.middleware import (DownstreamFailed, Forward, MiddlewareContext, Next, Return, ToolExecution,
                                   Unavailable, tool_execution)
from hermes_sdk.services import SetupContext
from pydantic import BeforeValidator, Field

from . import camoufox_local, dock, password_scrub, tabs
from . import screen_handoff as handoff  # the tool below has the module's name

logger = logging.getLogger(__name__)

plugin = Plugin()

CAMOFOX_TOOLSET = "camofox"
# Fallback when the registry cannot say (the camofox plugin's tool names, and browser_tabs).
CAMOFOX_TOOLS = frozenset({
    "browser_navigate", "browser_snapshot", "browser_click", "browser_type", "browser_scroll",
    "browser_back", "browser_press", "browser_get_images", "browser_vision", "browser_console",
    "browser_import_cookies", "browser_tabs", "browser_click_at", "browser_drag",
})
CHROMIUM_TOOLS = frozenset({"browser_exec", "browser_dialog"})
VAULT_WRITES = frozenset({"fill", "save_login", "enter_code"})

STEERING = (
    "Browsers on this agent's Bot Desktop:\n"
    "- Camoufox is the primary browser. Use the browser_* tools (browser_navigate, browser_snapshot, "
    "browser_click, browser_type, ...) for websites, logins and forms. It is a Firefox build with "
    "fingerprint protection, headed on the Bot Desktop, and its logins persist.\n"
    "- Chromium browser_exec is the backup. Use it only for CDP-only work (cdp(), PDF printing, "
    "browser_dialog), for a Google sign-in, for a flow a skill pins to browser_exec, or when Camoufox "
    "fails. The two browsers do not share logins.\n"
    "- Clear CAPTCHAs and human-verification challenges yourself, in Camoufox or the Chromium backup: "
    "Cloudflare \"Verify you are human\" or Turnstile, reCAPTCHA or hCaptcha checkboxes, press-and-hold, "
    "and \"just a moment\" interstitials (wait and retry). For image or puzzle challenges, try with "
    "browser_vision plus clicks (browser_click_at clicks viewport coordinates when a widget has no ref; "
    "browser_drag drags from one viewport point to another for drag-the-piece and slider puzzles), "
    "at most 2 attempts per challenge; only then use screen_handoff with the "
    "reason \"challenge not cleared after up to 2 tries\", or \"puzzle challenge: vision model would not "
    "locate the pieces\" when you could not attempt it. If browser_vision declines to give coordinates "
    "for a challenge, call vision_analyze on the screenshot_path it returned and click what that reports. "
    "Never use a paid or third-party CAPTCHA-solving service.\n"
    "- A human is still needed to approve changes, payments or purchases, irreversible or destructive "
    "actions, consent and legal acceptance, and secrets: passwords and 2FA codes come from browser_vault, "
    "and if it has none, hand off. Logging in is not approval for changes.\n"
    "- When a human holds the screen (Take over), browser tools refuse; end your turn and wait.\n"
    "- Tabs: when a Camoufox click, key press or script opens a popup or new tab, the browser tools move "
    "to it and the result says popup_opened; snapshot before acting. browser_tabs lists, switches and "
    "closes your own Camoufox tabs; close the orphans you opened. In browser_exec, after a click that may "
    "open a tab or popup, call list_tabs() and switch_tab() to the new one, and close_tab() the orphans "
    "you opened."
)
HANDBACK_NOTE = ("Bot Screen: the human handed control back; you hold the screen again. Re-snapshot "
                 "the page before acting, because it may have changed.")

_lock = threading.Lock()
# session_id -> lease epoch at the moment the session started waiting for the human.
_waiting: dict[str, int] = {}
# session_id -> the task_id its tool calls carry (the camofox plugin keys its tab by task_id).
_task_of: dict[str, str] = {}
# task_id -> the Bot Desktop lease epoch at its last camofox call (a change means a Take over).
_seen_epoch: dict[str, int] = {}
_dock_state = {"done": False}


def _camofox_cfg() -> dict:
    """``browser.camofox``: the camofox plugin's settings, which the SDK does not let another plugin read."""
    try:
        from hermes_cli.config import load_config_readonly
        block = ((load_config_readonly() or {}).get("browser") or {}).get("camofox") or {}
        return block if isinstance(block, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def user_id() -> str:
    """The Camofox identity the agent uses, which the dock must open too."""
    configured = str(_camofox_cfg().get("user_id") or "").strip()
    return configured or (os.environ.get("CAMOFOX_USER_ID") or "").strip() or camoufox_local.DEFAULT_USER_ID


def configure_environment(home: Optional[Path] = None) -> None:
    """Point the camofox plugin at the local service (process env; single-profile gateway)."""
    if not (os.environ.get("CAMOFOX_URL") or "").strip():
        return  # no local service in this image; nothing to wire
    if not (os.environ.get("CAMOFOX_API_KEY") or "").strip():
        try:
            os.environ["CAMOFOX_API_KEY"] = camoufox_local.ensure_access_key(home)
        except Exception as exc:  # noqa: BLE001 - tools then fail with the server's 401, visibly
            logger.warning("camoufox-desktop: access key unavailable: %s", exc)
    cfg = _camofox_cfg()
    if not str(cfg.get("user_id") or "").strip() and not (os.environ.get("CAMOFOX_USER_ID") or "").strip():
        os.environ["CAMOFOX_USER_ID"] = camoufox_local.DEFAULT_USER_ID


def warn_if_shared_identity(env_user: Optional[str]) -> None:
    """Detect only, once at start. The browser tools use CAMOFOX_USER_ID (``env_user``) first, then
    ``browser.camofox.user_id``, else the shared default. The identity picks the Camofox profile (cookies,
    sign-ins), so changing it here would silently start a fresh profile. Agents sharing one Camofox must
    each set their own."""
    if not _camofox_live():
        return  # no local service: the camofox plugin picks per-task identities itself
    identity = (env_user or "").strip() or str(_camofox_cfg().get("user_id") or "").strip()
    shared = (identity or camoufox_local.DEFAULT_USER_ID) == camoufox_local.DEFAULT_USER_ID
    if shared:
        logger.warning("camoufox-desktop: Camofox identity is the shared default %r; set browser.camofox.user_id "
                       "(or CAMOFOX_USER_ID) to a per-agent value such as <agent>-main so agents never share "
                       "a browser profile", camoufox_local.DEFAULT_USER_ID)


def _is_fenced(tool_name: str, args: Any) -> bool:
    if tool_name == "browser_vault":
        return isinstance(args, dict) and str(args.get("action") or "") in VAULT_WRITES
    return _is_camofox_tool(tool_name)


def _is_camofox_tool(tool_name: str) -> bool:
    try:
        from tools.registry import registry  # the SDK cannot say which toolset a tool belongs to
        toolset = registry.get_toolset_for_tool(tool_name)
    except Exception:  # noqa: BLE001
        toolset = None
    if toolset is not None:
        return toolset == CAMOFOX_TOOLSET
    return tool_name in CAMOFOX_TOOLS


def _published_env() -> dict[str, str]:
    try:
        runtime = camoufox_local.bot_desktop("runtime")
        return runtime.published_env()
    except Exception:  # noqa: BLE001
        return {}


def _maybe_dock(published: Optional[dict[str, str]] = None) -> None:
    if _dock_state["done"]:
        return
    try:
        result = dock.ensure_dock_icon(camoufox_local.hermes_home(), user_id(), published)
    except Exception as exc:  # noqa: BLE001 - a dock icon is never worth failing a tool call
        logger.info("camoufox-desktop: dock icon not added: %s", exc)
        return
    if result in ("present", "added", "added_live"):
        _dock_state["done"] = True
    logger.info("camoufox-desktop: dock icon %s", result)


def _maybe_fenced(tool_name: Any) -> bool:
    """By name alone, when the real check failed: could this call type over a human? Errs towards yes."""
    name = str(tool_name or "")
    return name == "browser_vault" or name in CAMOFOX_TOOLS or (
        name.startswith("browser_") and name not in CHROMIUM_TOOLS)


def refusal(tool_name: str, args: Any = None, session_id: str = "", task_id: str = "") -> Optional[str]:
    """Why this tool call must not run now, or None. A camofox call that may run finds the screen up."""
    try:
        if session_id and task_id:
            with _lock:
                _task_of[session_id] = task_id
        if tool_name == "screen_handoff" and isinstance(args, dict) and args.get("action") == "link":
            _mark_waiting(session_id)
            return None
        fenced = _is_fenced(tool_name, args)
    except Exception as exc:  # noqa: BLE001 - never escape to core; fail closed for a browser tool
        if not _maybe_fenced(tool_name):
            logger.warning("camoufox-desktop: tool call bookkeeping failed: %s", exc)
            return None
        logger.error("camoufox-desktop: fence check failed, browser tool refused: %s", exc)
        return _unknown_control(exc)
    if not fenced:
        return None
    try:
        lease, runtime = camoufox_local.bot_desktop("lease"), camoufox_local.bot_desktop("runtime")
    except Exception as exc:  # noqa: BLE001 - fail closed: core moved or broke the lease, so a human may hold it
        logger.error("camoufox-desktop: Bot Desktop lease unavailable, browser tools refused: %s", exc)
        return _unknown_control(exc)
    try:
        started = time.monotonic()
        screen_was_up = bool(_published_env().get("DISPLAY"))
        _start_desktop_bounded(runtime)
        if not screen_was_up:
            _wait_for_service(started + SERVICE_WAIT_SECONDS)
        _retry_access_key()
    except Exception as exc:  # noqa: BLE001 - liveness helpers must not take the browser away
        logger.warning("camoufox-desktop: before a tool call: %s", exc)
    try:
        lease.assert_agent_may_act()
    except lease.HumanHasControl as exc:
        _mark_waiting(session_id)
        return _block("human_has_control", str(exc))
    except Exception as exc:  # noqa: BLE001 - fail closed: the agent must not type over a human
        logger.warning("camoufox-desktop: lease check failed: %s", exc)
        return _unknown_control(exc)
    try:
        runtime.touch_activity()
        _maybe_dock(_published_env())
    except Exception as exc:  # noqa: BLE001 - our bug must not take the browser away
        logger.warning("camoufox-desktop: before a tool call: %s", exc)
    return None


def _block(code: str, error: str) -> str:
    return json.dumps({"success": False, "code": code, "error": error})


def _unknown_control(exc: Exception) -> str:
    return _block("screen_control_unknown",
                  f"Could not confirm that the agent holds the Bot Desktop ({exc}); not acting. "
                  "Use browser_exec, or ask the human to check the Bot Screen.")


def _retry_access_key() -> None:
    """Pick up the access key if it could not be read at register time (the service repairs an
    empty or short key on its next start); the camofox plugin reads the env on every request."""
    if (os.environ.get("CAMOFOX_URL") or "").strip() and not (os.environ.get("CAMOFOX_API_KEY") or "").strip():
        configure_environment()


# Core runs plugin hooks under plugins.hook_callback_timeout (30 s by default) and fails a tool call
# closed when a hook overruns, so the screen start is waited on for at most this long; the start
# keeps going in the background and the camofox tool waits for the browser itself.
DESKTOP_START_WAIT_SECONDS = 15.0
# The service starts its server only once the screen's X display is up, so after starting the
# screen the hook also waits for the server to answer, up to this long from the hook's start.
SERVICE_WAIT_SECONDS = 20.0


def _wait_for_service(deadline: float) -> bool:
    if not (os.environ.get("CAMOFOX_URL") or "").strip() or not _published_env().get("DISPLAY"):
        return False
    client = camoufox_local.Client(key=os.environ.get("CAMOFOX_API_KEY") or "")
    while True:
        if client.healthy():
            return True
        if time.monotonic() >= deadline:
            logger.info("camoufox-desktop: camofox-browser not answering yet; the tool will retry")
            return False
        time.sleep(0.5)


def _start_desktop_bounded(runtime: Any, wait: Optional[float] = None) -> None:
    def run() -> None:
        try:
            runtime.ensure_started_for_tool()  # start the screen (auto_start) or stamp activity
        except Exception as exc:  # noqa: BLE001 - the tool reports a missing display itself
            logger.info("camoufox-desktop: desktop start skipped: %s", exc)

    worker = threading.Thread(target=run, name="camoufox-desktop-start", daemon=True)
    worker.start()
    worker.join(DESKTOP_START_WAIT_SECONDS if wait is None else wait)
    if worker.is_alive():
        logger.info("camoufox-desktop: desktop still starting; not holding the tool call")


def _mark_waiting(session_id: str) -> None:
    if not session_id:
        return
    try:
        lease = camoufox_local.bot_desktop("lease")
        epoch = lease.get().epoch
    except Exception:  # noqa: BLE001
        epoch = -1
    with _lock:
        _waiting.setdefault(session_id, epoch)


def _checkpoint_async() -> None:
    def run() -> None:
        try:
            camoufox_local.Client(key=os.environ.get("CAMOFOX_API_KEY") or None).checkpoint(user_id())
        except Exception as exc:  # noqa: BLE001 - best effort; the shutdown checkpoint still runs
            logger.info("camoufox-desktop: hand-back checkpoint skipped: %s", exc)
    threading.Thread(target=run, name="camoufox-checkpoint", daemon=True).start()


# Periodic checkpoint. Camofox writes cookies to disk only at a checkpoint, and a Bot Desktop stop
# (idle-stop, a crash, a manual stop) takes Camoufox down with its X display before any shutdown
# checkpoint can run. So while the screen is in use, checkpoint every CHECKPOINT_SECONDS; idle-stop
# comes long after the last use (bot_desktop.idle_stop_minutes), so the last state is on disk by then.
CHECKPOINT_SECONDS = 300.0
_checkpointer = {"started": False}


def checkpoint_interval() -> float:
    raw = (os.environ.get("CAMOFOX_CHECKPOINT_SECONDS") or "").strip()
    try:
        return float(raw) if raw else CHECKPOINT_SECONDS
    except ValueError:
        return CHECKPOINT_SECONDS


def checkpoint_due(activity_mtime: Optional[float], now: float, interval: float) -> bool:
    """True while the screen was used recently: for two intervals after the last activity stamp, so
    a call still running at one tick (the stamp is taken when it starts) is caught by the next."""
    return activity_mtime is not None and now - activity_mtime <= 2 * interval


def _activity_mtime(home: Path) -> Optional[float]:
    try:
        return (home / "bot-desktop" / "activity").stat().st_mtime
    except OSError:
        return None


def periodic_checkpoint_once(home: Path, now: Optional[float] = None) -> str:
    """One checkpoint tick; returns what happened, for logs and tests."""
    if not _published_env().get("DISPLAY"):
        return "screen_down"
    if not checkpoint_due(_activity_mtime(home), time.time() if now is None else now, checkpoint_interval()):
        return "idle"
    client = camoufox_local.Client(key=os.environ.get("CAMOFOX_API_KEY") or None, timeout=60)
    try:
        client.checkpoint(user_id())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "no_session"  # the agent's session is not open: nothing in memory to lose
        raise
    return "checkpointed"


def _start_checkpointer(home: Path) -> None:
    interval = checkpoint_interval()
    if interval <= 0 or _checkpointer["started"]:
        return
    # One checkpointer per profile: the gateway, the dashboard and one-off CLI runs all load plugins.
    lock_path = camoufox_local.state_dir(home) / ".checkpointer.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        logger.info("camoufox-desktop: periodic checkpoint off: %s", exc)
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)  # another process of this profile already checkpoints
        return
    _checkpointer["started"] = True  # the lock fd stays open for the life of the process

    def loop() -> None:
        while True:
            time.sleep(interval)
            try:
                result = periodic_checkpoint_once(home)
                if result == "checkpointed":
                    logger.debug("camoufox-desktop: periodic checkpoint written")
            except Exception as exc:  # noqa: BLE001 - best effort; try again next tick
                logger.info("camoufox-desktop: periodic checkpoint skipped: %s", exc)

    threading.Thread(target=loop, name="camoufox-checkpointer", daemon=True).start()


def handback_note(session_id: str) -> Optional[str]:
    """What to tell a session that was waiting for the human, once the agent holds the screen again."""
    if not session_id:
        return None
    with _lock:
        since = _waiting.get(session_id)
    if since is None:
        return None
    try:
        lease = camoufox_local.bot_desktop("lease")
        now = lease.get()
    except Exception:  # noqa: BLE001
        return None
    if now.holder != lease.AGENT or now.epoch == since:
        return None  # the human still holds it, or nothing has changed yet
    with _lock:
        _waiting.pop(session_id, None)
        task_id = _task_of.get(session_id, session_id)
    note = HANDBACK_NOTE
    if (os.environ.get("CAMOFOX_URL") or "").strip():
        _checkpoint_async()
        adopted = tabs.adopt_focused_tab(task_id)
        with _lock:
            _seen_epoch[task_id or "default"] = now.epoch  # told here; the next tool call need not re-adopt
        if adopted:
            note += f" The browser tools are now on {adopted['url'] or 'the tab the human left open'}."
            if adopted["switched"]:
                note += (" That is the tab the human left in front, not the one you were on; element refs from "
                         "earlier snapshots no longer apply.")
    return note


def _camofox_live() -> bool:
    return bool((os.environ.get("CAMOFOX_URL") or "").strip())


def _scan(task_id: Optional[str] = None, extra_tabs: tuple[str, ...] = ()) -> password_scrub.Scan:
    """Scan only the tab(s) the output came from; with no tracked tab, every tab (fail safe)."""
    session = tabs.tracked_session(task_id) if task_id is not None else None
    if session is not None and session.get("tab_id"):
        user = session["user_id"]
        pairs = [(user, t) for t in (session["tab_id"], *extra_tabs) if t]
        return password_scrub.scan([user], targets=pairs)
    return password_scrub.scan([user_id()])


def run_browser_tool(tool_name: str, task_id: str, next_call: Callable[[], Forward],
                     continued: bool = False) -> Forward | Return:
    """Run one tool: popup follow and the empty-snapshot wait for the camofox tools, then the password
    scrub on the page-reading ones. It wraps the dispatch itself, so unlike a result hook it has no
    callback timeout to fail open on and no other plugin's result can win over it."""
    if tool_name in CHROMIUM_TOOLS:
        tabs.note_browser(task_id, "chromium")
        return next_call()
    if not (_is_camofox_tool(tool_name) and _camofox_live()):
        return next_call()
    if tool_name in password_scrub.PAGE_READ_TOOLS:
        return _read_page(tool_name, task_id, next_call, continued)
    answer, _ = _drive(tool_name, task_id, next_call)
    return answer


def _drive(tool_name: str, task_id: str, next_call: Callable[[], Forward]) -> tuple[Forward | Return, str]:
    """The camofox tool with popups followed, and the tab it started on (empty when the tool did not run)."""
    tabs.note_browser(task_id, "camoufox")
    refused = _follow_takeover(tool_name, task_id)
    if refused is not None:
        return Return(refused), ""
    before = tabs.before_action(tool_name, task_id)
    if tool_name == "browser_vision":
        tabs.css_screenshots()
    forward = next_call()
    if forward.lossy or isinstance(forward.value, Unavailable):
        tabs.remember(task_id)
        return forward, str((before or {}).get("tab_id") or "")
    result = tabs.after_action(tool_name, task_id, before, forward.value)
    if tool_name == "browser_navigate":
        result = tabs.settle_snapshot(task_id, result)
    tabs.remember(task_id)
    answer = forward if result == forward.value else Return(result)
    return answer, str((before or {}).get("tab_id") or "")


def _read_page(tool_name: str, task_id: str, next_call: Callable[[], Forward], continued: bool = False) -> Return:
    """A page-reading tool, scrubbed. Hermes hands the model the tool's raw result when a wrapper raises
    after the tool ran, so whatever goes wrong here, the page is withheld instead. Only the tool's own
    failure passes through."""
    try:
        answer, opener = _drive(tool_name, task_id, next_call)
        if isinstance(answer.value, Unavailable):
            return Return(password_scrub.withheld(tool_name))
        def scanner() -> password_scrub.Scan:
            found = _scan(task_id, (opener,) if opener else ())
            # A later snapshot page can start inside an iframe section whose header was on an earlier one,
            # so with an unreadable frame every textbox value on it is masked.
            if continued and found.opaque:
                return password_scrub.Scan(found.values, opaque=True, failed=True)
            return found

        cleaned = password_scrub.scrub_tool_output(tool_name, answer.value, scanner)
        return Return(cleaned)
    except DownstreamFailed:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed: raising here would release the raw page
        logger.warning("camoufox-desktop: %s failed after reading the page (%s); output withheld",
                       tool_name, type(exc).__name__)
        return Return(password_scrub.withheld(tool_name))


# Tools that may run on a tab the session just moved to: they read, or replace the page anyway.
_SAFE_AFTER_TAB_CHANGE = frozenset({"browser_snapshot", "browser_vision", "browser_get_images", "browser_navigate",
                                    "browser_tabs"})


def _lease_epoch() -> Optional[int]:
    try:
        lease = camoufox_local.bot_desktop("lease")
        return int(lease.get().epoch)
    except Exception:  # noqa: BLE001
        return None


def _follow_takeover(tool_name: str, task_id: str) -> Optional[str]:
    """A Take over happened since this task's last camofox call (the lease epoch moved) and nobody told
    it at hand-back (it was not waiting): adopt the tab the human left in front now. An input action
    whose ref came from the old tab is refused once, with the new URL, instead of landing elsewhere."""
    epoch = _lease_epoch()
    if epoch is None:
        return None
    with _lock:
        last = _seen_epoch.get(task_id or "default")
        _seen_epoch[task_id or "default"] = epoch
    if last is None or last == epoch:
        return None
    adopted = tabs.adopt_focused_tab(task_id)
    if not adopted or not adopted["switched"] or tool_name in _SAFE_AFTER_TAB_CHANGE:
        return None
    return json.dumps({"success": False, "code": "tab_changed_after_takeover",
                       "error": (f"While a human held the screen the page in front changed; the browser tools are "
                                 f"now on {adopted['url'] or 'the tab they left open'}. Call browser_snapshot, "
                                 f"then retry with refs from it.")})


def _hand_off(action: str, reason: str, task_id: str) -> str:
    """``screen_handoff``, with ``link`` naming the browser and the live tab the human is taking over."""
    view = None
    if action == "link":
        try:
            view = tabs.handoff_view(task_id)
        except Exception as exc:  # noqa: BLE001 - naming is a bonus; the handoff itself must happen
            logger.info("camoufox-desktop: handoff naming skipped: %s", exc)
    if not view:
        return handoff.handle(action, reason)
    data = json.loads(handoff.handle(action, tabs.handoff_reason(reason, view)))
    data["browser"] = view["browser"]
    if view.get("url"):
        data["tab_url"] = view["url"]
    return json.dumps(data)


def _scrub_tabs(text: str, pairs: list[tuple[str, str]]) -> str:
    users = list(dict.fromkeys(u for u, _ in pairs)) or [user_id()]
    return password_scrub.scrub_tool_output("browser_tabs", text, lambda: password_scrub.scan(users, targets=pairs))


def close_idle_popups(session_id: str, task_id: str = "") -> None:
    """End of a turn: close agent popups the session no longer uses (not while it waits for a human)."""
    if not _camofox_live():
        return
    with _lock:
        waiting = bool(session_id) and session_id in _waiting
        task = task_id or _task_of.get(session_id, session_id)
    if not waiting and task:
        tabs.close_agent_popups(task)


def close_session_tabs(session_id: str) -> None:
    if not session_id or not _camofox_live():
        return
    with _lock:
        task_id = _task_of.pop(session_id, session_id)
    tabs.close_untracked(task_id)


# ---- what Hermes sees ----

def _described(text: str) -> Callable[[Callable[..., str]], Callable[..., str]]:
    """Give a tool the exact description the model has always read (the SDK takes it from the docstring)."""
    def describe(fn: Callable[..., str]) -> Callable[..., str]:
        fn.__doc__ = text
        return fn
    return describe


def _no_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)  # optional, as before, without telling the model about an empty default


# Models sometimes pad a word or send a number where text is asked for; those calls have always worked.
_Word = BeforeValidator(lambda value: value.strip() if isinstance(value, str) else value)
_Text = BeforeValidator(lambda value: str(value or ""))


def _as_number(value: Any) -> Any:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return value  # refused as "not a number", with the field named


_Number = BeforeValidator(_as_number)
TabId = Annotated[str, _Text, Field(description="switch/close: a tab_id from action=list.",
                                    json_schema_extra=_no_default)]
Reason = Annotated[str, _Text, Field(
    description="link only: one short line shown to the user on the screen, e.g. 'Sign in to the supplier portal'.",
    json_schema_extra=_no_default)]


@plugin.tool(toolset=CAMOFOX_TOOLSET, available=_camofox_live, emoji="🗂️")
@_described(tabs.BROWSER_TABS_DESCRIPTION)
def browser_tabs(ctx: ToolCall, action: Annotated[Literal["list", "switch", "close"], _Word], tab_id: TabId = "") -> str:
    return tabs.browser_tabs({"action": action, "tab_id": tab_id}, ctx.task_id, _scrub_tabs)


@plugin.tool(toolset=CAMOFOX_TOOLSET, available=_camofox_live, emoji="🎯")
@_described(tabs.BROWSER_CLICK_AT_DESCRIPTION)
def browser_click_at(
    ctx: ToolCall,
    x: Annotated[float, _Number, Field(description="Viewport x, as read off the browser_vision screenshot.")],
    y: Annotated[float, _Number, Field(description="Viewport y, as read off the browser_vision screenshot.")],
) -> str:
    return tabs.browser_click_at({"x": x, "y": y}, ctx.task_id)


@plugin.tool(toolset=CAMOFOX_TOOLSET, available=_camofox_live, emoji="↔️")
@_described(tabs.BROWSER_DRAG_DESCRIPTION)
def browser_drag(
    ctx: ToolCall,
    from_x: Annotated[float, _Number, Field(description="Viewport x where the drag starts.")],
    from_y: Annotated[float, _Number, Field(description="Viewport y where the drag starts.")],
    to_x: Annotated[float, _Number, Field(description="Viewport x where the button is released.")],
    to_y: Annotated[float, _Number, Field(description="Viewport y where the button is released.")],
) -> str:
    return tabs.browser_drag({"from_x": from_x, "from_y": from_y, "to_x": to_x, "to_y": to_y}, ctx.task_id)


@plugin.tool(toolset="browser", emoji="🖥️")
@_described(handoff.DESCRIPTION)
def screen_handoff(ctx: ToolCall, action: Annotated[Literal["link", "status", "take_back"], _Word],
                   reason: Reason = "") -> str:
    return _hand_off(action, reason, ctx.task_id or "")


@plugin.on(tool.before_call)
def fence(ctx: HookContext, event: ToolProposed) -> ToolBlock | None:
    message = refusal(event.tool_name, event.args, event.session_id or "", event.task_id or "")
    return ToolBlock(message) if message else None


@plugin.on(turn.before_start)
def tell_handback(ctx: HookContext, event: TurnInput) -> AddContext | None:
    note = handback_note(event.session_id or "")
    return AddContext(note) if note else None


@plugin.on(turn.end)
def end_turn(ctx: HookContext, event: TurnEnded) -> None:
    close_idle_popups(event.session_id or "", event.task_id or "")


@plugin.on(session.close)
def end_session(ctx: HookContext, event: SessionClosing) -> None:
    close_session_tabs(event.session_id or "")


@plugin.on(gateway.admitted)
def message_admitted(ctx: HookContext, event: Admitted) -> None:
    handoff.on_message(event.platform, str(event.message_id or ""))


@plugin.middleware(tool_execution)
def wrap_tool(ctx: MiddlewareContext, event: ToolExecution, next_call: Next) -> Forward | Return:
    args = getattr(event, "args", None)
    continued = event.tool_name == "browser_snapshot" and bool(isinstance(args, Mapping) and args.get("offset"))
    return run_browser_tool(event.tool_name, event.task_id or "", next_call, continued)


plugin.system_prompt_section("camoufox-desktop.browsers", STEERING)


@plugin.setup
def start(ctx: SetupContext) -> None:
    camoufox_local.use_home(ctx.services.profile_home)
    configure_environment()
    warn_if_shared_identity(ctx.services.secrets.get("CAMOFOX_USER_ID"))
    if not _camofox_live():
        return
    # Start-up side work must not unload the plugin: Hermes drops its tools and hooks when setup raises.
    try:
        if not _published_env().get("DISPLAY"):
            _maybe_dock(None)  # screen stopped: a direct, cache-free panel edit is safe now
        _start_checkpointer(camoufox_local.hermes_home())
        tabs.start_keepalive()
    except Exception as exc:  # noqa: BLE001 - logged; the tools stay registered
        logger.warning("camoufox-desktop: start-up work failed: %s", exc)


__all__ = ["plugin"]
