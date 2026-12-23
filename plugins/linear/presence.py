"""What people see of an Agent Session: its link on the issue, and the worker's steps inside it.

Linear opens no comment thread for the session of a delegated issue (its API: a session's comment is "null
for sessions without a comment thread"), so nothing on the issue leads there. ``link_note`` is the one issue
comment that does.

A step is one phrase from the fixed list below, chosen in the worker's own process as each tool starts (the
stock ``on_tool_start`` hook), so it never depends on the model writing a note. The tool's name, and for a
command its program names, only select a phrase: no part of a command, argument, path or result leaves the
worker. The phrase travels as a stock Kanban heartbeat note; the bridge decides what is posted."""
from __future__ import annotations

import contextvars
import os
import re
import shlex
import sqlite3
import threading
import time
import urllib.parse
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from . import diag

TESTS, READING, CODE = "Running the tests", "Reading the files", "Checking the code"
EDITING, COMMAND, BROWSER = "Editing the files", "Running a command", "Using the browser"
SERVICE = "Using a connected service"
# Program -> phrase. The first group with a program in the command wins, so a test run after a `cd` or
# a `git pull` still reads as a test run.
PROGRAMS = (
    (TESTS, "pytest unittest tox jest vitest playwright"),
    (CODE, "ruff mypy eslint tsc shellcheck actionlint"),
    ("Working in GitHub", "gh"),
    ("Working in the code repository", "git"),
    ("Building the project", "make npm npx pnpm yarn uv uvx pip cargo go gradle"),
    ("Working with the running services", "docker systemctl journalctl kubectl"),
    ("Contacting a web address", "curl wget"),
    ("Running a script", "python python3 node bash sh"),
    (READING, "cat sed grep rg ls find head tail awk jq wc diff stat tree"),
    ("Waiting for a timed step", "sleep"),
)
SAYS = {name: said for said, names in PROGRAMS for name in names.split()}
RUNNERS = frozenset("make npm npx pnpm yarn uv uvx cargo go gradle python python3".split())  # what they run says more
PREFIXES = frozenset("sudo timeout nice env time exec nohup if then else do while until ! {".split())
TOOLS = {
    "read_file": READING, "search_files": READING, "write_file": EDITING, "patch": EDITING,
    "execute_code": "Running a script", "process_manage": "Checking a running command",
    "web_search": "Searching the web", "web_extract": "Reading web pages",
    "skill_view": "Reading its instructions", "session_search": "Looking through past work",
    "delegate_task": "Working with a helper", "vision_analyze": "Looking at an image",
    "image_generate": "Making an image", "video_analyze": "Looking at a video", "video_generate": "Making a video",
    "text_to_speech": "Making a recording", "computer_use": "Using a computer screen",
}
PHRASES = frozenset({phrase for phrase, _ in PROGRAMS} | set(TOOLS.values()) | {COMMAND, BROWSER, SERVICE})
# The bridge posts at most one step per GAP, then one per SLOW_GAP once a session has shown BUSY of them,
# and never the same step again within REPEAT.
GAP, SLOW_GAP, BUSY, REPEAT = 30.0, 300.0, 10, 600.0


def gap(shown: int) -> float:
    return GAP if shown < BUSY else SLOW_GAP


def _commands(text: str) -> list[list[str]]:
    """The words of each command in a shell line. Heredoc bodies are skipped and a quoted text, such as a
    commit message, is one word, so nothing written inside them passes for a program."""
    lines, until = [], None
    for line in text[:4000].split("\n"):
        if until is None:
            lines.append(line)
            opened = re.search(r"<<-?\s*[\"']?(\w+)", line)
            until = opened and opened.group(1)
        elif line.strip() == until:
            until = None
    words = shlex.shlex(" ;".join(lines), posix=True, punctuation_chars=";&|()")
    words.whitespace_split, words.commenters = True, ""
    found: list[list[str]] = [[]]
    try:
        for word in words:
            if set(word) <= set(";&|()"):
                found.append([])
            else:
                found[-1].append(word)
    except ValueError:
        pass  # an unclosed quote: the commands before it still count
    return found


def _says(words: list[str]) -> str | None:
    """The phrase for one command: its program, or for a runner (``npm run test``) what it runs."""
    while words and (words[0] in PREFIXES or words[0][:1] in "-0123456789" or re.match(r"\w+=", words[0])):
        words = words[1:]
    names = [word.rpartition("/")[2] for word in words[:6] if not word.startswith("-")]
    if names and names[0] in RUNNERS:
        for name in names[1:]:
            if name.startswith("test") or SAYS.get(name) == TESTS:
                return TESTS
            if name.startswith("lint") or SAYS.get(name) == CODE:
                return CODE
    return SAYS.get(names[0]) if names else None


def phrase(tool: Any, args: Any) -> str | None:
    """The fixed phrase for a tool that is starting, or None for bookkeeping and tools not listed here."""
    tool = str(tool or "")
    if tool.startswith("browser_"):
        return BROWSER
    if tool.startswith("mcp_"):
        return SERVICE
    if tool != "terminal":
        return TOOLS.get(tool)
    command = args.get("command") if isinstance(args, dict) else None
    said = {_says(words) for words in _commands(command)} if isinstance(command, str) else set()
    return next((group for group, _ in PROGRAMS if group in said), COMMAND)


