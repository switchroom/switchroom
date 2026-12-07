"""Waits on the world, not on a person (HF-788, HF-800, HF-889).

A worker that must wait for other Linear issues, for a plugin change to reach the running agents,
or for CI on a commit it pushed, parks with ``kanban_schedule`` and a reason naming that condition.
Native ``scheduled`` is waiting on time or an external event, not on a human: no "blocked" ping,
no needs-input label, no block-loop count. The bridge rechecks the condition and resumes the card
itself (``bridge._settle_wait``) once it holds or its window passes.

Older workers parked with ``kanban_block(kind=dependency)``; with no open native parent, Core
re-kinds that to ``needs_input`` (payload ``requested_kind: dependency``, ``rekind_reason:
no_open_parent``). Those legacy parks are read the same way (``parse``) until none remain.

Reason grammar, one line per condition (case-insensitive labels; a leading list bullet, bold
markers and backticks around the label or target are ignored; CRLF is fine)::

    CI gate: https://github.com/<owner>/<repo>/pull/<n> [within <n>m|<n>h] [any note]
    CI gate: <owner>/<repo>@<40-hex sha> [within <n>m|<n>h]
    Delivery gate: <plugin>/<file> contains <exact text> [within <n>h]
    Waits on: <ISSUE-KEY>[, <ISSUE-KEY>...] [within <n>h]

A PR link may carry ``/files``, ``/checks``, a query or a fragment, or be a markdown link. A
``within`` clause may also stand alone on the line after its gate. Issue keys count only on a
``Waits on:`` line (keys or Linear issue links): prose such as UTF-8 or SHA-256 elsewhere in the
reason is never an issue. A delivery gate's text may be quoted; unquoted, trailing punctuation
and a trailing parenthetical are dropped.

Every wait has a window: per CI target, and one for the issue and delivery part (the largest
``within`` on those lines), default 3 h, at most 24 h, counted from the park. Satisfied: every
named issue Done or Canceled (a key Linear does not know is dropped), every delivery gate holds in
the mounted plugin files, and CI on every target finished. Past its window, a part still waiting is
"timed out". Either way the card resumes once, with a native verdict comment when CI was gated or
something timed out.

Delivery gate: the path is relative to the mounted plugins directory and must stay inside it.
Mounted file bytes are what the bundle runbook accepts as proof of delivery; the bundle's
``origin_commit`` is not readable from inside an agent container.

CI gate: a parked worker holds no slot and makes no model call. The bridge reads GitHub's REST API
(``gh api repos/...``, so the host's per-owner token routing applies) until every GitHub Actions run
and commit status on the exact head has finished, or the window has passed. The verdict covers
every run on that head, a superset of the required checks; merging still binds the required checks
to the reviewed head.

Where Core has the ``kanban_wait_claim`` hook (HF-850) the plugin still claims a legacy
``kanban_block`` wait before Core writes it (``claim_wait``), so a worker on an older prompt stays
quiet. A wait naming nothing checkable, a park past ``WAIT_MAX_PARKS``, a task of another profile
and any wait under a specialist scope are not claimed. A specialist scope also leaves gate-only waits
(CI, delivery) resuming by themselves; only a wait on other issues needs authority to read them.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

ISSUE_KEY = re.compile(r"(?<![A-Za-z0-9_/-])([A-Z][A-Z0-9]{1,9}-[1-9][0-9]{0,6})(?![A-Za-z0-9_-])")
# On a ``Waits on:`` line: a Linear issue link, or a bare key in any case (the line is explicit).
_WAITS_KEY = re.compile(r"\[[^\]\n]*\]\(https://linear\.app/[A-Za-z0-9_.-]+/issue/([A-Za-z][A-Za-z0-9]{1,9}-[1-9][0-9]{0,6})[^)\s]*\)"
                        r"|https://linear\.app/[A-Za-z0-9_.-]+/issue/([A-Za-z][A-Za-z0-9]{1,9}-[1-9][0-9]{0,6})(?![0-9])[^\s)>\]]*"
                        r"|(?<![A-Za-z0-9_/-])([A-Za-z][A-Za-z0-9]{1,9}-[1-9][0-9]{0,6})(?![A-Za-z0-9_-])")
# A label line: optional list bullet or number, optional bold/backtick wrapping, then the label.
_LABEL = r"(?im)^[ \t]*(?:[-*+\u2022>][ \t]+|[0-9]{1,2}[.)][ \t]+)?(?:\*\*|__|`)?[ \t]*%s[ \t]*:(?:\*\*|__|`)?[ \t]*(?P<rest>.*)$"
CI_LINE = re.compile(_LABEL % r"CI[ \t]+gate")
GATE_LINE = re.compile(_LABEL % r"Delivery[ \t]+gate")
WAITS_LINE = re.compile(_LABEL % r"Waits[ \t]+on")
_WITHIN = re.compile(r"(?i)(?<![A-Za-z0-9])within[ \t]+(?P<n>[1-9][0-9]{0,3})[ \t]*"
                     r"(?P<unit>minutes?|mins?|m|hours?|hrs?|h)(?![A-Za-z])")
_WITHIN_ALONE = re.compile(r"(?i)^[ \t]*(?:[-*+][ \t]+)?\(?" + _WITHIN.pattern[4:] + r"\)?[ \t]*[.,;]?[ \t]*$")
_MD_LINK = re.compile(r"\[[^\]\n]*\]\((?P<url>[^)\s]+)\)")
_CI_PR = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]{0,9})"
                    r"(?:/(?:files|checks|commits)(?:/[^\s?#]*)?)?/?(?:[?#]\S*)?", re.IGNORECASE)
_CI_COMMIT = re.compile(r"(?:https?://github\.com/)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:@|/commit/)([0-9a-fA-F]{40})/?")
_SHA = re.compile(r"[0-9a-f]{40}")
_QUOTED = re.compile(r"^(?P<q>[`\"'\u201c\u2018])(?P<text>.+?)(?:[`\"'\u201d\u2019])(?=[ \t.,;:)]|$)")
PLUGINS_ROOT = Path(__file__).resolve().parents[1]
MAX_GATE_FILE = 4 * 1024 * 1024
EXTERNAL_WAIT_GAP = 300.0  # seconds between rechecks; well inside one bundle-sync interval
CI_WAIT_GAP = 120.0  # seconds between GitHub reads for a CI wait: three REST reads per target per gap
CI_DEFAULT_WINDOW, CI_MAX_WINDOW = 3 * 3600, 24 * 3600
WAIT_DEFAULT_WINDOW = CI_DEFAULT_WINDOW  # issue and delivery waits: same default and cap as CI
# A shorter window times out (and resumes the worker) at nearly every recheck (HF-917 P3).
WAIT_MIN_WINDOW = 600
# Parks of any kind one task may resume by itself, timed-out ones included; past that a person
# resumes it (HF-917 P3: only CI parks were capped, so other waits could cycle without end).
WAIT_MAX_PARKS = 20
# Conclusions that do not fail CI. Anything else (failure, cancelled, timed_out, action_required,
# startup_failure, stale, an unknown value) is a failed verdict the worker must look at.
CI_PASSING = frozenset({"success", "skipped", "neutral"})
WAIT_CLAIM_HOOK = "kanban_wait_claim"


def _window(match: re.Match | None, default: int) -> int:
    if match is None:
        return default
    seconds = int(match["n"]) * (3600 if match["unit"].lower().startswith("h") else 60)
    return max(WAIT_MIN_WINDOW, min(CI_MAX_WINDOW, seconds))


def _lines(reason: str) -> list[str]:
    return str(reason or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _line_window(lines: list[str], index: int, rest: str) -> re.Match | None:
    """The ``within`` clause on a gate line, or alone on the next non-empty line."""
    found = _WITHIN.search(rest)
    if found:
        return found
    for following in lines[index + 1:]:
        if not following.strip():
            continue
        return _WITHIN_ALONE.match(following)
    return None


def _ci_target(rest: str) -> tuple[str, str]:
    """(target, the rest of the line after it) for a ``CI gate:`` line."""
    rest = rest.strip()
    link = _MD_LINK.match(rest)
    if link:
        return link["url"], rest[link.end():]
    token, _, tail = rest.partition(" ")
    if "\t" in token:
        token, _, more = token.partition("\t")
        tail = more + " " + tail
    return token.strip("`\"'<>()[]*").rstrip(".,;:").strip("`\"'<>()[]*"), tail


def _ci_gate(rest: str, window: re.Match | None) -> dict[str, Any] | None:
    target, _tail = _ci_target(rest)
    seconds = _window(window, CI_DEFAULT_WINDOW)
    pr, commit = _CI_PR.fullmatch(target), _CI_COMMIT.fullmatch(target)
    if pr:
        return {"repo": pr[1], "pr": int(pr[2]), "sha": None, "window": seconds}
    if commit:
        return {"repo": commit[1], "pr": None, "sha": commit[2].lower(), "window": seconds}
    return None


_GATE_BODY = re.compile(r"(?i)^`?(?P<path>[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)`?[ \t]+contains[ \t]+(?P<text>\S.*?)[ \t]*$")


def _needle(text: str) -> str:
    """The exact text a delivery gate waits for: a quoted string as written, else the bare words."""
    text = _WITHIN.sub("", text).strip() if not _QUOTED.match(text) else text.strip()
    quoted = _QUOTED.match(text)
    if quoted:
        return quoted["text"]
    text = re.sub(r"[ \t]+\([^()]*\)[ \t]*[.,;:]?$", "", text)  # a trailing parenthetical note
    return text.rstrip(" \t.,;:").strip("`\"' ")


def parse_reason(reason: str) -> dict[str, Any] | None:
    """The condition a wait ``reason`` names, or None when it names nothing the bridge can check."""
    lines, issues, gates, ci, windows = _lines(reason), [], [], [], []
    for index, line in enumerate(lines):
        for pattern in (CI_LINE, GATE_LINE, WAITS_LINE):
            match = pattern.match(line)
            if not match:
                continue
            rest = match["rest"]
            window = _line_window(lines, index, rest)
            if pattern is CI_LINE:
                gate = _ci_gate(rest, window)
                if gate:
                    ci.append(gate)
            elif pattern is GATE_LINE:
                body = _GATE_BODY.match(rest.strip())
                needle = _needle(body["text"]) if body else ""
                if body and needle:
                    gates.append((body["path"], needle))
                    windows.append(_window(window, WAIT_DEFAULT_WINDOW))
            else:
                text = _WITHIN.sub(" ", rest).replace("`", " ").replace("*", " ")
                keys = [(found[1] or found[2] or found[3]).upper() for found in _WAITS_KEY.finditer(text)]
                if keys:
                    issues.extend(keys)
                    windows.append(_window(window, WAIT_DEFAULT_WINDOW))
            break
    issues = list(dict.fromkeys(issues))
    if not (issues or gates or ci):
        return None
    return {"issues": issues, "gates": gates, "ci": ci, "window": max(windows) if windows else WAIT_DEFAULT_WINDOW}


def parse(payload: dict[str, Any]) -> dict[str, Any] | None:
    """The condition a legacy re-kinded worker dependency block waits on, or None.

    None for every other block (a question, a Stop, a handover pause, a runtime fault), and for a
    dependency block naming nothing the bridge can check, which still needs a person to resume it.
    """
    if payload.get("requested_kind") != "dependency" or payload.get("rekind_reason") != "no_open_parent":
        return None
    return parse_reason(str(payload.get("reason") or ""))


def parse_event(kind: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """The wait a park event carries: a native ``scheduled`` wait, or a legacy re-kinded block."""
    if kind == "scheduled":
        return parse_reason(str(payload.get("reason") or ""))
    if kind in ("blocked", "block_loop_detected"):
        return parse(payload)
    return None


def resumable(reason: str, earlier: list[dict[str, Any]]) -> bool:
    """Whether the bridge resumes a parentless dependency wait with this ``reason`` by itself (HF-850).

    Core asks (``kanban_wait_claim``) before it writes the block; a claimed wait is quiet board
    state: no "needs attention" ping, no wake, no block-loop count. ``earlier`` are the payloads of
    the task's earlier ``blocked`` / ``block_loop_detected`` events. A wait naming nothing the bridge
    checks, or a park past ``WAIT_MAX_PARKS`` (the bridge leaves that one for a person), is not
    claimed and alerts as before.
    """
    wait = parse_reason(reason)
    if wait is None:
        return False
    return 1 + sum(1 for payload in earlier if parse(payload)) <= WAIT_MAX_PARKS


def register_wait_claim(ctx: Any) -> None:
    """Answer Core's ``kanban_wait_claim`` when Core has it; an older Core reports every wait as before.

    Not under a specialist scope: there the bridge may decline to read other issues or to resume.
    """
    try:
        from hermes_cli.plugins import VALID_HOOKS
    except ImportError:
        return
    if WAIT_CLAIM_HOOK in VALID_HOOKS and not ctx.get_config("specialist_scope"):
        ctx.register_hook(WAIT_CLAIM_HOOK, claim_wait)


def claim_wait(*, task_id: str, board: str, reason: str, profile_name: str, **_: Any) -> dict[str, bool] | None:
    """``{"resumes": True}`` for a wait on this profile's own task the bridge resumes (``resumable``).

    Called in the worker before Core writes the block; one read-only look at the task's earlier blocks.
    """
    from hermes_cli import kanban_db

    path = Path(kanban_db.kanban_db_path(board=board))
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
        task = conn.execute("SELECT assignee FROM tasks WHERE id = ?", (task_id,)).fetchone()
        rows = conn.execute("SELECT payload FROM task_events WHERE task_id = ? AND kind IN "
                            "('blocked', 'block_loop_detected')", (task_id,)).fetchall()
    if task is None or task[0] != profile_name or not isinstance(reason, str):
        return None
    earlier = [payload for payload in (json.loads(row[0]) if row[0] else None for row in rows) if isinstance(payload, dict)]
    return {"resumes": True} if resumable(reason, earlier) else None


def ci_label(gate: dict[str, Any]) -> str:
    """The target as people read it, without a commit hash."""
    return f"{gate['repo']} PR #{gate['pr']}" if gate["pr"] else f"a commit on {gate['repo']}"


def notice(wait: dict[str, Any]) -> str:
    """One Agent Session step (never an issue comment): what the work waits on, and that it continues."""
    parts = []
    if wait["issues"]:
        parts.append("other issues to finish")
    if wait["gates"]:
        parts.append("a plugin change to reach the running agents")
    if wait["ci"]:
        parts.append("CI on " + ", ".join(ci_label(gate) for gate in wait["ci"]))
    return "Waiting for " + " and ".join(parts) + "; work continues on its own once that is done."


def gate_met(root: Path, path: str, needle: str) -> bool:
    """Does the mounted file contain the text? Unreadable, missing or outside ``root`` is no."""
    try:
        base = root.resolve()
        target = (base / path).resolve()
        if base not in target.parents or not target.is_file() or target.stat().st_size > MAX_GATE_FILE:
            return False
        return needle in target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _pages(pages: Any, key: str) -> list:
    if not isinstance(pages, list) or not pages or not isinstance(pages[0], dict):
        raise ValueError(f"incomplete {key} pagination")
    rows = [row for page in pages for row in page[key]]
    if len({row["id"] for row in rows}) != pages[0].get("total_count"):
        raise ValueError(f"incomplete {key} pagination")
    return rows


def ci_state(gate: dict[str, Any], gh: Callable[..., Any]) -> dict[str, Any]:
    """GitHub's answer for one CI gate: ``state`` pending, passed or failed, the head, one line per result.

    Every GitHub Actions run on the exact head (its latest attempt, as GitHub lists it) and every
    commit status context count. No run and no status yet is pending: CI has not started. A PR
    closed without merging is failed. A failed read raises the ``gh`` callable's own error.
    """
    repo, sha = gate["repo"], gate["sha"]
    if gate["pr"]:
        pr = gh(f"repos/{repo}/pulls/{int(gate['pr'])}")
        sha = pr["head"]["sha"]
        if pr["state"] == "closed" and pr.get("merged") is not True:
            return {"state": "failed", "head": sha, "lines": ["the pull request was closed without being merged"]}
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise ValueError("GitHub returned no exact head commit")
    runs = [run for run in _pages(gh(f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100", paginate=True),
                                  "workflow_runs") if run.get("head_sha") == sha]
    combined = gh(f"repos/{repo}/commits/{sha}/status")
    statuses = (combined.get("statuses") or []) if isinstance(combined, dict) else []
    if not runs and not statuses:
        return {"state": "pending", "head": sha, "lines": ["CI has not started on this commit"]}
    pending = failed = False
    lines = []
    for run in sorted(runs, key=lambda item: (str(item.get("name")), int(item["id"]))):
        name = str(run.get("name") or run.get("path") or "workflow")
        if run.get("status") != "completed":
            pending = True
            lines.append(f"{name}: {run.get('status') or 'queued'}")
            continue
        conclusion = str(run.get("conclusion") or "unknown")
        failed |= conclusion not in CI_PASSING
        lines.append(f"{name}: {conclusion}")
    for status in sorted(statuses, key=lambda item: str(item.get("context"))):
        state = str(status.get("state") or "pending")
        pending |= state == "pending"
        failed |= state in ("failure", "error")
        lines.append(f"{status.get('context') or 'status'}: {state}")
    return {"state": "pending" if pending else "failed" if failed else "passed", "head": sha, "lines": lines}


def ci_verdict(gates: list[dict[str, Any]], parked_at: float, now: float,
               check: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any] | None:
    """The verdict to resume with, or None while any gate is still running inside its window.

    ``check`` is ``ci_state`` bound to a GitHub reader that answers ``{"state": "unreadable"}``
    when GitHub refused or did not answer; that waits like pending and is reported at timeout.
    """
    results = []
    for gate in gates:
        result = check(gate)
        if result["state"] in ("pending", "unreadable") and now - parked_at < gate["window"]:
            return None
        results.append((gate, result))
    states = {result["state"] for _gate, result in results}
    overall = "timed out" if states & {"pending", "unreadable"} else "failed" if "failed" in states else "passed"
    return {"overall": overall, "results": results}


def verdict_comment(verdict: dict[str, Any] | None, waiting: list[str] | None = None, window: int = 0) -> str:
    """The native task comment the resumed worker reads: the verdict, per target, per run.

    ``waiting`` names the issue or delivery conditions still unmet when their ``window`` ran out.
    """
    out = []
    if waiting:
        out += [f"Wait verdict: timed out after {window // 60} min", "", "Still waiting on:"]
        out += [f"- {item}" for item in waiting]
        if verdict is None:
            out += ["", "Checked by the Linear plugin while this task was parked, without a model call."]
            return "\n".join(out)
        out.append("")
    out += [f"CI verdict: {verdict['overall']}", ""]
    for gate, result in verdict["results"]:
        waited = result["state"] in ("pending", "unreadable")
        head = f" at {result['head']}" if result.get("head") else ""
        window = f" after {gate['window'] // 60} min" if waited else ""
        out.append(f"{ci_label(gate) if gate['pr'] else gate['repo']}{head}: {result['state']}{window}")
        out.extend(f"- {line}" for line in result.get("lines") or [])
    out += ["", "Checked by the Linear plugin while this task was parked on CI, without a model call. "
            "Merging still needs the required checks to pass on the reviewed head."]
    return "\n".join(out)
