#!/usr/bin/env python3
"""Pin a published Agent image in hermes-fleet by opening an auto-merging PR.

Ported from hermes-fleet-private ``scripts/release-conductor.py`` (stage
``fleet-pin-pr`` / ``ensure_file_pr``) so the hand-off no longer needs a human
to run the conductor. It lives here, next to the manifest it writes, and runs
from the Agent repository's ``.github/workflows/release-handoff.yml`` through
this repository's ``.github/actions/release-tools`` at a pinned commit, with a
GitHub App token scoped to hermes-fleet; ``gh`` is the only network path.

Behaviour, in order:

1. Validate ``agent-image-manifest.json`` and bind its ``revision`` to the
   triggering ``workflow_run.head_sha`` (never ``github.sha``).
2. Let an earlier Fleet pin finish before selecting the base. While waiting,
   arm it once when it is green but nothing is set to merge it (the merge
   queue drops a PR whose queue run fails and GitHub does not re-arm it). When
   the wait ends and nothing will merge that pin, close it as superseded if
   this release contains its revision and it carries only pin files;
   otherwise fail. Skip an already applied pin, a rebuild of the revision
   main already pins, or a late run for an ancestor of the current Agent.
3. Branch ``release/pin-agent-<short>``: reuse when it already carries the
   desired content; fail closed when it exists with anything else.
4. PUT ``release/agent-image-manifest.json`` via the contents API. In the
   same branch, before the PR exists, move the ``commit`` of every fleet
   ``plugins/*/UPSTREAM.json`` that vendors a directory of this Agent repo to the
   new revision, but only when that directory's git tree is byte-identical at
   the new revision (a changed tree is a real re-port and is left for CI to
   flag). Then reuse or create the PR, then ``gh pr merge --auto --squash`` so hermes-fleet's
   required checks remain the merge gate.
5. Wait up to 12 minutes for the merge, refreshing a ``BEHIND`` PR. Once the
   PR has stayed ``CLEAN`` (every required check green, current with main) for
   ``CLEAN_POLLS_BEFORE_MERGE`` polls and GitHub's auto-merge still has not
   fired, merge it directly with ``--match-head-commit`` (once per head).
   The merge queue (or branch protection) still gates it. GitHub's auto-merge can miss the
   final check completion (switchroom#560 sat CLEAN and armed for an hour on
   8 Dec 2026); the direct merge removes the dependency on that event. If the
   checks are still running when the wait ends, succeed with a notice as long
   as the PR is open, auto-merge is armed and the pin content matches. A PR
   that is CLEAN at the deadline but still unmerged fails the run instead.
   A PR in the merge queue counts as armed (``isInMergeQueue``) and is left
   to the queue.

``--dry-run`` performs every read and prints every write without performing
it (auto-merge included).
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

AGENT_REPOSITORY = "ghcr.io/switchroom/hermes-agent"
DEFAULT_FLEET_REPO = "switchroom/switchroom"
AGENT_SOURCE_REPO = "switchroom/hermes-agent"
# Spellings a fleet UPSTREAM.json may use for this Agent repository (the fork moved orgs).
AGENT_SOURCE_URLS = {
    "https://github.com/switchroom/hermes-agent.git",
    "https://github.com/mekenthompson/hermes-agent.git",
}
UPSTREAM_RE = re.compile(r"^plugins/[^/]+/UPSTREAM\.json$")
FLEET_MANIFEST_PATH = "release/agent-image-manifest.json"
MANIFEST_KEYS = {"schema_version", "repository", "revision", "digest", "immutable_ref"}
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
READ_RETRY_ATTEMPTS = 3
PREVIOUS_PIN_POLLS = 50
PREVIOUS_PIN_SECONDS = 30
WAIT_ATTEMPTS = 72
WAIT_SECONDS = 10
# Check conclusions that leave a pull request unable to merge until someone reruns them.
FAILED_CHECK_CONCLUSIONS = {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
# Consecutive CLEAN polls on one head before the hand-off stops waiting for GitHub's auto-merge
# event and merges the PR itself (30 s: auto-merge normally fires within seconds of CLEAN).
CLEAN_POLLS_BEFORE_MERGE = 3

GhRunner = Callable[[list[str], "str | None"], str]


class HandoffError(RuntimeError):
    """Any condition that must stop the hand-off without writing anything further."""


class GhError(HandoffError):
    def __init__(self, args: list[str], code: int, stdout: str, stderr: str) -> None:
        self.args_list = args
        self.code = code
        self.stdout = stdout
        self.stderr = stderr
        super().__init__(f"gh {' '.join(args)} failed ({code}): {(stderr or stdout).strip()}")

    @property
    def not_found(self) -> bool:
        return "404" in self.stderr or "Not Found" in self.stderr

    @property
    def transient(self) -> bool:
        text = f"{self.stdout}\n{self.stderr}".lower()
        return "429" in text or any(str(code) in text for code in range(500, 600)) or any(
            marker in text for marker in ("network", "timeout", "connection reset", "temporary failure")
        )


def short(sha: str) -> str:
    return sha[:8]


def canonical_json(payload: Any) -> str:
    """Match emit-agent-image-manifest.py and hermes-fleet's writer: sorted keys, two-space indent, newline."""
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Manifest validation
# ---------------------------------------------------------------------------