def step_content(said: str) -> tuple[str, str]:
    """Linear shows an action as "<action> <parameter>": "Running" "the tests"."""
    action, _, parameter = said.partition(" ")
    return action, parameter


class Steps:
    """The worker side: remember the step in hand and write it to this worker's own task, spaced out.

    A step that starts too soon after the last one waits; whichever step is current when the wait ends is
    written, so a long step that follows several short ones still shows."""

    def __init__(self, write: Callable[[str], bool], clock: Callable[[], float] = time.monotonic,
                 timer: Callable[..., Any] | None = None):
        self.write, self.clock, self.timer = write, clock, timer or threading.Timer
        self.lock, self.said = threading.Lock(), {}
        self.current, self.waiting, self.next_at, self.shown = "", False, 0.0, 0

    def started(self, tool: Any, args: Any) -> None:
        said = phrase(tool, args)
        if said is None:
            return
        with self.lock:
            self.current = said
            self._schedule()

    def _schedule(self) -> None:
        """Write the current step from a thread of its own: the tool about to run never waits on the board."""
        now = self.clock()
        if self.waiting or now - self.said.get(self.current, -REPEAT) < REPEAT:
            return
        self.waiting = True
        timer = self.timer(max(0.0, self.next_at - now), contextvars.copy_context().run, args=(self._later,))
        timer.daemon = True
        try:
            timer.start()
        except RuntimeError as exc:  # no thread to be had now: the next tool start tries again
            self.waiting = False
            diag.warn("step.write", "failed", "step_unwritten", exc=type(exc).__name__)

    def _later(self) -> None:
        with self.lock:
            now, said = self.clock(), self.current
            if now - self.said.get(said, -REPEAT) < REPEAT:
                self.waiting = False
                return
        try:
            written = self.write(said)
        except Exception as exc:  # noqa: BLE001 - a step is optional; the work never fails for it
            diag.warn("step.write", "failed", "step_unwritten", exc=type(exc).__name__)
            written = False
        with self.lock:
            self.waiting = False
            self.next_at = now + gap(self.shown) + 5  # past the bridge's own gap, which counts whole seconds
            if written:
                self.said[said] = now
                self.shown += 1
            if self.current != said:
                self._schedule()  # another step began during the write


def write_step(state_database: Path, said: str) -> bool:
    """Write one step as this worker's heartbeat note, only while its task is linked to a Linear issue."""
    from hermes_cli import kanban_db_connect, kanban_db_dispatch
    task_id, run_id = os.environ.get("HERMES_KANBAN_TASK"), os.environ.get("HERMES_KANBAN_RUN_ID")
    if not task_id or not (run_id or "").isdigit() or not Path(state_database).is_file():
        return False
    with closing(sqlite3.connect(Path(state_database).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        if db.execute("SELECT 1 FROM work WHERE task_id=? AND owner_ref != ''", (task_id,)).fetchone() is None:
            return False
    with closing(kanban_db_connect.connect(board=os.environ.get("HERMES_KANBAN_BOARD"))) as conn:
        return bool(kanban_db_dispatch.heartbeat_worker(conn, task_id, note=said, expected_run_id=int(run_id)))


def observer(state_database: Callable[[], Path]) -> Callable[..., None]:
    """The ``on_tool_start`` hook. It does nothing outside a dispatched worker, or in a helper that worker started."""
    steps = Steps(lambda said: write_step(state_database(), said))

    def on_tool_start(tool_name: Any = None, args: Any = None, **_: Any) -> None:
        if not os.environ.get("HERMES_KANBAN_TASK"):
            return
        from agent.delegation_context import is_dispatcher_owned_worker_context
        if is_dispatcher_owned_worker_context():
            steps.started(tool_name, args)
    return on_tool_start


def threaded(session: dict[str, Any]) -> bool:
    """Linear gave this session a comment thread, which leads people on the issue to it."""
    return bool(session.get("comment") or session.get("commentId"))


def session_link(session: dict[str, Any]) -> str:
    """The session's own page, from Linear's signed event, or "" when that is not a linear.app page of this
    very session. The page ends in the session's id; its short id (``slugId``) is accepted too."""
    try:
        parts = urllib.parse.urlsplit(session.get("url") or "")
    except (TypeError, ValueError, AttributeError):
        return ""
    names = {str(session[key]) for key in ("id", "slugId") if session.get(key)}
    page = re.fullmatch(r"/[\w-]+/agent-session/([\w-]+)", parts.path) if isinstance(parts.path, str) else None
    plain = (parts.scheme, parts.netloc, parts.query, parts.fragment) == ("https", "linear.app", "", "")
    return parts.geturl() if plain and page and page.group(1) in names else ""


def link_note(link: str) -> str:
    return (f"The agent has taken on this issue. [Follow along in its session]({link}). "
            "Only people it takes requests from can reply or press Stop there.")


def on_issue(body: str, link: str) -> str:
    """A session question as the issue comment beside it. Everyone reads this one and most of them cannot
    answer, so it says where the answer goes instead of asking the reader."""
    where = f"[agent session]({link})" if link else "agent session"
    body = body.replace("**Waiting on you**", "**Waiting for an answer**")
    return re.sub(r"reply here(?: when ready)? and", lambda _: f"after a reply in the {where},", body)
