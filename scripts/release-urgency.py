#!/usr/bin/env python3
"""Carry the ``release:urgent`` label from a merged PR to the fleet's image roller.

The fleet rolls a new Fleet image at most once an hour (latest wins). A PR labelled
``release:urgent`` skips that batching: the roller rolls a published candidate at once when the
candidate's handoff lists an urgent change the live image does not have yet. Two steps get the
label there, both advisory: any failure lists nothing and the roll keeps its hourly batching.

``list-merged`` (Fleet Image ``promotion`` job, main push): the newest merged PRs of this
repository that carry the label, as ``urgent-changes=[{"commit", "pr"}]`` for the job output.
``emit-fleet-image-manifest.py --urgent-changes`` copies them into ``fleet.urgent_changes`` of the
handoff. The list is not cut to this image's own range; the roller keeps only the commits in its
live..candidate compare, so an urgent change that is already live, or merged after this commit,
changes nothing.

``label-pin`` (``release-urgency.yml``, on an Agent pin PR): when the Agent revision the pin moves
to contains a merged Agent PR labelled ``release:urgent`` that the revision on the base branch
lacks, label the pin PR too. The fork's urgency then rides the pin's merge commit like any public
urgent PR. ``gh`` is the only network path.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

LABEL = "release:urgent"
AGENT_REPO = "switchroom/hermes-agent"
MANIFEST_PATH = "release/agent-image-manifest.json"
# Newest labelled PRs considered. Urgent PRs are rare; an older one is long since rolled.
LIMIT = 20
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

Gh = Callable[[list[str]], str]


def run_gh(args: list[str]) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, timeout=60).stdout


def warn(message: str) -> None:
    print(f"::warning title=release urgency::{message}", file=sys.stderr, flush=True)


def normalise(rows: Any) -> list[dict[str, Any]]:
    """``gh pr list --json number,mergeCommit`` rows as sorted, unique [{"commit", "pr"}]."""
    if not isinstance(rows, list):
        raise ValueError("gh pr list did not return a list")
    seen: dict[int, str] = {}
    for row in rows:
        number = row.get("number") if isinstance(row, dict) else None
        merge = row.get("mergeCommit") if isinstance(row, dict) else None
        commit = merge.get("oid") if isinstance(merge, dict) else None
        if type(number) is not int or number <= 0:
            raise ValueError(f"PR number {number!r} is not a positive integer")
        if commit is None:
            continue  # merged without a recorded merge commit: nothing the roller could match
        if not isinstance(commit, str) or not SHA_RE.fullmatch(commit):
            raise ValueError(f"PR #{number} merge commit {commit!r} is not a commit SHA")
        seen[number] = commit
    return [{"commit": seen[n], "pr": n} for n in sorted(seen)]


def merged_urgent(gh: Gh, repo: str) -> list[dict[str, Any]]:
    out = gh(["pr", "list", "-R", repo, "--state", "merged", "--label", LABEL, "--limit", str(LIMIT),
              "--json", "number,mergeCommit"])
    return normalise(json.loads(out or "[]"))


def list_merged(gh: Gh, repo: str, github_output: Path | None) -> list[dict[str, Any]]:
    try:
        changes = merged_urgent(gh, repo)
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        warn(f"could not list merged {LABEL} PRs of {repo} ({type(exc).__name__}: {exc}); none listed")
        changes = []
    line = "urgent-changes=" + json.dumps(changes, separators=(",", ":"), sort_keys=True)
    print(line)
    if github_output:
        with github_output.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return changes


def pinned_revision(gh: Gh, repo: str, ref: str) -> str | None:
    payload = json.loads(gh(["api", f"repos/{repo}/contents/{MANIFEST_PATH}?ref={ref}"]) or "{}")
    data = json.loads(base64.b64decode(payload.get("content") or "").decode("utf-8") or "{}")
    revision = data.get("revision") if isinstance(data, dict) else None
    return revision if isinstance(revision, str) and SHA_RE.fullmatch(revision) else None


def contains(gh: Gh, repo: str, commit: str, revision: str) -> bool:
    """True when ``commit`` is ``revision`` or one of its ancestors."""
    payload = json.loads(gh(["api", f"repos/{repo}/compare/{commit}...{revision}?per_page=1"]) or "{}")
    return payload.get("status") in {"ahead", "identical"}


def urgent_between(gh: Gh, agent_repo: str, base_rev: str, head_rev: str) -> list[int]:
    """Agent PRs labelled urgent whose merge commit is in ``head_rev`` but not in ``base_rev``."""
    return [change["pr"] for change in merged_urgent(gh, agent_repo)
            if contains(gh, agent_repo, change["commit"], head_rev)
            and not contains(gh, agent_repo, change["commit"], base_rev)]


def label_pin(gh: Gh, repo: str, number: int, base_sha: str, head_sha: str, *, agent_repo: str = AGENT_REPO,
              dry_run: bool = False) -> list[int]:
    try:
        base_rev = pinned_revision(gh, repo, base_sha)
        head_rev = pinned_revision(gh, repo, head_sha)
        if not base_rev or not head_rev or base_rev == head_rev:
            print(f"pin PR #{number}: the Agent pin does not move; nothing to carry")
            return []
        urgent = urgent_between(gh, agent_repo, base_rev, head_rev)
        if not urgent:
            print(f"pin PR #{number}: no {LABEL} Agent PR between {base_rev[:12]} and {head_rev[:12]}")
            return []
        shipped = ", ".join(f"{agent_repo}#{n}" for n in urgent)
        print(f"pin PR #{number} ships {shipped}: labelling it {LABEL}")
        if not dry_run:
            gh(["api", "-X", "POST", f"repos/{repo}/issues/{number}/labels", "-f", f"labels[]={LABEL}"])
        return urgent
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        # Never fail the pin PR: a red check could read as a stuck pin. The roll keeps its hourly batching.
        warn(f"pin PR #{number}: urgency not carried ({type(exc).__name__}: {exc}); the roll stays hourly")
        return []


def main(argv: list[str] | None = None, gh: Gh = run_gh) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list-merged")
    listing.add_argument("--repository", required=True)
    listing.add_argument("--github-output", type=Path)
    pin = sub.add_parser("label-pin")
    pin.add_argument("--repository", required=True)
    pin.add_argument("--pr", type=int, required=True)
    pin.add_argument("--base-sha", required=True)
    pin.add_argument("--head-sha", required=True)
    pin.add_argument("--agent-repository", default=AGENT_REPO)
    pin.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not REPO_RE.fullmatch(args.repository):
        parser.error("--repository must be owner/name")
    if args.command == "list-merged":
        list_merged(gh, args.repository, args.github_output)
        return 0
    if not REPO_RE.fullmatch(args.agent_repository):
        parser.error("--agent-repository must be owner/name")
    for value in (args.base_sha, args.head_sha):
        if not SHA_RE.fullmatch(value):
            parser.error(f"{value!r} is not a commit SHA")
    label_pin(gh, args.repository, args.pr, args.base_sha, args.head_sha, agent_repo=args.agent_repository,
              dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
