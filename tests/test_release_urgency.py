"""release:urgent: merged urgent PRs reach the Fleet handoff, and an Agent pin PR inherits the label."""

from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/release-urgency.py"
EMIT = ROOT / "scripts/emit-fleet-image-manifest.py"
AGENT_MANIFEST = ROOT / "release/agent-image-manifest.json"
WORKFLOW = ROOT / ".github/workflows/release-urgency.yml"
FLEET_IMAGE = ROOT / ".github/workflows/fleet-image.yml"

spec = importlib.util.spec_from_file_location("release_urgency", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

REPO = "switchroom/switchroom"
BASE, HEAD = "b" * 40, "c" * 40  # pin PR base and head commits in this repository
OLD_REV, NEW_REV = "1" * 40, "2" * 40  # Agent revisions pinned on base and head
# Agent merge commits in history order: 0 before OLD_REV, 3 between OLD_REV and NEW_REV, 5 after NEW_REV.
HISTORY = ["0" * 40, OLD_REV, "3" * 40, NEW_REV, "5" * 40]


def manifest_payload(revision: str) -> str:
    data = json.dumps({"revision": revision}).encode()
    return json.dumps({"content": base64.b64encode(data).decode()})


class FakeGh:
    def __init__(self, urgent: list[tuple[int, str | None]], *, pins: dict[str, str] | None = None,
                 fail_on: str = "") -> None:
        self.urgent = urgent
        self.pins = pins if pins is not None else {BASE: OLD_REV, HEAD: NEW_REV}
        self.fail_on = fail_on
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        joined = " ".join(args)
        if self.fail_on and self.fail_on in joined:
            raise subprocess.CalledProcessError(1, ["gh", *args], "", "HTTP 502")
        if args[:2] == ["pr", "list"]:
            return json.dumps([{"number": n, "mergeCommit": {"oid": c} if c else None} for n, c in self.urgent])
        if "/contents/" in args[1]:
            return manifest_payload(self.pins[args[1].split("?ref=")[1]])
        if "/compare/" in args[1]:
            commit, revision = args[1].split("/compare/")[1].split("?")[0].split("...")
            i, j = HISTORY.index(commit), HISTORY.index(revision)
            return json.dumps({"status": "identical" if i == j else "ahead" if i < j else "behind"})
        if args[:3] == ["api", "-X", "POST"]:
            return "[]"
        raise AssertionError(args)

    def labelled(self) -> bool:
        return any(c[:3] == ["api", "-X", "POST"] for c in self.calls)


class ListMergedTests(unittest.TestCase):
    def test_lists_sorted_unique_urgent_merges_as_a_job_output(self) -> None:
        gh = FakeGh([(12, HISTORY[2]), (9, HISTORY[0]), (12, HISTORY[2]), (15, None)])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            self.assertEqual(mod.main(["list-merged", "--repository", REPO, "--github-output", str(output)], gh), 0)
            line = output.read_text()
        self.assertEqual(line, 'urgent-changes=[{"commit":"%s","pr":9},{"commit":"%s","pr":12}]\n'
                         % (HISTORY[0], HISTORY[2]))
        self.assertEqual(gh.calls, [["pr", "list", "-R", REPO, "--state", "merged", "--label", "release:urgent",
                                     "--limit", "20", "--json", "number,mergeCommit"]])

    def test_any_failure_lists_none_and_succeeds(self) -> None:
        for gh in (FakeGh([], fail_on="pr list"), FakeGh([(3, "main")]), FakeGh([(0, HISTORY[0])])):
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "out"
                self.assertEqual(mod.main(["list-merged", "--repository", REPO, "--github-output", str(output)], gh), 0)
                self.assertEqual(output.read_text(), "urgent-changes=[]\n")


class LabelPinTests(unittest.TestCase):
    def run_pin(self, gh: FakeGh) -> list[int]:
        return mod.label_pin(gh, REPO, 77, BASE, HEAD)

    def test_labels_a_pin_that_ships_an_urgent_agent_pr(self) -> None:
        gh = FakeGh([(5, HISTORY[2]), (4, HISTORY[0]), (6, HISTORY[4])])
        self.assertEqual(self.run_pin(gh), [5])
        self.assertIn(["api", "-X", "POST", f"repos/{REPO}/issues/77/labels", "-f", "labels[]=release:urgent"], gh.calls)
        self.assertIn(["pr", "list", "-R", "switchroom/hermes-agent", "--state", "merged", "--label", "release:urgent",
                       "--limit", "20", "--json", "number,mergeCommit"], gh.calls)

    def test_the_pinned_revision_itself_counts(self) -> None:
        gh = FakeGh([(8, NEW_REV)])
        self.assertEqual(self.run_pin(gh), [8])

    def test_already_pinned_later_or_absent_urgent_prs_leave_it_alone(self) -> None:
        for urgent in ([(4, HISTORY[0])], [(4, OLD_REV)], [(6, HISTORY[4])], []):
            with self.subTest(urgent=urgent):
                gh = FakeGh(urgent)
                self.assertEqual(self.run_pin(gh), [])
                self.assertFalse(gh.labelled())

    def test_a_pin_that_does_not_move_reads_no_agent_history(self) -> None:
        gh = FakeGh([(5, HISTORY[2])], pins={BASE: NEW_REV, HEAD: NEW_REV})
        self.assertEqual(self.run_pin(gh), [])
        self.assertFalse(any(c[:2] == ["pr", "list"] for c in gh.calls))

    def test_dry_run_and_failures_never_label_and_never_raise(self) -> None:
        gh = FakeGh([(5, HISTORY[2])])
        self.assertEqual(mod.label_pin(gh, REPO, 77, BASE, HEAD, dry_run=True), [5])
        self.assertFalse(gh.labelled())
        for fail_on in ("/contents/", "pr list", "/compare/", "-X POST"):
            with self.subTest(fail_on=fail_on):
                self.assertEqual(self.run_pin(FakeGh([(5, HISTORY[2])], fail_on=fail_on)), [])

    def test_arguments_are_validated(self) -> None:
        for argv in (["label-pin", "--repository", REPO, "--pr", "1", "--base-sha", "main", "--head-sha", HEAD],
                     ["list-merged", "--repository", "not a repo"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                mod.main(argv, FakeGh([]))


class HandoffTests(unittest.TestCase):
    BASE_ARGS = ["python3", str(EMIT), "--repository", "ghcr.io/switchroom/switchroom", "--revision", "b" * 40,
                 "--digest", "sha256:" + "a" * 64, "--agent-manifest", str(AGENT_MANIFEST)]

    def emit(self, urgent: str) -> tuple[dict, str]:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "handoff.json"
            result = subprocess.run([*self.BASE_ARGS, "--urgent-changes", urgent, "--output", str(output)],
                                    cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(output.read_text())["fleet"], result.stderr

    def test_handoff_carries_urgent_changes_only_when_there_are_some(self) -> None:
        listed = [{"commit": "4" * 40, "pr": 12}, {"commit": "3" * 40, "pr": 9}]
        fleet, _ = self.emit(json.dumps(listed))
        self.assertEqual(fleet["urgent_changes"], [{"commit": "3" * 40, "pr": 9}, {"commit": "4" * 40, "pr": 12}])
        for empty in ("", "[]"):
            self.assertNotIn("urgent_changes", self.emit(empty)[0])

    def test_a_malformed_list_is_dropped_with_a_warning_never_failing_the_handoff(self) -> None:
        for bad in ("{", '{"pr": 1}', '[{"pr": 1, "commit": "main"}]', '[{"pr": true, "commit": "%s"}]' % ("3" * 40),
                    '[{"pr": 1, "commit": "%s", "extra": 1}]' % ("3" * 40), json.dumps([{"pr": n, "commit": "3" * 40}
                                                                                       for n in range(1, 60)])):
            with self.subTest(bad=bad):
                fleet, stderr = self.emit(bad)
                self.assertNotIn("urgent_changes", fleet)
                self.assertIn("::warning", stderr)


class WorkflowTests(unittest.TestCase):
    def test_pin_labeller_is_scoped_to_bot_pin_branches_and_writes_only_labels(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        self.assertEqual(data["permissions"], {"contents": "read"})
        job = data["jobs"]["label-pin"]
        self.assertEqual(job["permissions"], {"contents": "read", "pull-requests": "write"})
        self.assertIn("startsWith(github.event.pull_request.head.ref, 'release/pin-agent-')", job["if"])
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", job["if"])
        self.assertEqual(job["steps"][0]["with"]["ref"], "${{ github.event.pull_request.base.sha }}")
        self.assertNotIn("secrets.", text)
        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("${{", job["steps"][1]["run"])  # event data reaches the shell only as env

    def test_fleet_image_lists_urgency_in_promotion_and_hands_it_off_from_both_publishers(self) -> None:
        text = FLEET_IMAGE.read_text(encoding="utf-8")
        jobs = yaml.safe_load(text)["jobs"]
        self.assertEqual(jobs["promotion"]["outputs"]["urgent-changes"], "${{ steps.urgency.outputs.urgent-changes }}")
        urgency = next(s for s in jobs["promotion"]["steps"] if s.get("id") == "urgency")
        self.assertTrue(urgency["continue-on-error"])
        self.assertIn("scripts/release-urgency.py list-merged", urgency["run"])
        for name in ("publish", "promote"):
            emit = next(s for s in jobs[name]["steps"] if s.get("name") == "Emit exact Fleet handoff manifest")
            self.assertEqual(emit["env"]["URGENT_CHANGES"], "${{ needs.promotion.outputs.urgent-changes }}")
            self.assertIn('--urgent-changes "$URGENT_CHANGES"', emit["run"])
            self.assertNotIn("pull-requests", jobs[name]["permissions"])


if __name__ == "__main__":
    unittest.main()
