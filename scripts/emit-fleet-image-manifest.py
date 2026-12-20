#!/usr/bin/env python3
"""Emit a deterministic Agent-to-Fleet-to-House image handoff."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPOSITORY_RE = re.compile(r"^ghcr\.io/[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
AGENT_KEYS = {"schema_version", "repository", "revision", "digest", "immutable_ref"}
MAX_URGENT_CHANGES = 50


def require(value: object, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise SystemExit(f"invalid {label}")
    return value


def image_identity(repository: object, revision: object, digest: object) -> dict[str, str]:
    checked_repository = require(repository, REPOSITORY_RE, "repository")
    checked_revision = require(revision, REVISION_RE, "revision")
    checked_digest = require(digest, DIGEST_RE, "digest")
    return {
        "repository": checked_repository,
        "revision": checked_revision,
        "digest": checked_digest,
        "immutable_ref": f"{checked_repository}@{checked_digest}",
    }


def urgent_changes(raw: str) -> list[dict[str, object]]:
    """``release-urgency.py list-merged`` output: [{"commit", "pr"}]. Advisory, so it never fails the handoff.

    The image is already published when this runs; a malformed list is dropped with a warning and the
    roller keeps its hourly batching for this candidate.
    """
    if not raw.strip():
        return []
    try:
        items = json.loads(raw)
        if not isinstance(items, list) or len(items) > MAX_URGENT_CHANGES:
            raise ValueError("not a list of at most %d changes" % MAX_URGENT_CHANGES)
        out: dict[int, str] = {}
        for item in items:
            if not isinstance(item, dict) or set(item) != {"commit", "pr"}:
                raise ValueError("each change must be exactly {commit, pr}")
            pr, commit = item["pr"], item["commit"]
            if type(pr) is not int or pr <= 0:
                raise ValueError(f"pr {pr!r} is not a positive integer")
            out[pr] = require(commit, REVISION_RE, "urgent change commit")
    except (ValueError, SystemExit) as exc:
        print(f"::warning title=release urgency::urgent changes dropped from the handoff: {exc}", file=sys.stderr)
        return []
    return [{"commit": out[pr], "pr": pr} for pr in sorted(out)]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--agent-manifest", type=Path, required=True)
    # HF-851 content identity: the source tree (image label hermes-fleet.source-tree) and, for a promoted
    # PR image, the tree-identical commit its revision label names. `revision` stays the main commit.
    parser.add_argument("--tree", default="")
    parser.add_argument("--image-revision", default="")
    # release:urgent PRs merged to main (scripts/release-urgency.py list-merged). The host roller skips its
    # hourly batching for a candidate when one of these commits is not live yet. Omitted when empty.
    parser.add_argument("--urgent-changes", default="")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    agent_data = json.loads(args.agent_manifest.read_text(encoding="utf-8"))
    if not isinstance(agent_data, dict) or set(agent_data) != AGENT_KEYS or agent_data.get("schema_version") != 1:
        raise SystemExit("invalid Agent handoff manifest")
    agent = image_identity(agent_data.get("repository"), agent_data.get("revision"), agent_data.get("digest"))
    if agent_data.get("immutable_ref") != agent["immutable_ref"]:
        raise SystemExit("Agent immutable_ref mismatch")
    fleet = image_identity(args.repository, args.revision, args.digest)
    fleet["source_repository"] = "https://github.com/switchroom/switchroom"
    if args.tree:
        fleet["tree"] = require(args.tree, REVISION_RE, "tree")
    if args.image_revision:
        if not args.tree:
            raise SystemExit("--image-revision needs --tree")
        fleet["image_revision"] = require(args.image_revision, REVISION_RE, "image revision")
    urgent = urgent_changes(args.urgent_changes)
    if urgent:
        fleet["urgent_changes"] = urgent
    manifest = {
        "schema_version": 1,
        "agent": agent,
        "fleet": fleet,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
