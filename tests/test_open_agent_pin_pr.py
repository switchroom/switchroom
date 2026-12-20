from __future__ import annotations

import base64
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/open-agent-pin-pr.py"

spec = importlib.util.spec_from_file_location("open_agent_pin_pr", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

REPO = "switchroom/switchroom"
SHA = "a" * 40
OTHER_SHA = "b" * 40
DIGEST = "sha256:" + "1" * 64
OLD_DIGEST = "sha256:" + "0" * 64
MAIN_SHA = "c" * 40
BRANCH_SHA = "d" * 40
PREVIOUS_HEAD = "9" * 40  # head of the older pin PR (#76, for OTHER_SHA) the fake can hold open
BRANCH = f"release/pin-agent-{SHA[:8]}"
PR_URL = "https://github.com/switchroom/switchroom/pull/77"
RUN_URL = "https://github.com/switchroom/hermes-agent/actions/runs/123"


def manifest(**overrides: Any) -> dict[str, Any]:
    data = {
        "schema_version": 1,
        "repository": mod.AGENT_REPOSITORY,
        "revision": SHA,
        "digest": DIGEST,
        "immutable_ref": f"{mod.AGENT_REPOSITORY}@{DIGEST}",
    }
    data.update(overrides)
    return data


def handoff_commit(headline: str, *, trailer: bool = True, login: str = "release-bot[bot]") -> dict[str, Any]:
    body = "Published digest x.\n\nRelease-Handoff-Stage: pin-fleet" if trailer else "hand edit"
    return {"messageHeadline": headline, "messageBody": body, "authors": [{"login": login}]}


def contents_payload(content: bytes, blob_sha: str = "blob" + "0" * 36) -> dict[str, Any]:
    return {"type": "file", "encoding": "base64", "content": base64.b64encode(content).decode("ascii"), "sha": blob_sha}


def queue_payload(queued: bool) -> str:
    return json.dumps({"data": {"repository": {"pullRequest": {"isInMergeQueue": queued}}}})


def is_queue_read(args: list[str]) -> bool:
    return args[:2] == ["api", "graphql"] and "isInMergeQueue" in args[3]


class FakeGh:
    """Scripted stand-in for the gh CLI; records every call and serves canned responses."""

    def __init__(
        self,
        *,
        main_manifest: dict[str, Any] | None,
        branch_manifest: dict[str, Any] | None = None,
        branch_present: bool = False,
        open_pr: dict[str, Any] | None = None,
        pr_view: dict[str, Any] | None = None,
        upstream: dict[str, bytes] | None = None,
        agent_dirs: dict[str, str] | None = None,
    ) -> None:
        self.upstream = dict(upstream or {})
        self.branch_upstream: dict[str, bytes] = {}
        self.agent_dirs = dict(agent_dirs or {})
        self.previous_pins: list[dict[str, Any]] = []
        # The older pin #76 as `gh pr view` shows it. Default: armed with checks still running,
        # which is a healthy pin the handoff must only wait for.
        self.previous_view: dict[str, Any] = {"state": "OPEN", "autoMergeRequest": {"enabledAt": "then"},
                                              "mergeStateStatus": "BLOCKED"}
        self.previous_queued = False
        self.previous_files = [mod.FLEET_MANIFEST_PATH]
        self.previous_rollup: list[dict[str, Any]] = []
        self.previous_commits: list[dict[str, Any]] = [handoff_commit("release: pin Agent bbbbbbbb (000000000000)")]
        self.comments: dict[str, list[dict[str, Any]]] = {}  # PR number -> its comments
        self.other_branches: dict[str, tuple[str, dict[str, Any]]] = {}  # branch -> (head, manifest)
        self.previous_manifest: dict[str, Any] | None = manifest(revision=OTHER_SHA)
        self.on_previous_arm = lambda: None
        self.on_previous_view = lambda: None
        self.comparison = "ahead"
        self.comparisons: dict[str, str] = {}  # per compare base, over ``comparison``
        self.main_manifest = main_manifest
        self.branch_manifest = branch_manifest
        self.branch_present = branch_present
        self.open_pr = open_pr
        self.pr_view = pr_view or {"state": "OPEN", "autoMergeRequest": None}
        self.pr_view_calls = 0
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, args: list[str], input_text: str | None = None) -> str:
        self.calls.append((list(args), input_text))
        if is_queue_read(args):
            if "number:76)" in args[3]:
                return queue_payload(self.previous_queued)
            return queue_payload(bool(self.pr_view.get("isInMergeQueue")))
        if args[:3] == ["pr", "view", "76"]:
            if args[-1] == "files,commits,statusCheckRollup":
                return json.dumps({"files": [{"path": f} for f in self.previous_files],
                                   "commits": self.previous_commits, "statusCheckRollup": self.previous_rollup})
            if args[-1] == "comments":
                return json.dumps({"comments": self.comments.get("76", [])})
            self.on_previous_view()
            return json.dumps({"headRefOid": PREVIOUS_HEAD, "headRefName": "release/pin-agent-bbbbbbbb",
                               "url": PR_URL[:-2] + "76", "number": 76, **self.previous_view})
        if args[:2] == ["pr", "merge"] and args[-1] == "76":
            self.on_previous_arm()
            return ""
        if args[:3] == ["pr", "close", "76"]:
            self.previous_view = {**self.previous_view, "state": "CLOSED", "autoMergeRequest": None}
            self.previous_pins.clear()
            return ""
        if args[0] == "api":
            return self.api(args[1], args[3], input_text)
        if args[:2] == ["pr", "list"]:
            return json.dumps([self.open_pr] if self.open_pr else [])
        if args[:2] == ["pr", "create"]:
            return f"Creating pull request\n{PR_URL}\n"
        if args[:2] == ["pr", "view"] and args[-1] == "comments":
            return json.dumps({"comments": self.comments.get(args[2], [])})
        if args[:2] == ["pr", "view"]:
            self.pr_view_calls += 1
            view = {"headRefOid": BRANCH_SHA, "mergeStateStatus": "CLEAN", "url": PR_URL, "number": 77, **self.pr_view}
            if self.pr_view_calls > 1 and view["state"] == "OPEN":
                view["state"] = "MERGED"
            return json.dumps(view)
        if args[:2] == ["pr", "merge"]:
            return ""
        raise AssertionError(f"unexpected gh call {args}")

    def api(self, path: str, method: str, input_text: str | None) -> str:
        if path.startswith(f"repos/{REPO}/pulls?state=open&base=main&per_page=100&page="):
            start = (int(path.split("=")[-1]) - 1) * 100
            return json.dumps(self.previous_pins[start:start + 100])
        if path.startswith(f"repos/{mod.AGENT_SOURCE_REPO}/compare/") and path.endswith(f"...{SHA}?per_page=1"):
            base = path.split("/compare/", 1)[1].split("...", 1)[0]
            return json.dumps({"status": self.comparisons.get(base, self.comparison)})
        if path == f"repos/{REPO}/git/ref/heads/main":
            return json.dumps({"object": {"sha": MAIN_SHA}})
        for name, (head, _) in self.other_branches.items():
            if path == f"repos/{REPO}/git/ref/heads/{name}":
                return json.dumps({"object": {"sha": head}})
            if path == f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={head}":
                return json.dumps(contents_payload(mod.canonical_json(self.other_branches[name][1]).encode("utf-8")))
        if path.startswith(f"repos/{REPO}/git/ref/heads/release/pin-agent-") and path != f"repos/{REPO}/git/ref/heads/{BRANCH}":
            raise mod.GhError(["api", path], 1, "", "HTTP 404: Not Found")
        if path == f"repos/{REPO}/git/ref/heads/{BRANCH}":
            if self.branch_present:
                return json.dumps({"object": {"sha": BRANCH_SHA}})
            raise mod.GhError(["api", path], 1, "", "HTTP 404: Not Found")
        if path == f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={MAIN_SHA}":
            if self.main_manifest is None:
                raise mod.GhError(["api", path], 1, "", "HTTP 404: Not Found")
            return json.dumps(contents_payload(mod.canonical_json(self.main_manifest).encode("utf-8")))
        if path == f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={PREVIOUS_HEAD}":
            if self.previous_manifest is None:
                raise mod.GhError(["api", path], 1, "", "HTTP 404: Not Found")
            return json.dumps(contents_payload(mod.canonical_json(self.previous_manifest).encode("utf-8")))
        if path == f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={BRANCH_SHA}":
            if self.branch_manifest is None:
                raise mod.GhError(["api", path], 1, "", "HTTP 404: Not Found")
            return json.dumps(contents_payload(mod.canonical_json(self.branch_manifest).encode("utf-8")))
        if path == f"repos/{REPO}/git/trees/{MAIN_SHA}?recursive=1":
            files = [mod.FLEET_MANIFEST_PATH, "plugins/x/plugin.py", *self.upstream]
            return json.dumps({"truncated": False, "tree": [{"path": f, "type": "blob"} for f in files]})
        if path == f"repos/{mod.AGENT_SOURCE_REPO}/contents/plugins?ref={SHA}":
            return json.dumps([{"name": n, "type": "dir", "sha": t} for n, t in self.agent_dirs.items()])
        for upath in self.upstream:
            if path == f"repos/{REPO}/contents/{upath}?ref={MAIN_SHA}":
                return json.dumps(contents_payload(self.upstream[upath]))
            if path == f"repos/{REPO}/contents/{upath}?ref={BRANCH_SHA}":
                if upath in self.branch_upstream:
                    return json.dumps(contents_payload(self.branch_upstream[upath]))
                return json.dumps(contents_payload(self.upstream[upath]))
            if path == f"repos/{REPO}/contents/{upath}" and method == "PUT":
                self.branch_upstream[upath] = base64.b64decode(json.loads(input_text or "{}")["content"])
                return json.dumps({"commit": {"sha": "f" * 40}})
        if path == f"repos/{REPO}/git/refs" and method == "POST":
            return json.dumps({"ref": f"refs/heads/{BRANCH}"})
        if path == f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}" and method == "PUT":
            payload = json.loads(input_text or "{}")
            self.branch_manifest = json.loads(base64.b64decode(payload["content"]).decode("utf-8"))
            self.branch_present = True
            return json.dumps({"commit": {"sha": "e" * 40}})
        raise AssertionError(f"unexpected api call {method} {path}")

    def writes(self) -> list[list[str]]:
        return [
            args
            for args, _ in self.calls
            if (args[0] == "api" and args[3] in {"POST", "PUT", "PATCH", "DELETE"})
            or args[:2] in (["pr", "create"], ["pr", "merge"], ["pr", "close"])
        ]