def validate_manifest(payload: Any, *, expected_revision: str) -> dict[str, Any]:
    """Accept only a schema-1 manifest for the fork Agent image at exactly ``expected_revision``."""
    if not isinstance(payload, dict) or set(payload) != MANIFEST_KEYS:
        raise HandoffError(f"agent manifest must contain exactly {sorted(MANIFEST_KEYS)}")
    if payload["schema_version"] != 1:
        raise HandoffError(f"unsupported agent manifest schema_version {payload['schema_version']!r}")
    repository = payload["repository"]
    revision = payload["revision"]
    digest = payload["digest"]
    if repository != AGENT_REPOSITORY:
        raise HandoffError(f"agent manifest repository {repository!r} is not {AGENT_REPOSITORY}")
    if not isinstance(revision, str) or REVISION_RE.fullmatch(revision) is None:
        raise HandoffError(f"agent manifest revision {revision!r} is not a 40-hex commit SHA")
    if not isinstance(expected_revision, str) or REVISION_RE.fullmatch(expected_revision) is None:
        raise HandoffError(f"expected revision {expected_revision!r} is not a 40-hex commit SHA")
    if revision != expected_revision:
        raise HandoffError(f"agent manifest revision {revision} != triggering run head_sha {expected_revision}")
    if not isinstance(digest, str) or DIGEST_RE.fullmatch(digest) is None:
        raise HandoffError(f"agent manifest digest {digest!r} is not a sha256 digest")
    if payload["immutable_ref"] != f"{repository}@{digest}":
        raise HandoffError("agent manifest immutable_ref does not equal repository@digest")
    return {key: payload[key] for key in sorted(MANIFEST_KEYS)}


# ---------------------------------------------------------------------------
# gh plumbing
# ---------------------------------------------------------------------------


def run_gh(args: list[str], input_text: str | None = None) -> str:
    result = subprocess.run(  # windows-footgun: ok — CI-only script; gh emits UTF-8
        ["gh", *args],
        text=True,
        capture_output=True,
        input=input_text,
        check=False,
    )
    if result.returncode:
        raise GhError(args, result.returncode, result.stdout, result.stderr)
    return result.stdout