def run_main(gh: FakeGh, *, dry_run: bool = False, data: dict[str, Any] | None = None, expected: str = SHA,
             extra: list[str] | None = None) -> tuple[int, dict[str, Any] | None, str]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "agent-image-manifest.json"
        path.write_text(json.dumps(data if data is not None else manifest()), encoding="utf-8")
        argv = ["--manifest", str(path), "--expected-revision", expected, "--source-run-url", RUN_URL, "--fleet-repo", REPO]
        if dry_run:
            argv.append("--dry-run")
        argv += extra or []
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mod.main(argv, gh=gh)
        result = json.loads(out.getvalue()) if code == 0 else None
        return code, result, err.getvalue()


class ManifestValidationTests(unittest.TestCase):
    def test_accepts_a_manifest_for_the_expected_revision(self) -> None:
        validated = mod.validate_manifest(manifest(), expected_revision=SHA)
        self.assertEqual(list(validated), sorted(mod.MANIFEST_KEYS))
        self.assertEqual(mod.canonical_json(validated), json.dumps(manifest(), indent=2, sort_keys=True) + "\n")

    def test_rejects_revision_that_is_not_the_triggering_head_sha(self) -> None:
        with self.assertRaisesRegex(mod.HandoffError, "head_sha"):
            mod.validate_manifest(manifest(), expected_revision=OTHER_SHA)
        with self.assertRaisesRegex(mod.HandoffError, "expected revision"):
            mod.validate_manifest(manifest(), expected_revision="main")

    def test_rejects_malformed_fields(self) -> None:
        cases = {
            "wrong repository": manifest(repository="ghcr.io/nousresearch/hermes-agent", immutable_ref=f"ghcr.io/nousresearch/hermes-agent@{DIGEST}"),
            "short revision": manifest(revision=SHA[:7]),
            "non-hex revision": manifest(revision="g" * 40),
            "bad digest": manifest(digest="sha256:abc", immutable_ref=f"{mod.AGENT_REPOSITORY}@sha256:abc"),
            "mismatched immutable_ref": manifest(immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"),
            "tag ref": manifest(immutable_ref=f"{mod.AGENT_REPOSITORY}:sha-{SHA}"),
            "schema": manifest(schema_version=2),
            "extra key": manifest(extra=True),
        }
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(mod.HandoffError):
                mod.validate_manifest(data, expected_revision=SHA)
        with self.assertRaises(mod.HandoffError):
            mod.validate_manifest({k: v for k, v in manifest().items() if k != "digest"}, expected_revision=SHA)
        with self.assertRaises(mod.HandoffError):
            mod.validate_manifest([manifest()], expected_revision=SHA)

    def test_cli_fails_closed_on_invalid_manifest_without_touching_github(self) -> None:
        gh = FakeGh(main_manifest=None)
        code, _, err = run_main(gh, expected=OTHER_SHA)
        self.assertEqual(code, 1)
        self.assertIn("::error::", err)
        self.assertEqual(gh.calls, [])


def pin_row(name: str = "release/pin-agent-bbbbbbbb", repo: str = REPO) -> dict[str, Any]:
    return {"number": 76, "head": {"ref": name, "repo": {"full_name": repo}}}


STRANDED = {"state": "OPEN", "autoMergeRequest": None, "mergeStateStatus": "CLEAN"}
ARMED = {"enabledAt": "then"}
ARMED_RUNNING = {"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "BLOCKED"}
RED = [{"__typename": "CheckRun", "name": "source-checks", "status": "COMPLETED", "conclusion": "FAILURE"},
       {"__typename": "CheckRun", "name": "history-root", "status": "COMPLETED", "conclusion": "SUCCESS"}]
RUNNING = [{"__typename": "CheckRun", "name": "source-checks", "status": "IN_PROGRESS", "conclusion": None}]


def previous_arms(gh: FakeGh) -> list[list[str]]:
    return [args for args, _ in gh.calls if args[:2] == ["pr", "merge"] and args[-1] == "76"]


def previous_closes(gh: FakeGh) -> list[list[str]]:
    return [args for args, _ in gh.calls if args[:3] == ["pr", "close", "76"]]


def no_sleep(test: unittest.TestCase):
    def sleep(seconds: float) -> None:
        test.fail(f"the handoff slept {seconds}s behind an older pin it contains")
    return sleep


class PreviousPinTests(unittest.TestCase):
    """Another open Agent pin is settled at once; only a queued or held pin is waited for."""

    def handoff(self, gh: FakeGh, sleep, *, dry_run: bool = False) -> dict[str, Any]:
        return mod.ensure_pin_pr(mod.GitHub(REPO, gh, sleep=sleep), manifest(), source_run_url=RUN_URL, dry_run=dry_run)

    def older_pin(self, view: dict[str, Any] | None = None, **changes: Any) -> FakeGh:
        gh = FakeGh(main_manifest=manifest(revision="8" * 40))
        gh.previous_pins = [pin_row()]
        gh.previous_view = dict(view or ARMED_RUNNING)
        gh.previous_rollup = list(RUNNING)
        for key, value in changes.items():
            setattr(gh, key, value)
        return gh

    def test_twenty_first_of_december_a_newer_release_closes_the_older_pin_and_opens_its_own_at_once(self):
        # #684 (Agent f79f003f) was armed with its checks running; Agent 06239640 contains it.
        gh = self.older_pin()
        result = self.handoff(gh, no_sleep(self))
        self.assertEqual((result["status"], result["merge"]), ("pr-created", "merged"))
        close = previous_closes(gh)
        self.assertEqual(len(close), 1)
        self.assertNotIn("--delete-branch", close[0])
        comment = close[0][close[0].index("--comment") + 1]
        for needle in (SHA, BRANCH, OTHER_SHA, "Superseded", "merge queue"):
            self.assertIn(needle, comment)
        # The queue is read again right before the close, and the close comes before this pin's base.
        before_close = [args for args, _ in gh.calls[:next(i for i, (a, _) in enumerate(gh.calls) if a[:2] == ["pr", "close"])]]
        self.assertTrue(is_queue_read(before_close[-1]) and "number:76)" in before_close[-1][3])
        order = [args[:2] for args, _ in gh.calls if args[:2] in (["pr", "close"], ["pr", "create"])]
        self.assertEqual(order, [["pr", "close"], ["pr", "create"]])
        self.assertLess(next(i for i, (a, _) in enumerate(gh.calls) if a[:2] == ["pr", "close"]),
                        next(i for i, (a, _) in enumerate(gh.calls) if "git/ref/heads/main" in a[1]))
        body = next(text for args, text in gh.calls if args[:2] == ["pr", "create"])
        self.assertIn("Supersedes #76", body)
        self.assertEqual(previous_arms(gh), [])
        # The ancestry proof is the compare API on the Agent repository, older pin first.
        self.assertIn(["api", f"repos/{mod.AGENT_SOURCE_REPO}/compare/{OTHER_SHA}...{SHA}?per_page=1", "-X", "GET"],
                      [args for args, _ in gh.calls])

    def test_every_older_descendant_pin_outside_the_queue_is_superseded_without_waiting(self):
        cases = {
            "armed, checks running": (ARMED_RUNNING, RUNNING, "checks were still running or failed"),
            "armed, in conflict": ({"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "DIRTY"}, [],
                                   "conflicts with main"),
            "armed, failed checks": (ARMED_RUNNING, RED, "checks were still running or failed"),
            "dropped by the queue, green": (STRANDED, [], "merge queue dropped it"),
            "disarmed, failed checks settled": ({"state": "OPEN", "autoMergeRequest": None,
                                                 "mergeStateStatus": "BLOCKED"}, RED, "failed checks"),
        }
        for label, (view, rollup, reason) in cases.items():
            with self.subTest(label):
                gh = self.older_pin(view, previous_rollup=rollup,
                                    previous_files=[mod.FLEET_MANIFEST_PATH, UPSTREAM_PATH])
                result = self.handoff(gh, no_sleep(self))
                self.assertEqual(result["status"], "pr-created")
                self.assertEqual(len(previous_closes(gh)), 1)
                self.assertIn(reason, previous_closes(gh)[0][-1])
                self.assertEqual(previous_arms(gh), [])

    def test_an_armed_pin_whose_checks_are_green_is_waited_for_not_superseded(self):
        # Its CI finished and it is about to enter the queue: superseding it would let a burst of
        # releases starve every pin. It lands, and this release pins on top of it.
        for state in ("CLEAN", "BEHIND", "HAS_HOOKS", "UNKNOWN"):
            with self.subTest(state):
                gh = self.older_pin({"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": state})
                sleeps: list[float] = []

                def landed(seconds, gh=gh, sleeps=sleeps):
                    self.assertEqual(gh.writes(), [])
                    sleeps.append(seconds)
                    gh.previous_pins.clear()
                    gh.main_manifest = manifest(revision=OTHER_SHA)

                result = self.handoff(gh, landed)
                self.assertEqual(sleeps, [mod.PREVIOUS_PIN_SECONDS])
                self.assertEqual(previous_closes(gh), [])
                self.assertEqual(previous_arms(gh), [])
                self.assertEqual(result["status"], "pr-created")

    def test_an_armed_clean_pin_that_never_queues_is_nudged_once_then_superseded(self):
        # switchroom#560: CLEAN and armed, auto-merge never fired. The opener must not wait for ever.
        gh = self.older_pin({"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "CLEAN"})
        sleeps: list[float] = []
        result = self.handoff(gh, sleeps.append)
        nudges = previous_arms(gh)
        self.assertEqual(nudges, [["pr", "merge", "--squash", "--match-head-commit", PREVIOUS_HEAD, "-R", REPO, "76"]])
        # Nudged on the third CLEAN check of the same head, superseded on the eighth.
        self.assertEqual(sleeps, [mod.PREVIOUS_PIN_SECONDS] * (mod.LANDING_POLLS_BEFORE_SUPERSEDE - 1))
        nudge_at = next(i for i, (a, _) in enumerate(gh.calls) if a[:2] == ["pr", "merge"])
        close_at = next(i for i, (a, _) in enumerate(gh.calls) if a[:2] == ["pr", "close"])
        self.assertLess(nudge_at, close_at)
        comment = previous_closes(gh)[0][-1]
        self.assertIn("outside the merge queue", comment)
        self.assertIn("even after a direct merge request", comment)
        self.assertEqual(result["status"], "pr-created")
        self.assertIn("Supersedes #76", next(text for args, text in gh.calls if args[:2] == ["pr", "create"]))

    def test_an_armed_clean_pin_that_the_nudge_puts_in_the_queue_is_left_to_land(self):
        gh = self.older_pin({"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "CLEAN"})
        sleeps: list[float] = []

        def enqueued():
            gh.previous_queued = True

        gh.on_previous_arm = enqueued

        def clock(seconds):
            sleeps.append(seconds)
            if len(sleeps) == mod.LANDING_POLLS_BEFORE_SUPERSEDE + 2:  # it sat in the queue past the bound
                gh.previous_pins.clear()
                gh.main_manifest = manifest(revision=OTHER_SHA)

        result = self.handoff(gh, clock)
        self.assertEqual(len(previous_arms(gh)), 1)
        self.assertEqual(previous_closes(gh), [])
        self.assertEqual(result["status"], "pr-created")

    def test_an_armed_unstable_pin_is_superseded_at_once(self):
        # A failing check keeps it out of the queue and its own watch fails at once.
        gh = self.older_pin({"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "UNSTABLE"})
        result = self.handoff(gh, no_sleep(self))
        self.assertEqual(result["status"], "pr-created")
        self.assertIn("UNSTABLE", previous_closes(gh)[0][-1])
        self.assertEqual(previous_arms(gh), [])

    def test_an_armed_pin_stuck_in_another_green_state_is_superseded_after_the_bound(self):
        gh = self.older_pin({"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "UNKNOWN"})
        sleeps: list[float] = []
        result = self.handoff(gh, sleeps.append)
        self.assertEqual(len(sleeps), mod.LANDING_POLLS_BEFORE_SUPERSEDE - 1)
        self.assertEqual(previous_arms(gh), [])  # only a CLEAN head is handed to the merge
        self.assertNotIn("direct merge request", previous_closes(gh)[0][-1])
        self.assertEqual(result["status"], "pr-created")

    def test_the_landing_bound_restarts_when_the_pin_spends_time_in_the_queue(self):
        gh = self.older_pin({"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "UNKNOWN"})
        sleeps: list[float] = []

        def clock(seconds):
            sleeps.append(seconds)
            # Armed for 5 checks, queued for 1, then the queue dropped it back to armed.
            gh.previous_queued = len(sleeps) == 5

        result = self.handoff(gh, clock)
        self.assertEqual(len(sleeps), 5 + mod.LANDING_POLLS_BEFORE_SUPERSEDE)
        self.assertEqual(result["status"], "pr-created")

    def test_an_armed_pin_that_turns_green_just_before_the_close_is_left_to_land(self):
        gh = self.older_pin()  # armed, checks running when judged
        views = []

        def turns_green():
            views.append(1)
            if len(views) == 2:  # the re-read right before the close
                gh.previous_view = {"state": "OPEN", "autoMergeRequest": ARMED, "mergeStateStatus": "CLEAN"}

        gh.on_previous_view = turns_green

        def landed(seconds):
            gh.previous_pins.clear()
            gh.main_manifest = manifest(revision=OTHER_SHA)

        result = self.handoff(gh, landed)
        self.assertEqual(previous_closes(gh), [])
        self.assertEqual(result["status"], "pr-created")

    def test_only_a_pin_whose_commits_the_handoff_wrote_is_superseded(self):
        pin = handoff_commit("release: pin Agent bbbbbbbb (000000000000)")
        provenance = handoff_commit("release: move plugins/x/UPSTREAM.json provenance to Agent bbbbbbbb (tree unchanged)")
        refresh = {"messageHeadline": "Merge branch 'main' into release/pin-agent-bbbbbbbb", "messageBody": "",
                   "authors": [{"login": "release-bot[bot]"}]}
        superseded = {
            "pin and provenance commits": [pin, provenance],
            "plus the bot's update-branch merge": [pin, refresh],
        }
        held = {
            "a hand-edited UPSTREAM.json commit": [pin, handoff_commit("fix provenance by hand", trailer=False,
                                                                       login="someone")],
            "a merge made by someone else": [pin, {**refresh, "authors": [{"login": "someone"}]}],
            "a merge of another branch": [pin, {**refresh, "messageHeadline": "Merge branch 'work' into release/pin-agent-bbbbbbbb"}],
            "no commits listed": [],
            "an unreadable commit list": "x",
        }
        for label, commits in {**superseded, **held}.items():
            with self.subTest(label):
                gh = self.older_pin(previous_commits=commits, previous_files=[mod.FLEET_MANIFEST_PATH, UPSTREAM_PATH])
                sleeps: list[float] = []
                if label in superseded:
                    self.handoff(gh, no_sleep(self))
                    self.assertEqual(len(previous_closes(gh)), 1)
                else:
                    with self.assertRaisesRegex(mod.HandoffError, "commits the handoff did not write"):
                        self.handoff(gh, sleeps.append)
                    self.assertEqual(len(sleeps), mod.PREVIOUS_PIN_POLLS)
                    self.assertEqual(gh.writes(), [])

    def test_a_pin_that_is_not_an_ancestor_is_never_superseded(self):
        # The open pin already carries this revision or a newer one: this (late) release opens nothing.
        for relation in ("behind", "identical"):
            with self.subTest(relation):
                gh = self.older_pin(comparison=relation)
                result = self.handoff(gh, no_sleep(self))
                self.assertEqual(result, {"status": "newer-pin-open", "pr_url": None, "newer_pin": 76})
                self.assertEqual(gh.writes(), [])
                self.assertFalse(any("git/ref/heads/main" in args[1] for args, _ in gh.calls))
        # Unrelated history: refuse at once, write nothing, open no second pin beside it.
        for relation in ("diverged", "unknown"):
            with self.subTest(relation):
                gh = self.older_pin(comparison=relation)
                with self.assertRaisesRegex(mod.HandoffError, "pin #76 .*not an ancestor"):
                    self.handoff(gh, no_sleep(self))
                self.assertEqual(gh.writes(), [])

    def test_a_newer_pin_the_queue_dropped_is_armed_again_instead_of_waiting_behind_it(self):
        gh = self.older_pin(STRANDED, comparison="behind")
        result = self.handoff(gh, no_sleep(self))
        self.assertEqual(result["status"], "newer-pin-open")
        self.assertEqual(previous_arms(gh), [["pr", "merge", "--auto", "--squash", "-R", REPO, "76"]])
        self.assertEqual(previous_closes(gh), [])

    def test_a_pin_in_the_merge_queue_is_never_closed_and_is_waited_for(self):
        for view in (ARMED_RUNNING, STRANDED):  # the queue can clear autoMergeRequest
            with self.subTest(view=view):
                gh = self.older_pin(view, previous_queued=True)
                sleeps: list[float] = []

                def landed(seconds, gh=gh, sleeps=sleeps):
                    self.assertEqual(gh.writes(), [])
                    sleeps.append(seconds)
                    if len(sleeps) == 2:
                        gh.previous_pins.clear()
                        gh.main_manifest = manifest(revision=OTHER_SHA)

                result = self.handoff(gh, landed)
                self.assertEqual(sleeps, [mod.PREVIOUS_PIN_SECONDS] * 2)
                self.assertEqual(previous_closes(gh), [])
                self.assertEqual(previous_arms(gh), [])
                self.assertEqual((result["status"], result["merge"]), ("pr-created", "merged"))
                self.assertNotIn("Supersedes", next(text for args, text in gh.calls if args[:2] == ["pr", "create"]))

    def test_a_pin_that_enters_the_queue_while_being_superseded_is_left_to_land(self):
        gh = self.older_pin()
        reads = []

        def queue_moves(args: list[str], input_text: str | None = None) -> str:
            if is_queue_read(args) and "number:76)" in args[3]:
                reads.append(1)
                gh.previous_queued = len(reads) >= 2  # the judgement saw it outside, the close re-check inside
            return gh(args, input_text)

        def landed(seconds):
            gh.previous_pins.clear()
            gh.main_manifest = manifest(revision=OTHER_SHA)

        result = mod.ensure_pin_pr(mod.GitHub(REPO, queue_moves, sleep=landed), manifest(),
                                   source_run_url=RUN_URL, dry_run=False)
        self.assertEqual(previous_closes(gh), [])
        self.assertEqual(result["status"], "pr-created")

    def test_a_queued_pin_that_never_lands_fails_after_the_wait_without_writing(self):
        gh = self.older_pin(previous_queued=True)
        sleeps: list[float] = []
        with self.assertRaisesRegex(mod.HandoffError, r"pin #76 is still open \(is in the merge queue\)"):
            self.handoff(gh, sleeps.append)
        self.assertEqual(len(sleeps), mod.PREVIOUS_PIN_POLLS)
        self.assertEqual(gh.writes(), [])

    def test_a_held_or_unreadable_pin_is_waited_for_and_never_closed(self):
        cases = {
            "draft": dict(previous_view={**ARMED_RUNNING, "isDraft": True}),
            "draft by merge state": dict(previous_view={"state": "OPEN", "autoMergeRequest": None,
                                                        "mergeStateStatus": "DRAFT"}),
            "disarmed while checks run": dict(previous_view={"state": "OPEN", "autoMergeRequest": None,
                                                             "mergeStateStatus": "BLOCKED"}),
            "disarmed in conflict": dict(previous_view={"state": "OPEN", "autoMergeRequest": None,
                                                        "mergeStateStatus": "DIRTY"}),
            "a hand-made change rides on it": dict(previous_files=[mod.FLEET_MANIFEST_PATH, "plugins/x/plugin.py"]),
            "it does not touch the manifest": dict(previous_files=[UPSTREAM_PATH]),
            "its manifest is missing": dict(previous_manifest=None),
            "its manifest is unreadable": dict(previous_manifest={"revision": "main"}),
        }
        for label, changes in cases.items():
            with self.subTest(label):
                gh = self.older_pin(**changes)
                sleeps: list[float] = []
                with self.assertRaisesRegex(mod.HandoffError, "pin #76 is still open"):
                    self.handoff(gh, sleeps.append)
                self.assertEqual(len(sleeps), mod.PREVIOUS_PIN_POLLS)
                self.assertEqual(gh.writes(), [])

    def test_a_green_pin_carrying_other_files_is_armed_once_while_waiting(self):
        gh = self.older_pin(STRANDED, previous_files=[mod.FLEET_MANIFEST_PATH, "plugins/x/plugin.py"])
        sleeps: list[float] = []

        def clock(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                gh.previous_pins.clear()
                gh.main_manifest = manifest(revision=OTHER_SHA)

        result = self.handoff(gh, clock)
        self.assertEqual(len(previous_arms(gh)), 1)
        self.assertEqual(previous_closes(gh), [])
        self.assertEqual(result["status"], "pr-created")

    def test_an_unreadable_pin_does_not_fail_a_handoff_that_only_has_to_wait(self):
        gh = self.older_pin()

        def flaky(args: list[str], input_text: str | None = None) -> str:
            if args[:3] == ["pr", "view", "76"]:
                raise mod.GhError(args, 1, "", "GraphQL: Could not resolve to a PullRequest")
            return gh(args, input_text)

        def merged(seconds):
            gh.previous_pins.clear()
            gh.main_manifest = manifest(revision=OTHER_SHA)

        result = mod.ensure_pin_pr(mod.GitHub(REPO, flaky, sleep=merged), manifest(),
                                   source_run_url=RUN_URL, dry_run=False)
        self.assertEqual(result["status"], "pr-created")
        self.assertEqual(previous_closes(gh), [])

    def test_waits_past_a_long_listing_before_reading_main_or_writing(self):
        gh = self.older_pin(previous_queued=True)
        gh.previous_pins = [pin_row("other")] * 100 + [pin_row()]

        def merged(seconds):
            self.assertFalse(gh.writes())
            self.assertFalse(any("git/ref/heads/main" in args[1] for args, _ in gh.calls))
            gh.previous_pins.clear()
            gh.main_manifest = manifest(revision=OTHER_SHA)

        result = self.handoff(gh, merged)
        self.assertEqual(result["merge"], "merged")

    def test_older_run_cannot_undo_the_pin_that_just_merged(self):
        gh = self.older_pin(previous_queued=True)

        def newer_merged(seconds):
            gh.previous_pins.clear()
            gh.main_manifest = manifest(revision=OTHER_SHA)
            gh.comparison = "behind"

        result = self.handoff(gh, newer_merged)
        self.assertEqual(result["status"], "superseded")
        self.assertEqual(gh.writes(), [])

    def test_a_failed_close_fails_the_handoff_before_it_writes_its_own_pin(self):
        gh = self.older_pin()

        def refuse(args: list[str], input_text: str | None = None) -> str:
            if args[:2] == ["pr", "close"]:
                gh.calls.append((list(args), input_text))
                raise mod.GhError(args, 1, "", "HTTP 403: Resource not accessible by integration")
            return gh(args, input_text)

        with self.assertRaisesRegex(mod.HandoffError, "pr close 76"):
            mod.ensure_pin_pr(mod.GitHub(REPO, refuse, sleep=no_sleep(self)), manifest(),
                              source_run_url=RUN_URL, dry_run=False)
        self.assertEqual([w[:2] for w in gh.writes()], [["pr", "close"]])

    def test_dry_run_reports_the_supersede_and_the_new_pin_without_writing(self):
        gh = self.older_pin()
        import contextlib
        import io

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = self.handoff(gh, no_sleep(self), dry_run=True)
        self.assertEqual(result, {"status": "pr-created", "pr_url": None, "dry_run": True})
        self.assertIn("[dry-run] would close Fleet pin #76", err.getvalue())
        self.assertEqual(gh.writes(), [])

    def test_dry_run_reports_a_pin_it_would_wait_for_without_waiting(self):
        for changes in (dict(previous_queued=True), dict(previous_view=STRANDED,
                                                         previous_files=[mod.FLEET_MANIFEST_PATH, "x"])):
            with self.subTest(changes=changes):
                gh = self.older_pin(**changes)
                with self.assertRaisesRegex(mod.HandoffError, "pin #76 is still open"):
                    self.handoff(gh, no_sleep(self), dry_run=True)
                self.assertEqual(gh.writes(), [])

    def test_unrelated_branches_forks_and_own_retry_do_not_block(self):
        gh = FakeGh(main_manifest=None)
        gh.previous_pins = [pin_row("work"), pin_row(repo="other/fork"), pin_row(BRANCH)]
        self.assertIsNone(mod.GitHub(REPO, gh).competing_pin(BRANCH))

    def test_unproven_ancestry_fails_before_any_write(self):
        for status in ("diverged", "unknown"):
            gh = FakeGh(main_manifest=manifest(revision=OTHER_SHA))
            gh.comparison = status
            code, _, err = run_main(gh)
            self.assertEqual(code, 1)
            self.assertIn("ancestry", err)
            self.assertEqual(gh.writes(), [])

    def test_check_rollup_reading(self):
        done = {"__typename": "CheckRun", "status": "COMPLETED"}
        self.assertTrue(mod.checks_settled_red([{**done, "conclusion": "TIMED_OUT"}]))
        self.assertTrue(mod.checks_settled_red([{"__typename": "StatusContext", "state": "ERROR"}]))
        for rollup in (None, [], "x", [None], [{**done, "conclusion": "SUCCESS"}], [{**done, "conclusion": "SKIPPED"}],
                       [{**done, "conclusion": "FAILURE"}, {"__typename": "CheckRun", "status": "QUEUED"}],
                       [{**done, "conclusion": "FAILURE"}, {"__typename": "StatusContext", "state": "EXPECTED"}]):
            with self.subTest(rollup=rollup):
                self.assertFalse(mod.checks_settled_red(rollup))


class RebuildTests(unittest.TestCase):
    def test_twentieth_of_december_a_rebuild_of_the_pinned_revision_opens_no_second_pin(self):
        # Main pinned this revision nine minutes earlier; only the rebuilt image digest differs.
        gh = FakeGh(main_manifest=manifest(digest=OLD_DIGEST, immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"))
        code, result, err = run_main(gh)
        self.assertEqual(code, 0, err)
        self.assertEqual(result, {"status": "rebuild-not-pinned", "pr_url": None})
        self.assertEqual(gh.writes(), [])
        self.assertIn("::notice::", err)
        self.assertIn(DIGEST, err)
        self.assertFalse(any(args[:2] == ["api", f"repos/{REPO}/git/ref/heads/{BRANCH}"] for args, _ in gh.calls))

    def test_a_rebuild_is_not_pinned_even_when_its_old_branch_is_still_there(self):
        gh = FakeGh(main_manifest=manifest(digest=OLD_DIGEST, immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"),
                    branch_present=True, branch_manifest=manifest())
        code, result, _ = run_main(gh)
        self.assertEqual((code, result["status"]), (0, "rebuild-not-pinned"))
        self.assertEqual(gh.writes(), [])


class PhaseTests(unittest.TestCase):
    """--phase open leaves the one-writer group at once; --phase watch waits for the merge."""

    def test_open_phase_arms_the_pin_and_returns_without_waiting_for_the_merge(self):
        gh = FakeGh(main_manifest=None)
        code, result, err = run_main(gh, extra=["--phase", "open"])
        self.assertEqual(code, 0, err)
        self.assertEqual(result, {"status": "pr-created", "pr_url": PR_URL, "auto_merge": "auto-merge enabled"})
        self.assertEqual(gh.pr_view_calls, 1)  # the arming read only; no merge polling
        self.assertEqual([w[:2] for w in gh.writes()][-1], ["pr", "merge"])

    def test_open_phase_opens_nothing_beside_a_newer_pin(self):
        gh = FakeGh(main_manifest=None)
        gh.previous_pins = [pin_row()]
        gh.comparison = "behind"
        code, result, _ = run_main(gh, extra=["--phase", "open"])
        self.assertEqual((code, result["pr_url"], result["status"]), (0, None, "newer-pin-open"))
        self.assertEqual(gh.writes(), [])

    def test_watch_phase_waits_for_the_merge_without_writing_a_pin(self):
        gh = FakeGh(main_manifest=None, branch_present=True, branch_manifest=manifest(),
                    pr_view={"state": "OPEN", "autoMergeRequest": ARMED})
        sleeps: list[float] = []
        result = mod.watch_pin_pr(mod.GitHub(REPO, gh, sleep=sleeps.append), manifest(), PR_URL)
        self.assertEqual(result, {"status": "watched", "pr_url": PR_URL, "merge": "merged"})
        self.assertEqual(sleeps, [mod.WAIT_SECONDS])
        self.assertFalse(any(args[:2] in (["pr", "create"], ["pr", "close"]) for args, _ in gh.calls))
        self.assertFalse(any(args[0] == "api" and args[3] in {"POST", "PUT"} for args, _ in gh.calls))

    def test_watch_phase_succeeds_when_a_newer_release_superseded_the_pin(self):
        # Fleet main pins a descendant, or a newer open pin carries one.
        for where in ("main", "open pin"):
            with self.subTest(where):
                gh = FakeGh(main_manifest=manifest(revision="8" * 40), branch_present=True,
                            branch_manifest=manifest(), pr_view={"state": "CLOSED", "autoMergeRequest": None})
                if where == "main":
                    gh.main_manifest = manifest(revision=OTHER_SHA)
                    gh.comparison = "behind"
                else:
                    gh.previous_pins = [pin_row()]
                    gh.comparisons = {"8" * 40: "ahead", OTHER_SHA: "behind"}
                code, result, err = run_main(gh, extra=["--phase", "watch", "--pr-url", PR_URL])
                self.assertEqual(code, 0, err)
                self.assertEqual(result["status"], "superseded")
                self.assertEqual(gh.writes(), [])

    def closed_pin(self) -> FakeGh:
        gh = FakeGh(main_manifest=manifest(revision="8" * 40), branch_present=True, branch_manifest=manifest(),
                    pr_view={"state": "CLOSED", "autoMergeRequest": None})
        gh.comparisons = {"8" * 40: "ahead", OTHER_SHA: "behind"}
        return gh

    def test_watch_phase_waits_for_the_superseding_pin_that_appears_after_the_close(self):
        # The newer writer closes this pin first and creates its own branch and PR seconds later.
        newer_branch = "release/pin-agent-bbbbbbbb"
        comment = {"body": f"Superseded by the pin for Agent `{OTHER_SHA}` (`{newer_branch}`), which contains this "
                           f"pin's revision `{SHA}`.", "author": {"login": "release-bot"}}
        for where in ("its branch, named in the close comment", "its PR"):
            with self.subTest(where):
                gh = self.closed_pin()
                gh.comments = {"77": [comment]}
                sleeps: list[float] = []

                def appears(seconds, gh=gh, sleeps=sleeps, where=where):
                    sleeps.append(seconds)
                    if len(sleeps) == 2:
                        if where.startswith("its branch"):
                            gh.other_branches = {newer_branch: (PREVIOUS_HEAD, manifest(revision=OTHER_SHA))}
                        else:
                            gh.previous_pins = [pin_row()]

                result = mod.watch_pin_pr(mod.GitHub(REPO, gh, sleep=appears), manifest(), PR_URL)
                self.assertEqual(result["status"], "superseded")
                self.assertEqual(sleeps, [mod.WAIT_SECONDS] * 2)
                self.assertEqual(gh.writes(), [])

    def test_watch_phase_fails_when_the_pin_was_closed_and_nothing_newer_carries_it(self):
        cases = {
            "no newer pin": [],
            "a comment naming a branch that never carries a descendant": [
                {"body": f"Superseded by the pin for Agent `{OTHER_SHA}` (`release/pin-agent-bbbbbbbb`), x"}],
        }
        for label, comments in cases.items():
            with self.subTest(label):
                gh = self.closed_pin()
                gh.comments = {"77": comments}
                gh.comparisons = {"8" * 40: "ahead"}
                if comments:
                    gh.other_branches = {"release/pin-agent-bbbbbbbb": (PREVIOUS_HEAD, manifest(revision="8" * 40))}
                sleeps: list[float] = []
                with self.assertRaisesRegex(mod.HandoffError, "CLOSED"):
                    mod.watch_pin_pr(mod.GitHub(REPO, gh, sleep=sleeps.append), manifest(), PR_URL)
                self.assertEqual(sleeps, [mod.WAIT_SECONDS] * (mod.SUPERSEDER_POLLS - 1))

    def test_phase_arguments_are_checked_before_touching_github(self):
        for extra in (["--phase", "watch"], ["--phase", "watch", "--pr-url", PR_URL, "--dry-run"],
                      ["--phase", "watch", "--pr-url", "https://github.com/other/repo/pull/77"],
                      ["--phase", "open", "--pr-url", PR_URL]):
            with self.subTest(extra=extra):
                gh = FakeGh(main_manifest=None)
                code, _, err = run_main(gh, extra=extra)
                self.assertEqual(code, 1)
                self.assertIn("::error::", err)
                self.assertEqual(gh.calls, [])


class PinPrTests(unittest.TestCase):
    def test_no_op_when_main_already_pins_identical_content(self) -> None:
        gh = FakeGh(main_manifest=manifest())
        code, result, _ = run_main(gh)
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "already-pinned")
        self.assertEqual(gh.writes(), [])
        self.assertFalse(any(args[:2] == ["pr", "merge"] for args, _ in gh.calls))

    def test_creates_branch_file_pr_and_arms_auto_merge(self) -> None:
        gh = FakeGh(main_manifest=manifest(digest=OLD_DIGEST, revision=OTHER_SHA, immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"))
        code, result, _ = run_main(gh)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"status": "pr-created", "pr_url": PR_URL, "auto_merge": "auto-merge enabled", "merge": "merged"})

        writes = gh.writes()
        self.assertEqual([w[:4] if w[0] == "api" else w[:2] for w in writes], [
            ["api", f"repos/{REPO}/git/refs", "-X", "POST"],
            ["api", f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}", "-X", "PUT"],
            ["pr", "create"],
            ["pr", "merge"],
        ])

        create_body = json.loads(next(text for args, text in gh.calls if args[1] == f"repos/{REPO}/git/refs"))
        self.assertEqual(create_body, {"ref": f"refs/heads/{BRANCH}", "sha": MAIN_SHA})

        put_body = json.loads(next(text for args, text in gh.calls if args[3] == "PUT"))
        self.assertEqual(put_body["branch"], BRANCH)
        self.assertEqual(put_body["sha"], "blob" + "0" * 36)
        self.assertEqual(base64.b64decode(put_body["content"]).decode("utf-8"), mod.canonical_json(manifest()))
        self.assertTrue(put_body["message"].startswith(f"release: pin Agent {SHA[:8]} ({'1' * 12})\n"))

        pr_create, body = next((args, text) for args, text in gh.calls if args[:2] == ["pr", "create"])
        self.assertEqual(pr_create[pr_create.index("--title") + 1], f"release: pin Agent {SHA[:8]}")
        self.assertEqual(pr_create[pr_create.index("--head") + 1], BRANCH)
        self.assertEqual(pr_create[pr_create.index("-R") + 1], REPO)
        for needle in (SHA, DIGEST, f"{mod.AGENT_REPOSITORY}@{DIGEST}", RUN_URL):
            self.assertIn(needle, body)

        merge = next(args for args, _ in gh.calls if args[:2] == ["pr", "merge"])
        self.assertEqual(merge, ["pr", "merge", "--auto", "--squash", "-R", REPO, "77"])

    def test_creates_file_when_fleet_has_no_manifest_yet(self) -> None:
        gh = FakeGh(main_manifest=None)
        code, result, _ = run_main(gh)
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "pr-created")
        put_body = json.loads(next(text for args, text in gh.calls if args[3] == "PUT"))
        self.assertNotIn("sha", put_body)

    def test_reuses_existing_branch_and_open_pr_with_matching_content(self) -> None:
        gh = FakeGh(
            main_manifest=manifest(revision=OTHER_SHA, digest=OLD_DIGEST, immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"),
            branch_present=True,
            branch_manifest=manifest(),
            open_pr={"url": PR_URL, "number": 77, "headRefOid": BRANCH_SHA},
        )
        code, result, _ = run_main(gh)
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "pr-existing")
        self.assertEqual(result["pr_url"], PR_URL)
        self.assertEqual([w[:2] for w in gh.writes()], [["pr", "merge"]])

    def test_reuses_existing_branch_without_pr_and_opens_one(self) -> None:
        gh = FakeGh(main_manifest=None, branch_present=True, branch_manifest=manifest())
        code, result, _ = run_main(gh)
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "pr-created")
        self.assertEqual([w[:2] for w in gh.writes()], [["pr", "create"], ["pr", "merge"]])

    def test_fails_closed_when_branch_exists_with_different_content(self) -> None:
        gh = FakeGh(
            main_manifest=None,
            branch_present=True,
            branch_manifest=manifest(digest=OLD_DIGEST, immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"),
            open_pr={"url": PR_URL, "number": 77, "headRefOid": BRANCH_SHA},
        )
        code, _, err = run_main(gh)
        self.assertEqual(code, 1)
        self.assertIn(BRANCH, err)
        self.assertIn("differs", err)
        self.assertEqual(gh.writes(), [])

    def test_fails_closed_when_branch_exists_without_the_file(self) -> None:
        gh = FakeGh(main_manifest=None, branch_present=True, branch_manifest=None)
        code, _, _ = run_main(gh)
        self.assertEqual(code, 1)
        self.assertEqual(gh.writes(), [])

    def test_fails_closed_on_several_open_prs(self) -> None:
        gh = FakeGh(main_manifest=None, branch_present=True, branch_manifest=manifest())
        gh.open_pr = None

        def pr_list_twice(args: list[str], input_text: str | None = None) -> str:
            if args[:2] == ["pr", "list"]:
                gh.calls.append((list(args), input_text))
                return json.dumps([{"url": PR_URL, "number": 77}, {"url": PR_URL + "8", "number": 778}])
            return FakeGh.__call__(gh, args, input_text)

        code, _, err = run_main(pr_list_twice)  # type: ignore[arg-type]
        self.assertEqual(code, 1)
        self.assertIn("several open PRs", err)
        self.assertEqual(gh.writes(), [])

    def test_auto_merge_is_not_re_armed_or_applied_to_merged_prs(self) -> None:
        for view, expected in (
            ({"state": "OPEN", "autoMergeRequest": {"enabledAt": "now"}}, "auto-merge already enabled"),
            ({"state": "MERGED", "autoMergeRequest": None}, "already merged"),
        ):
            with self.subTest(expected):
                gh = FakeGh(main_manifest=None, branch_present=True, branch_manifest=manifest(), open_pr={"url": PR_URL, "number": 77}, pr_view=view)
                code, result, _ = run_main(gh)
                self.assertEqual(code, 0)
                self.assertEqual(result["auto_merge"], expected)
                self.assertEqual(result["merge"], "merged")
                self.assertEqual(gh.writes(), [])

    def test_dry_run_reads_everything_and_writes_nothing(self) -> None:
        cases = {
            "fresh": FakeGh(main_manifest=None),
            "branch-without-pr": FakeGh(main_manifest=None, branch_present=True, branch_manifest=manifest()),
            "branch-with-pr": FakeGh(main_manifest=None, branch_present=True, branch_manifest=manifest(), open_pr={"url": PR_URL, "number": 77}),
        }
        for label, gh in cases.items():
            with self.subTest(label):
                code, result, err = run_main(gh, dry_run=True)
                self.assertEqual(code, 0)
                self.assertTrue(result.get("dry_run"))
                self.assertIn("[dry-run]", err)
                self.assertEqual(gh.writes(), [])
                self.assertTrue(any(args[0] == "api" for args, _ in gh.calls))
        self.assertIn(mod.canonical_json(manifest()), run_main(cases["fresh"], dry_run=True)[2])

    def test_dry_run_still_fails_closed_on_divergent_branch(self) -> None:
        gh = FakeGh(main_manifest=None, branch_present=True, branch_manifest=manifest(digest=OLD_DIGEST, immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"))
        code, _, _ = run_main(gh, dry_run=True)
        self.assertEqual(code, 1)
        self.assertEqual(gh.writes(), [])

    def test_gh_failures_other_than_404_propagate_as_errors(self) -> None:
        def broken(args: list[str], input_text: str | None = None) -> str:
            raise mod.GhError(args, 1, "", "HTTP 500: boom")

        code, _, err = run_main(broken)  # type: ignore[arg-type]
        self.assertEqual(code, 1)
        self.assertIn("500", err)


class StrictMainReconciliationTests(unittest.TestCase):
    def test_behind_pr_waits_for_async_update_then_reconciles_a_later_main_advance(self) -> None:
        calls: list[tuple[list[str], str | None]] = []
        sleeps: list[float] = []
        statuses = iter([
            {"url": PR_URL, "number": 77, "state": "OPEN", "headRefOid": BRANCH_SHA, "mergeStateStatus": "BEHIND", "autoMergeRequest": {"enabledAt": "now"}},
            # update-branch is asynchronous: the old head can remain BEHIND briefly.
            {"url": PR_URL, "number": 77, "state": "OPEN", "headRefOid": BRANCH_SHA, "mergeStateStatus": "BEHIND", "autoMergeRequest": {"enabledAt": "now"}},
            # A concurrent main advance leaves the refreshed head behind again.
            {"url": PR_URL, "number": 77, "state": "OPEN", "headRefOid": "e" * 40, "mergeStateStatus": "BEHIND", "autoMergeRequest": {"enabledAt": "now"}},
            {"url": PR_URL, "number": 77, "state": "MERGED", "headRefOid": "f" * 40, "mergeStateStatus": "CLEAN", "autoMergeRequest": {"enabledAt": "now"}},
        ])

        def gh(args: list[str], input_text: str | None = None) -> str:
            calls.append((args, input_text))
            if args[:2] == ["pr", "view"]:
                return json.dumps(next(statuses))
            if args[:2] == ["api", f"repos/{REPO}/pulls/77/update-branch"]:
                self.assertEqual(args[3], "PUT")
                return json.dumps({"message": "Updating pull request branch."})
            if args[:2] == ["api", f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={'e' * 40}"] or args[:2] == ["api", f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={'f' * 40}"]:
                return json.dumps(contents_payload(mod.canonical_json(manifest()).encode("utf-8")))
            raise AssertionError(args)

        github = mod.GitHub(REPO, gh, sleep=sleeps.append)
        outcome = mod.reconcile_and_wait(github, PR_URL, expected_content=mod.canonical_json(manifest()).encode("utf-8"))

        self.assertEqual(outcome, "merged")
        updates = [(args, json.loads(body or "{}")) for args, body in calls if args[:2] == ["api", f"repos/{REPO}/pulls/77/update-branch"]]
        self.assertEqual([body for _, body in updates], [{"expected_head_sha": BRANCH_SHA}, {"expected_head_sha": "e" * 40}])
        self.assertEqual(sleeps, [mod.WAIT_SECONDS, mod.WAIT_SECONDS, mod.WAIT_SECONDS])

    def test_merged_pr_must_still_contain_the_exact_expected_pin(self) -> None:
        def gh(args: list[str], input_text: str | None = None) -> str:
            if args[:2] == ["pr", "view"]:
                return json.dumps({"url": PR_URL, "number": 77, "state": "MERGED", "headRefOid": BRANCH_SHA, "mergeStateStatus": "CLEAN"})
            if args[:2] == ["api", f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={BRANCH_SHA}"]:
                return json.dumps(contents_payload(b"wrong manifest\n"))
            raise AssertionError(args)

        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        with self.assertRaisesRegex(mod.HandoffError, "expected pin content"):
            mod.reconcile_and_wait(github, PR_URL, expected_content=mod.canonical_json(manifest()).encode("utf-8"))

    def _slow_gh(self, *, auto_merge: Any, head_content: bytes, final_state: str = "OPEN",
                 queued: bool = False) -> tuple[Any, list[int]]:
        """gh fake whose PR stays OPEN/BLOCKED (checks still running) for the whole wait budget."""
        views = [0]

        def gh(args: list[str], input_text: str | None = None) -> str:
            if is_queue_read(args):
                return queue_payload(queued)
            if args[:2] == ["pr", "view"]:
                views[0] += 1
                state = final_state if views[0] > mod.WAIT_ATTEMPTS else "OPEN"
                return json.dumps({
                    "url": PR_URL, "number": 77, "state": state, "headRefOid": BRANCH_SHA,
                    "mergeStateStatus": "BLOCKED", "autoMergeRequest": auto_merge,
                })
            if args[:2] == ["api", f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={BRANCH_SHA}"]:
                return json.dumps(contents_payload(head_content))
            raise AssertionError(args)

        return gh, views

    def test_slow_checks_with_auto_merge_armed_succeed_with_a_notice(self) -> None:
        # fc9954cf / fe43b3d / e7174eb: the pin PR merged minutes after the 720s
        # wait; the handoff must not go red just because Fleet CI was slow.
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, views = self._slow_gh(auto_merge={"enabledAt": "now"}, head_content=expected)
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        import contextlib
        import io

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            outcome = mod.reconcile_and_wait(github, PR_URL, expected_content=expected)

        self.assertTrue(outcome.startswith("auto-merge armed"), outcome)
        self.assertIn("::notice::", err.getvalue())
        self.assertIn("PR 77", err.getvalue())
        self.assertEqual(views[0], mod.WAIT_ATTEMPTS + 1)

    def test_pr_that_merges_right_at_the_deadline_is_reported_merged(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, _ = self._slow_gh(auto_merge={"enabledAt": "now"}, head_content=expected, final_state="MERGED")
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        self.assertEqual(mod.reconcile_and_wait(github, PR_URL, expected_content=expected), "merged")

    def test_timeout_without_auto_merge_armed_still_fails(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, _ = self._slow_gh(auto_merge=None, head_content=expected)
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        with self.assertRaisesRegex(mod.HandoffError, "did not merge within 720 seconds.*auto-merge is not armed"):
            mod.reconcile_and_wait(github, PR_URL, expected_content=expected)

    def test_timeout_with_wrong_pin_content_still_fails(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, _ = self._slow_gh(auto_merge={"enabledAt": "now"}, head_content=b"wrong manifest\n")
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        with self.assertRaisesRegex(mod.HandoffError, "did not merge within 720 seconds.*expected pin content"):
            mod.reconcile_and_wait(github, PR_URL, expected_content=expected)

    def test_timeout_on_a_closed_pr_still_fails(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, _ = self._slow_gh(auto_merge={"enabledAt": "now"}, head_content=expected, final_state="CLOSED")
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        with self.assertRaisesRegex(mod.HandoffError, "CLOSED"):
            mod.reconcile_and_wait(github, PR_URL, expected_content=expected)

    def _clean_gh(self, *, merge_applies: bool, head_content: bytes, clean_from: int = 1,
                  queued: bool = False) -> tuple[Any, list[list[str]], list[int]]:
        """gh fake for switchroom#560: the PR is CLEAN and armed, but GitHub's auto-merge never fires."""
        merges: list[list[str]] = []
        views = [0]
        merged = [False]

        def gh(args: list[str], input_text: str | None = None) -> str:
            if is_queue_read(args):
                return queue_payload(queued)
            if args[:2] == ["pr", "view"]:
                views[0] += 1
                return json.dumps({
                    "url": PR_URL, "number": 77, "state": "MERGED" if merged[0] else "OPEN", "headRefOid": BRANCH_SHA,
                    "mergeStateStatus": "CLEAN" if views[0] >= clean_from else "BLOCKED",
                    "autoMergeRequest": {"enabledAt": "now"},
                })
            if args[:2] == ["pr", "merge"]:
                merges.append(list(args))
                if not merge_applies:
                    raise mod.GhError(args, 1, "", "GraphQL: Pull request is not mergeable")
                merged[0] = True
                return ""
            if args[:2] == ["api", f"repos/{REPO}/contents/{mod.FLEET_MANIFEST_PATH}?ref={BRANCH_SHA}"]:
                return json.dumps(contents_payload(head_content))
            raise AssertionError(args)

        return gh, merges, views

    def test_clean_armed_pr_that_auto_merge_misses_is_merged_directly(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, merges, views = self._clean_gh(merge_applies=True, head_content=expected)
        sleeps: list[float] = []
        github = mod.GitHub(REPO, gh, sleep=sleeps.append)
        self.assertEqual(mod.reconcile_and_wait(github, PR_URL, expected_content=expected), "merged")
        self.assertEqual(merges, [["pr", "merge", "--squash", "--match-head-commit", BRANCH_SHA, "-R", REPO, "77"]])
        # Auto-merge gets CLEAN_POLLS_BEFORE_MERGE polls to fire on its own first.
        self.assertEqual(views[0], mod.CLEAN_POLLS_BEFORE_MERGE + 1)
        self.assertEqual(len(sleeps), mod.CLEAN_POLLS_BEFORE_MERGE)

    def test_clean_streak_restarts_when_the_pr_leaves_clean(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, merges, views = self._clean_gh(merge_applies=True, head_content=expected, clean_from=3)
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        self.assertEqual(mod.reconcile_and_wait(github, PR_URL, expected_content=expected), "merged")
        self.assertEqual(len(merges), 1)
        self.assertEqual(views[0], 2 + mod.CLEAN_POLLS_BEFORE_MERGE + 1)

    def test_failed_direct_merge_is_not_replayed_and_fails_the_run(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, merges, _ = self._clean_gh(merge_applies=False, head_content=expected)
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        with self.assertRaisesRegex(mod.HandoffError, "CLEAN with auto-merge armed but GitHub did not merge it"):
            mod.reconcile_and_wait(github, PR_URL, expected_content=expected)
        self.assertEqual(len(merges), 1)

    def test_clean_head_without_the_expected_pin_is_never_merged(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, merges, _ = self._clean_gh(merge_applies=True, head_content=b"wrong manifest\n")
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        with self.assertRaisesRegex(mod.HandoffError, "expected pin content"):
            mod.reconcile_and_wait(github, PR_URL, expected_content=expected)
        self.assertEqual(merges, [])

    def test_pr_that_turns_clean_at_the_deadline_is_merged_once_by_settle(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, merges, _ = self._clean_gh(merge_applies=True, head_content=expected, clean_from=mod.WAIT_ATTEMPTS + 1)
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        self.assertEqual(mod.reconcile_and_wait(github, PR_URL, expected_content=expected), "merged")
        self.assertEqual(len(merges), 1)

    def test_queued_pr_with_auto_merge_request_cleared_is_still_armed(self) -> None:
        # Under a merge queue GitHub can clear autoMergeRequest once it takes the PR.
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, _ = self._slow_gh(auto_merge=None, head_content=expected, queued=True)
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        import contextlib
        import io

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            outcome = mod.reconcile_and_wait(github, PR_URL, expected_content=expected)
        self.assertTrue(outcome.startswith("auto-merge armed"), outcome)
        self.assertIn("in the merge queue", err.getvalue())

    def test_clean_pr_already_in_the_merge_queue_is_left_to_the_queue(self) -> None:
        expected = mod.canonical_json(manifest()).encode("utf-8")
        gh, merges, _ = self._clean_gh(merge_applies=True, head_content=expected, queued=True)
        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        import contextlib
        import io

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            outcome = mod.reconcile_and_wait(github, PR_URL, expected_content=expected)
        self.assertEqual(merges, [])
        self.assertTrue(outcome.startswith("auto-merge armed"), outcome)
        self.assertIn("already in the merge queue", err.getvalue())

    def test_queue_read_is_one_graphql_query_for_this_pr(self) -> None:
        seen: list[list[str]] = []

        def gh(args: list[str], input_text: str | None = None) -> str:
            seen.append(list(args))
            return queue_payload(True)

        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        self.assertTrue(github.in_merge_queue(77))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][:3], ["api", "graphql", "-f"])
        self.assertIn('repository(owner:"switchroom",name:"switchroom")', seen[0][3])
        self.assertIn("pullRequest(number:77)", seen[0][3])

    def test_wait_budget_is_twelve_minutes(self) -> None:
        self.assertEqual(mod.WAIT_ATTEMPTS * mod.WAIT_SECONDS, 12 * 60)

    def test_ambiguous_branch_creation_is_reconciled_only_at_expected_base(self) -> None:
        calls: list[list[str]] = []

        def gh(args: list[str], input_text: str | None = None) -> str:
            calls.append(args)
            if args[:2] == ["api", f"repos/{REPO}/git/refs"]:
                raise mod.GhError(args, 1, "", "network timeout")
            if args[:2] == ["api", f"repos/{REPO}/git/ref/heads/{BRANCH}"]:
                return json.dumps({"object": {"sha": MAIN_SHA}})
            raise AssertionError(args)

        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        github.create_branch_reconciled(BRANCH, MAIN_SHA)
        self.assertEqual(calls[-1], ["api", f"repos/{REPO}/git/ref/heads/{BRANCH}", "-X", "GET"])

    def test_ambiguous_pr_creation_reuses_only_the_matching_open_branch_pr(self) -> None:
        def gh(args: list[str], input_text: str | None = None) -> str:
            if args[:2] == ["pr", "create"]:
                raise mod.GhError(args, 1, "", "network timeout")
            if args[:2] == ["pr", "list"]:
                return json.dumps([{"url": PR_URL, "number": 77, "headRefOid": BRANCH_SHA}])
            raise AssertionError(args)

        github = mod.GitHub(REPO, gh, sleep=lambda _: None)
        self.assertEqual(github.create_pr_reconciled(BRANCH, "title", "body"), PR_URL)

    def test_transient_idempotent_read_retries_but_fails_closed_after_bound(self) -> None:
        for failure in ("HTTP 429: rate limited", "HTTP 503: unavailable"):
            with self.subTest(failure=failure):
                attempts = 0

                def gh(args: list[str], input_text: str | None = None) -> str:
                    nonlocal attempts
                    attempts += 1
                    raise mod.GhError(args, 1, "", failure)

                github = mod.GitHub(REPO, gh, sleep=lambda _: None)
                with self.assertRaisesRegex(mod.GhError, failure.split()[1]):
                    github.head()
                self.assertEqual(attempts, mod.READ_RETRY_ATTEMPTS)


OLD_COMMIT = "9" * 40
UPSTREAM_PATH = "plugins/disk-cleanup/UPSTREAM.json"


def upstream_record(repository: str = "https://github.com/switchroom/hermes-agent.git") -> bytes:
    # Deliberately not sorted: the rewrite must be textual and keep the bytes otherwise identical.
    return (
        f'{{\n  "commit": "{OLD_COMMIT}",\n  "path": "plugins/disk-cleanup",\n  "repository": "{repository}",\n'
        f'  "tree": "{"7" * 40}"\n}}\n'
    ).encode()


class ProvenanceTests(unittest.TestCase):
    def pr_create_index(self, gh: FakeGh) -> int:
        return next(i for i, (args, _) in enumerate(gh.calls) if args[:2] == ["pr", "create"])

    def upstream_put_index(self, gh: FakeGh) -> int:
        return next(i for i, (args, _) in enumerate(gh.calls)
                    if args[0] == "api" and args[1] == f"repos/{REPO}/contents/{UPSTREAM_PATH}" and args[3] == "PUT")

    def test_unchanged_vendored_tree_moves_commit_in_the_same_branch_before_the_pr(self) -> None:
        gh = FakeGh(main_manifest=manifest(revision=OTHER_SHA, digest=OLD_DIGEST,
                                           immutable_ref=f"{mod.AGENT_REPOSITORY}@{OLD_DIGEST}"),
                    upstream={UPSTREAM_PATH: upstream_record()}, agent_dirs={"disk-cleanup": "7" * 40})
        code, _, err = run_main(gh)
        self.assertEqual(code, 0, err)
        expected = upstream_record().replace(OLD_COMMIT.encode(), SHA.encode())
        self.assertEqual(gh.branch_upstream[UPSTREAM_PATH], expected)
        self.assertLess(self.upstream_put_index(gh), self.pr_create_index(gh))

    def test_changed_vendored_tree_is_left_for_a_human_re_port(self) -> None:
        gh = FakeGh(main_manifest=None, upstream={UPSTREAM_PATH: upstream_record()},
                    agent_dirs={"disk-cleanup": "6" * 40})
        code, _, err = run_main(gh)
        self.assertEqual(code, 0, err)
        self.assertEqual(gh.branch_upstream, {})
        self.assertIn("leaving provenance for a human re-port", err)

    def test_malformed_provenance_still_opens_the_pin_pr(self) -> None:
        gh = FakeGh(main_manifest=None, upstream={UPSTREAM_PATH: b"not json"}, agent_dirs={"disk-cleanup": "7" * 40})
        code, result, err = run_main(gh)
        self.assertEqual(code, 0, err)
        self.assertIn("provenance not moved", err)
        self.assertEqual(result["status"], "pr-created")

    def test_odd_api_payload_still_opens_the_pin_pr(self) -> None:
        gh = FakeGh(main_manifest=None, upstream={UPSTREAM_PATH: b'{"repository": "https://github.com/switchroom/hermes-agent.git", "commit": 5}'},
                    agent_dirs={"disk-cleanup": "7" * 40})
        code, result, err = run_main(gh)
        self.assertEqual(code, 0, err)
        self.assertEqual(result["status"], "pr-created")

    def test_records_for_other_repositories_are_ignored(self) -> None:
        gh = FakeGh(main_manifest=None,
                    upstream={UPSTREAM_PATH: upstream_record("https://github.com/NousResearch/hermes-official-plugins.git")})
        code, _, err = run_main(gh)
        self.assertEqual(code, 0, err)
        self.assertEqual(gh.branch_upstream, {})

    def test_dry_run_reports_but_does_not_write_provenance(self) -> None:
        gh = FakeGh(main_manifest=None, upstream={UPSTREAM_PATH: upstream_record()}, agent_dirs={"disk-cleanup": "7" * 40})
        code, _, err = run_main(gh, dry_run=True)
        self.assertEqual(code, 0, err)
        self.assertEqual(gh.writes(), [])
        self.assertIn(f"would move {UPSTREAM_PATH}", err)


if __name__ == "__main__":
    unittest.main()