class GitHub:
    """Thin contents/refs/PR client over ``gh``; tests inject a fake runner."""

    def __init__(self, repo: str, gh: GhRunner = run_gh, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self.repo = repo
        self.gh = gh
        self.sleep = sleep

    def json(self, args: list[str], input_text: str | None = None, *, retry: bool = True) -> Any:
        raw = ""
        for attempt in range(READ_RETRY_ATTEMPTS):
            try:
                raw = self.gh(args, input_text)
                break
            except GhError as exc:
                if not retry or not exc.transient or attempt + 1 == READ_RETRY_ATTEMPTS:
                    raise
                log(f"transient GitHub read failure; retrying ({attempt + 1}/{READ_RETRY_ATTEMPTS})")
                self.sleep(2**attempt)
        try:
            return json.loads(raw) if raw.strip() else None
        except json.JSONDecodeError as exc:
            raise HandoffError(f"gh {' '.join(args)} returned non-JSON output: {exc}") from exc

    def api(self, path: str, *, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
        args = ["api", path, "-X", method]
        input_text = None
        if body is not None:
            args += ["--input", "-"]
            input_text = json.dumps(body)
        return self.json(args, input_text, retry=method == "GET")

    def head(self, branch: str = "main") -> str:
        payload = self.api(f"repos/{self.repo}/git/ref/heads/{branch}") or {}
        return require_sha(payload.get("object", {}).get("sha"), f"{self.repo}@{branch} head")

    def branch_exists(self, branch: str) -> str | None:
        try:
            payload = self.api(f"repos/{self.repo}/git/ref/heads/{branch}") or {}
        except GhError as exc:
            if exc.not_found:
                return None
            raise
        return require_sha(payload.get("object", {}).get("sha"), f"{self.repo}@{branch}")

    def file(self, path: str, ref: str) -> tuple[bytes | None, str | None]:
        """Return (content, blob sha) for ``path`` at ``ref``, or (None, None) when absent."""
        try:
            payload = self.api(f"repos/{self.repo}/contents/{path}?ref={ref}")
        except GhError as exc:
            if exc.not_found:
                return None, None
            raise
        if not isinstance(payload, dict) or payload.get("type") != "file":
            raise HandoffError(f"{self.repo}:{path}@{ref} is not a file")
        if payload.get("encoding") != "base64":
            raise HandoffError(f"{self.repo}:{path}@{ref} uses unsupported encoding {payload.get('encoding')!r}")
        return base64.b64decode(payload["content"]), payload["sha"]

    def tree_paths(self, sha: str) -> list[str]:
        payload = self.api(f"repos/{self.repo}/git/trees/{sha}?recursive=1") or {}
        if payload.get("truncated"):
            raise HandoffError(f"{self.repo} tree at {short(sha)} is truncated; cannot list UPSTREAM.json files")
        return [entry["path"] for entry in payload.get("tree", []) if entry.get("type") == "blob"]

    def dir_tree_sha(self, path: str, ref: str) -> str | None:
        """Git tree sha of directory ``path`` at ``ref``, or None when it is absent."""
        parent, _, name = path.rstrip("/").rpartition("/")
        try:
            entries = self.api(f"repos/{self.repo}/contents/{parent}?ref={ref}")
        except GhError as exc:
            if exc.not_found:
                return None
            raise
        for entry in entries if isinstance(entries, list) else []:
            if entry.get("name") == name and entry.get("type") == "dir":
                return entry.get("sha")
        return None

    def create_branch(self, branch: str, sha: str) -> None:
        self.api(f"repos/{self.repo}/git/refs", method="POST", body={"ref": f"refs/heads/{branch}", "sha": sha})

    def create_branch_reconciled(self, branch: str, sha: str) -> None:
        try:
            self.create_branch(branch, sha)
        except GhError:
            actual = self.branch_exists(branch)
            if actual != sha:
                raise HandoffError(f"ambiguous branch creation for {branch}; expected {short(sha)}, found {short(actual or '')}")

    def put_file(self, branch: str, path: str, content: bytes, message: str, existing_sha: str | None) -> str:
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": branch,
        }
        if existing_sha:
            body["sha"] = existing_sha
        payload = self.api(f"repos/{self.repo}/contents/{path}", method="PUT", body=body) or {}
        return require_sha((payload.get("commit") or {}).get("sha"), f"{self.repo}:{path} commit")

    def put_file_reconciled(self, branch: str, path: str, content: bytes, message: str, existing_sha: str | None) -> str:
        try:
            return self.put_file(branch, path, content, message, existing_sha)
        except GhError:
            head = require_sha(self.branch_exists(branch), f"{self.repo}@{branch}")
            actual, _ = self.file(path, head)
            if actual != content:
                raise HandoffError(f"ambiguous file write did not leave expected content on {branch}")
            return head

    def competing_pin(self, branch: str) -> int | None:
        """Only another same-repository pin into main can race this handoff."""
        page = 1
        while True:
            rows = self.api(f"repos/{self.repo}/pulls?state=open&base=main&per_page=100&page={page}")
            if not isinstance(rows, list):
                raise HandoffError("cannot identify outstanding Fleet pins")
            for row in rows:
                head = row["head"]
                name = head["ref"]
                if (name != branch and re.fullmatch(r"release/pin-agent-[0-9a-f]{8}", name)
                        and (head.get("repo") or {}).get("full_name") == self.repo):
                    return row["number"]
            if len(rows) < 100:
                return None
            page += 1

    def find_open_pr(self, branch: str) -> dict[str, Any] | None:
        prs = (
            self.json(
                [
                    "pr", "list", "-R", self.repo, "--head", branch, "--base", "main",
                    "--state", "open", "--json", "url,number,headRefOid",
                ]
            )
            or []
        )
        if len(prs) > 1:
            raise HandoffError(f"{self.repo} has several open PRs from {branch}; resolve by hand")
        return prs[0] if prs else None

    def create_pr(self, branch: str, title: str, body: str) -> str:
        out = self.gh(
            ["pr", "create", "-R", self.repo, "--base", "main", "--head", branch, "--title", title, "--body-file", "-"],
            body,
        )
        urls = [line.strip() for line in out.splitlines() if line.strip().startswith("https://github.com/")]
        if not urls:
            raise HandoffError(f"gh pr create did not print a PR URL: {out!r}")
        return urls[-1]

    def create_pr_reconciled(self, branch: str, title: str, body: str) -> str:
        try:
            return self.create_pr(branch, title, body)
        except GhError:
            existing = self.find_open_pr(branch)
            if not existing:
                raise HandoffError(f"ambiguous PR creation for {branch}; no matching open PR found")
            return str(existing["url"])

    def pr_status(self, number: int) -> dict[str, Any]:
        payload = self.json([
            "pr", "view", str(number), "-R", self.repo,
            "--json", "url,number,state,headRefOid,mergeStateStatus,autoMergeRequest",
        ]) or {}
        require_sha(payload.get("headRefOid"), f"PR {number} head")
        if payload.get("state") == "OPEN" and not payload.get("autoMergeRequest"):
            # Only read when it decides something: an unarmed open PR may be queued instead.
            payload["isInMergeQueue"] = self.in_merge_queue(number)
        return payload

    def in_merge_queue(self, number: int) -> bool:
        """Whether the PR sits in a merge queue (``gh pr view`` has no such field).

        Once a merge queue takes an armed PR, ``autoMergeRequest`` can read null
        while the PR waits in the queue, so "armed" means either signal.
        """
        owner, _, name = self.repo.partition("/")
        query = (
            f'{{repository(owner:{json.dumps(owner)},name:{json.dumps(name)})'
            f'{{pullRequest(number:{int(number)}){{isInMergeQueue}}}}}}'
        )
        payload = self.json(["api", "graphql", "-f", f"query={query}"]) or {}
        pull = ((payload.get("data") or {}).get("repository") or {}).get("pullRequest") or {}
        return pull.get("isInMergeQueue") is True

    def pin_detail(self, number: int) -> dict[str, Any]:
        """Changed files and reported checks of a pull request, read only before superseding it."""
        payload = self.json(["pr", "view", str(number), "-R", self.repo, "--json", "files,statusCheckRollup"])
        if not isinstance(payload, dict):
            raise HandoffError(f"cannot read the files and checks of PR {number}")
        return payload

    def close_pr(self, number: int, comment: str) -> None:
        """Close with a comment; the branch is left as it is."""
        try:
            self.gh(["pr", "close", str(number), "-R", self.repo, "--comment", comment], None)
        except GhError:
            if self.pr_status(number).get("state") != "CLOSED":
                raise

    def update_branch(self, number: int, expected_head_sha: str) -> None:
        self.api(
            f"repos/{self.repo}/pulls/{number}/update-branch",
            method="PUT",
            body={"expected_head_sha": expected_head_sha},
        )

    def merge_now(self, number: int, head_sha: str) -> None:
        """Merge exactly ``head_sha`` (gh enqueues it when main has a merge queue); required checks still gate it."""
        self.gh(["pr", "merge", "--squash", "--match-head-commit", head_sha, "-R", self.repo, str(number)], None)

    def enable_auto_merge(self, url: str) -> str:
        """Arm squash auto-merge; a no-op when the PR is already merged or already armed."""
        number = pr_number_from_url(url)
        view = self.pr_status(number)
        if view.get("state") == "MERGED":
            return "already merged"
        if is_armed(view):
            return "auto-merge already enabled"
        try:
            self.gh(["pr", "merge", "--auto", "--squash", "-R", self.repo, str(number)], None)
        except GhError:
            reconciled = self.pr_status(number)
            if reconciled.get("state") != "MERGED" and not is_armed(reconciled):
                raise HandoffError(f"ambiguous auto-merge request for PR {number} was not applied")
        return "auto-merge enabled"


def is_armed(status: dict[str, Any]) -> bool:
    """Auto-merge armed, or already taken into the merge queue (which merges it on its own)."""
    return bool(status.get("autoMergeRequest")) or status.get("isInMergeQueue") is True


def require_sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or REVISION_RE.fullmatch(value) is None:
        raise HandoffError(f"{label} is not a commit SHA: {value!r}")
    return value


def pr_number_from_url(url: str) -> int:
    match = re.search(r"/pull/(\d+)(?:[/?#].*)?$", url)
    if not match:
        raise HandoffError(f"cannot read a PR number from {url!r}")
    return int(match.group(1))


# ---------------------------------------------------------------------------
# The hand-off itself
# ---------------------------------------------------------------------------


def pin_branch(revision: str) -> str:
    return f"release/pin-agent-{short(revision)}"


def pr_title(revision: str) -> str:
    return f"release: pin Agent {short(revision)}"


def commit_message(manifest: dict[str, Any]) -> str:
    return (
        f"release: pin Agent {short(manifest['revision'])} ({manifest['digest'].removeprefix('sha256:')[:12]})\n\n"
        f"Published digest {manifest['digest']}.\n\n"
        "Release-Handoff-Stage: pin-fleet\n"
    )


def pr_body(manifest: dict[str, Any], source_run_url: str, superseded: list[int] | None = None) -> str:
    replaced = "".join(f"- Supersedes #{number}, an older pin this revision contains\n" for number in superseded or [])
    return (
        "Pins the public Fleet child to the exact published Agent image.\n\n"
        f"- Agent revision: `{manifest['revision']}`\n"
        f"- Agent digest: `{manifest['digest']}`\n"
        f"- Immutable ref: `{manifest['immutable_ref']}`\n"
        f"- Source run: {source_run_url}\n"
        f"{replaced}\n"
        "Opened by switchroom scripts/open-agent-pin-pr.py (hermes-agent release-handoff.yml, job pin-fleet). "
        "Auto-merge is armed; hermes-fleet's required checks remain the merge gate.\n"
    )


def provenance_updates(github: GitHub, agent: GitHub, revision: str, base_sha: str) -> list[tuple[str, bytes, str | None]]:
    """UPSTREAM.json rewrites that move unchanged vendored Agent directories to ``revision``.

    Only the ``"commit": "<sha>"`` value is rewritten, textually, so the file's
    formatting and every other recorded hash stay byte-identical.
    """
    updates = []
    for path in sorted(p for p in github.tree_paths(base_sha) if UPSTREAM_RE.fullmatch(p)):
        raw, blob_sha = github.file(path, base_sha)
        if raw is None:
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HandoffError(f"{github.repo}:{path} is not JSON: {exc}") from exc
        if record.get("repository") not in AGENT_SOURCE_URLS or record.get("commit") == revision:
            continue
        old = record.get("commit")
        source_dir = record.get("path")
        if not isinstance(old, str) or REVISION_RE.fullmatch(old) is None or not isinstance(source_dir, str):
            raise HandoffError(f"{github.repo}:{path} has no usable commit/path provenance")
        try:
            tree = agent.dir_tree_sha(source_dir, revision)
        except GhError as exc:
            # Degrade to the old behaviour (pin only; CI flags stale provenance) rather than block the pin.
            log(f"{path}: cannot read {agent.repo}:{source_dir}@{short(revision)} ({exc}); leaving provenance as is")
            continue
        if tree is None:
            log(f"{path}: {source_dir} is absent at Agent {short(revision)}; leaving provenance as is")
            continue
        if tree != record.get("tree"):
            log(f"{path}: {source_dir} changed at Agent {short(revision)} (tree {tree} != {record.get('tree')}); "
                "leaving provenance for a human re-port")
            continue
        text = raw.decode("utf-8")
        needle = f'"commit": "{old}"'
        if text.count(needle) != 1:
            raise HandoffError(f"{github.repo}:{path} does not carry exactly one {needle}")
        updates.append((path, text.replace(needle, f'"commit": "{revision}"').encode("utf-8"), blob_sha))
    return updates


def apply_provenance(github: GitHub, agent: GitHub, branch: str, revision: str, base_sha: str, *, dry_run: bool) -> list[str]:
    """Best effort: the pin PR must still open when provenance cannot be moved (CI then flags it)."""
    try:
        return _apply_provenance(github, agent, branch, revision, base_sha, dry_run=dry_run)
    except (HandoffError, KeyError, TypeError, ValueError, AttributeError) as exc:  # GhError is a HandoffError; odd API payloads must not block the pin
        print(f"::warning::provenance not moved, opening the pin PR anyway: {exc}", file=sys.stderr, flush=True)
        return []


def _apply_provenance(github: GitHub, agent: GitHub, branch: str, revision: str, base_sha: str, *, dry_run: bool) -> list[str]:
    applied = []
    head = github.branch_exists(branch) if not dry_run else None
    for path, content, base_blob in provenance_updates(github, agent, revision, base_sha):
        if dry_run:
            log(f"[dry-run] would move {path} provenance commit to Agent {short(revision)}")
            applied.append(path)
            continue
        current, current_blob = github.file(path, head) if head else (None, None)
        if current == content:
            continue
        github.put_file_reconciled(
            branch, path, content,
            f"release: move {path} provenance to Agent {short(revision)} (tree unchanged)\n\n"
            "Release-Handoff-Stage: pin-fleet\n",
            current_blob or base_blob,
        )
        head = github.branch_exists(branch)
        log(f"moved {path} provenance commit to Agent {short(revision)}")
        applied.append(path)
    return applied


def wait_for_previous_pin(github: GitHub, agent: GitHub, revision: str, branch: str, *, dry_run: bool) -> list[int]:
    """Workflow concurrency serializes runs, but a pin can outlive the run that opened it.

    Returns the numbers of older pins closed as superseded (normally none).
    """
    rearmed: dict[int, int] = {}  # pin number -> the poll that armed it
    settled: set[int] = set()
    announced: set[int] = set()
    closed: list[int] = []
    polls = 0
    while True:
        number = github.competing_pin(branch)
        if number is None:
            return closed
        still_open = HandoffError(f"Fleet pin #{number} is still open. Resolve it before retrying this handoff.")
        if dry_run or number in settled:
            raise still_open
        if number not in announced:
            announced.add(number)
            log(f"Waiting for Fleet pin #{number} before selecting a base for {branch}")
        if number not in rearmed and rearm_stranded_pin(github, number):
            rearmed[number] = polls
        if polls >= PREVIOUS_PIN_POLLS:
            # A pin armed in this same pass has not had time to enter the queue: never judge it dropped.
            outcome = supersede_stuck_pin(github, agent, number, revision, branch,
                                          tried_rearm=rearmed.get(number, polls) < polls)
            if outcome is None:
                raise still_open
            settled.add(number)
            if outcome:
                closed.append(number)
            continue
        github.sleep(PREVIOUS_PIN_SECONDS)
        polls += 1


def rearm_stranded_pin(github: GitHub, number: int) -> bool:
    """Arm an older pin that is green with nothing set to merge it; True once an attempt was made.

    The merge queue removes a PR whose queue run fails, and GitHub does not arm
    it again, so it would sit open and green for ever while every later release
    waits behind it. A draft or a pin whose checks are not green is left alone.
    """
    try:
        status = github.pr_status(number)
    except HandoffError as exc:
        log(f"could not read Fleet pin #{number} ({exc}); still waiting")
        return False
    if status.get("state") != "OPEN" or is_armed(status) or status.get("mergeStateStatus") != "CLEAN":
        return False
    log(f"Fleet pin #{number} is green but nothing is set to merge it; arming it once")
    try:
        outcome = github.enable_auto_merge(f"https://github.com/{github.repo}/pull/{number}")
        log(f"Fleet pin #{number}: {outcome}")
    except HandoffError as exc:
        log(f"could not arm Fleet pin #{number}: {exc}")
    return True


def checks_settled_red(rollup: Any) -> bool:
    """Every reported check has finished and at least one did not pass, so nothing in flight can turn it green."""
    if not isinstance(rollup, list) or not rollup:
        return False
    failed = False
    for row in rollup:
        if not isinstance(row, dict):
            return False
        if row.get("__typename") == "StatusContext":
            if row.get("state") not in {"SUCCESS", "FAILURE", "ERROR"}:
                return False
            failed = failed or row.get("state") != "SUCCESS"
        else:
            if row.get("status") != "COMPLETED":
                return False
            failed = failed or row.get("conclusion") in FAILED_CHECK_CONCLUSIONS
    return failed


def stuck_reason(github: GitHub, number: int, status: dict[str, Any], detail: dict[str, Any], *, tried_rearm: bool) -> str | None:
    """Why nothing will merge this open pin as it stands, or None while it can still merge or belongs to a person."""
    merge_state = status.get("mergeStateStatus")
    if not is_armed(status):
        # Green and unarmed after this run armed it: the queue dropped it again. Unarmed and
        # not green: a person disarmed it to work on it, so it is theirs to finish.
        if merge_state == "CLEAN" and tried_rearm:
            return "is green, but the merge queue dropped it again after it was re-armed"
        return None
    if status.get("isInMergeQueue") is True or github.in_merge_queue(number):
        return None
    if merge_state == "DIRTY":
        return "conflicts with main"
    if checks_settled_red(detail.get("statusCheckRollup")):
        return "has failed checks and none still running"
    return None


def supersede_stuck_pin(github: GitHub, agent: GitHub, number: int, revision: str, branch: str, *,
                        tried_rearm: bool) -> bool | None:
    """Close an older pin nothing will merge, when this release makes it redundant.

    True: closed. False: it is no longer open (it merged or was closed meanwhile).
    None: left alone, and the caller fails as before. It is closed only when all hold:

    - nothing will merge it as it stands (``stuck_reason``);
    - it changes only the pin manifest and ``plugins/*/UPSTREAM.json``, which the newer
      pin writes again from scratch, so no hand-made change is discarded;
    - its Agent revision is a strict ancestor of this one, so this pin contains it.
    """
    try:
        status = github.pr_status(number)
        if status.get("state") != "OPEN":
            return False
        detail = github.pin_detail(number)
        reason = stuck_reason(github, number, status, detail, tried_rearm=tried_rearm)
        if reason is None:
            log(f"Fleet pin #{number} can still merge or was disarmed by hand; not superseding it")
            return None
        paths = [row.get("path") for row in detail.get("files") or [] if isinstance(row, dict)]
        if (FLEET_MANIFEST_PATH not in paths or len(paths) >= 100
                or any(not isinstance(p, str) or (p != FLEET_MANIFEST_PATH and UPSTREAM_RE.fullmatch(p) is None)
                       for p in paths)):
            log(f"Fleet pin #{number} {reason}, but it carries changes beyond the pin files; not superseding it")
            return None
        older_manifest, _ = github.file(FLEET_MANIFEST_PATH, status["headRefOid"])
        if older_manifest is None:
            return None
        older = pinned_revision(older_manifest)
        ancestry = agent.api(f"repos/{agent.repo}/compare/{older}...{revision}?per_page=1")
        if not isinstance(ancestry, dict) or ancestry.get("status") != "ahead":
            log(f"Fleet pin #{number} {reason}, but Agent {short(revision)} does not contain its revision "
                f"{short(older)}; not superseding it")
            return None
        github.close_pr(number, (
            f"Superseded by the pin for Agent `{revision}` (`{branch}`), which contains this pin's revision "
            f"`{older}`.\n\nThis pin {reason}, so nothing would have merged it, and every later Agent release "
            "was waiting behind it. Closed by scripts/open-agent-pin-pr.py; the branch is left as it is."
        ))
    except (HandoffError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log(f"could not supersede Fleet pin #{number}: {str(exc).strip()[:300]}")
        return None
    print(f"::notice::Closed Fleet pin #{number} as superseded by Agent {short(revision)}: it {reason}",
          file=sys.stderr, flush=True)
    return True


def pinned_revision(current: bytes) -> str:
    payload = json.loads(current)
    if not isinstance(payload, dict):
        raise HandoffError("cannot read Fleet's pinned Agent")
    return require_sha(payload.get("revision"), "Fleet's pinned Agent")


def already_superseded(agent: GitHub, pinned: str, revision: str) -> bool:
    """A delayed workflow or retry must never downgrade Fleet to an older Agent."""
    result = agent.api(f"repos/{agent.repo}/compare/{pinned}...{revision}?per_page=1")
    if isinstance(result, dict) and result.get("status") in ("ahead", "behind"):
        return result["status"] == "behind"
    raise HandoffError(f"cannot establish Agent ancestry from {short(pinned)} to {short(revision)}")


def ensure_pin_pr(github: GitHub, manifest: dict[str, Any], *, source_run_url: str, dry_run: bool,
                  agent: GitHub | None = None) -> dict[str, Any]:
    """Create or find the pin PR; returns a status dict for logging and tests."""
    content = canonical_json(manifest).encode("utf-8")
    revision = manifest["revision"]
    branch = pin_branch(revision)
    title = pr_title(revision)

    agent = agent or GitHub(AGENT_SOURCE_REPO, github.gh, sleep=github.sleep)
    superseded = wait_for_previous_pin(github, agent, revision, branch, dry_run=dry_run)
    base_sha = github.head("main")
    current, base_blob_sha = github.file(FLEET_MANIFEST_PATH, base_sha)
    if current == content:
        log(f"{github.repo} main@{short(base_sha)} already pins Agent {short(revision)}; nothing to do")
        return {"status": "already-pinned", "pr_url": None}

    if current is not None:
        pinned = pinned_revision(current)
        if pinned == revision:
            # Same source, rebuilt: the bytes differ only by build time, and a new pin would rebuild
            # and restart every consumer for no change. A changed image needs a new Agent revision.
            print(
                f"::notice::{github.repo} main already pins Agent {short(revision)}; the rebuilt digest "
                f"{manifest['digest']} is the same source and is not pinned. Publish a new Agent revision "
                "to ship a changed image.",
                file=sys.stderr, flush=True,
            )
            return {"status": "rebuild-not-pinned", "pr_url": None}
        if already_superseded(agent, pinned, revision):
            log(f"Fleet already pins a descendant of Agent {short(revision)}. Skipping this release.")
            return {"status": "superseded", "pr_url": None}

    head_sha = github.branch_exists(branch)
    if head_sha:
        actual, _ = github.file(FLEET_MANIFEST_PATH, head_sha)
        if actual != content:
            raise HandoffError(
                f"branch {branch} already exists in {github.repo} (at {short(head_sha)}) but {FLEET_MANIFEST_PATH} "
                "differs from the published manifest; delete or rename that branch by hand before re-running"
            )
        existing = github.find_open_pr(branch)
        if existing:
            log(f"PR already open for {branch}: {existing['url']}")
            return finish(github, existing["url"], status="pr-existing", dry_run=dry_run, expected_content=content)
        apply_provenance(github, agent, branch, revision, base_sha, dry_run=dry_run)
        if dry_run:
            log(f"[dry-run] would create a PR titled {title!r} from existing branch {branch}@{short(head_sha)}")
            return {"status": "pr-created", "pr_url": None, "dry_run": True}
        url = github.create_pr_reconciled(branch, title, pr_body(manifest, source_run_url, superseded))
        log(f"created PR {url} from existing branch {branch}")
        return finish(github, url, status="pr-created", dry_run=dry_run, expected_content=content)

    if dry_run:
        log(f"[dry-run] would create {github.repo}@{branch} from main@{short(base_sha)}")
        log(f"[dry-run] would write {FLEET_MANIFEST_PATH}:\n{content.decode('utf-8')}")
        apply_provenance(github, agent, branch, revision, base_sha, dry_run=True)
        log(f"[dry-run] would create a PR titled {title!r} and arm squash auto-merge")
        return {"status": "pr-created", "pr_url": None, "dry_run": True}

    github.create_branch_reconciled(branch, base_sha)
    commit = github.put_file_reconciled(branch, FLEET_MANIFEST_PATH, content, commit_message(manifest), base_blob_sha)
    log(f"committed {FLEET_MANIFEST_PATH} to {branch} as {short(commit)}")
    apply_provenance(github, agent, branch, revision, base_sha, dry_run=False)
    url = github.create_pr_reconciled(branch, title, pr_body(manifest, source_run_url, superseded))
    log(f"created PR {url}")
    return finish(github, url, status="pr-created", dry_run=dry_run, expected_content=content)


def finish(github: GitHub, url: str, *, status: str, dry_run: bool, expected_content: bytes) -> dict[str, Any]:
    if dry_run:
        log(f"[dry-run] would arm squash auto-merge on {url}")
        return {"status": status, "pr_url": url, "dry_run": True}
    outcome = github.enable_auto_merge(url)
    merged = reconcile_and_wait(github, url, expected_content=expected_content)
    log(f"{url}: {outcome}; {merged}")
    return {"status": status, "pr_url": url, "auto_merge": outcome, "merge": merged}


def reconcile_and_wait(github: GitHub, url: str, *, expected_content: bytes) -> str:
    """Keep an auto-merging PR current with strict main and wait for its protected merge."""
    number = pr_number_from_url(url)
    updated_from: str | None = None
    clean_head: str | None = None
    clean_polls = 0
    merged_heads: set[str] = set()
    for _ in range(WAIT_ATTEMPTS):
        status = github.pr_status(number)
        state = status.get("state")
        merge_state = status.get("mergeStateStatus")
        head = require_sha(status.get("headRefOid"), f"PR {number} head")
        if state == "MERGED":
            actual, _ = github.file(FLEET_MANIFEST_PATH, head)
            if actual != expected_content:
                raise HandoffError(f"PR {number} merged without the expected pin content")
            return "merged"
        if state != "OPEN":
            raise HandoffError(f"PR {number} ended in state {state!r}")
        if merge_state in {"DIRTY", "UNSTABLE"}:
            raise HandoffError(f"PR {number} cannot satisfy required checks/protection ({merge_state})")

        if updated_from is not None and head != updated_from:
            actual, _ = github.file(FLEET_MANIFEST_PATH, head)
            if actual != expected_content:
                raise HandoffError(f"PR {number} update-branch changed the expected pin content")
            # The refresh has landed.  A subsequent main advance may require another update.
            updated_from = None

        # A queued PR is already on its way; only an armed PR the queue has not taken needs a push.
        if merge_state == "CLEAN" and status.get("autoMergeRequest"):
            clean_polls = clean_polls + 1 if clean_head == head else 1
            clean_head = head
            if clean_polls >= CLEAN_POLLS_BEFORE_MERGE and head not in merged_heads:
                merged_heads.add(head)
                merge_clean_pr(github, number, head, expected_content=expected_content)
        else:
            clean_head, clean_polls = None, 0

        if merge_state == "BEHIND":
            if updated_from is None:
                try:
                    github.update_branch(number, head)
                except GhError:
                    # It may have succeeded; observe the branch rather than replaying a write.
                    pass
                updated_from = head
        # update-branch is asynchronous.  In particular, a BEHIND PR may retain its
        # old head briefly after the request; wait for observation before deciding it failed.
        github.sleep(WAIT_SECONDS)
    return settle_after_wait(github, number, expected_content=expected_content, merged_heads=merged_heads)


def merge_clean_pr(github: GitHub, number: int, head: str, *, expected_content: bytes) -> None:
    """Merge a CLEAN, armed PR whose auto-merge has not fired, bound to the head we verified."""
    actual, _ = github.file(FLEET_MANIFEST_PATH, head)
    if actual != expected_content:
        raise HandoffError(f"PR {number} head {short(head)} no longer carries the expected pin content")
    if github.in_merge_queue(number):
        log(f"PR {number} is already in the merge queue; leaving it to the queue")
        return
    log(f"PR {number} is CLEAN with auto-merge armed but not merged; merging {short(head)} directly")
    try:
        github.merge_now(number, head)
    except GhError as exc:
        # It may have merged (auto-merge raced us) or the head moved; the next read decides.
        log(f"direct merge of PR {number} did not apply: {str(exc).strip()[:200]}")


def settle_after_wait(github: GitHub, number: int, *, expected_content: bytes,
                      merged_heads: set[str] | None = None) -> str:
    """Decide the outcome once the wait budget is spent.

    Fleet's required checks can take longer than the wait. A PR that is still
    open with auto-merge armed and the exact pin content will merge on its own,
    so the hand-off has done its job: succeed with a notice. Anything else
    (closed, auto-merge disarmed, wrong content) stays a failure, and so does a
    PR that is already CLEAN but still unmerged after a direct merge attempt:
    nothing would merge it, so the run goes red instead of claiming success.
    """
    budget = f"PR {number} did not merge within {WAIT_ATTEMPTS * WAIT_SECONDS} seconds"
    status = github.pr_status(number)
    state = status.get("state")
    head = require_sha(status.get("headRefOid"), f"PR {number} head")
    actual, _ = github.file(FLEET_MANIFEST_PATH, head)
    if actual != expected_content:
        raise HandoffError(f"{budget} and its head no longer carries the expected pin content")
    if state == "MERGED":
        return "merged"
    if state != "OPEN":
        raise HandoffError(f"{budget}; it ended in state {state!r}")
    if not is_armed(status):
        raise HandoffError(f"{budget} and auto-merge is not armed on it")
    queued = status.get("isInMergeQueue") is True or (
        status.get("mergeStateStatus") == "CLEAN" and github.in_merge_queue(number)
    )
    if status.get("mergeStateStatus") == "CLEAN" and not queued:
        if head not in (merged_heads or set()):
            merge_clean_pr(github, number, head, expected_content=expected_content)
            again = github.pr_status(number)
            if again.get("state") == "MERGED":
                return "merged"
            if is_armed(again) and github.in_merge_queue(number):
                queued = True
        if not queued:
            raise HandoffError(f"{budget}; it is CLEAN with auto-merge armed but GitHub did not merge it")
    print(
        f"::notice::{budget}, but auto-merge is armed{' (in the merge queue)' if queued else ''} "
        f"and the pin content matches; "
        f"hermes-fleet's required checks will merge it ({status.get('url') or number})",
        file=sys.stderr,
        flush=True,
    )
    return f"auto-merge armed; still waiting on hermes-fleet checks after {WAIT_ATTEMPTS * WAIT_SECONDS}s"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, required=True, help="downloaded agent-image-manifest.json")
    parser.add_argument(
        "--expected-revision",
        required=True,
        help="40-hex SHA the manifest must pin (github.event.workflow_run.head_sha)",
    )
    parser.add_argument("--source-run-url", required=True, help="URL of the Fork Agent Image run that published the image")
    parser.add_argument("--fleet-repo", default=DEFAULT_FLEET_REPO, help=f"owner/name of the fleet repo (default {DEFAULT_FLEET_REPO})")
    parser.add_argument("--dry-run", action="store_true", help="read everything, write nothing, arm nothing")
    return parser


def main(argv: list[str] | None = None, *, gh: GhRunner = run_gh) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        manifest = validate_manifest(payload, expected_revision=args.expected_revision)
        github = GitHub(args.fleet_repo, gh)
        result = ensure_pin_pr(github, manifest, source_run_url=args.source_run_url, dry_run=args.dry_run)
    except (HandoffError, OSError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr, flush=True)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
