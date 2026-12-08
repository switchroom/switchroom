"""What is left of PR acceptance once native Done is Linear Done (F28, 23 Nov 2026).

PR checks no longer gate a closeout. The plugin still reads a PR through ``gh api`` for the
closing note's state line (GitHub Actions runs and jobs only, never check runs), and the store still recognises the closeouts an older build left
waiting on PR acceptance, so they can be closed out again as Done.
"""
from __future__ import annotations

import subprocess
import unittest
from unittest.mock import patch

from linear_fake_api import load_plugin

load_plugin()
from hermes_fleet_linear_plugin import acceptance, bridge  # noqa: E402

REPO = "acme/app"
URL = f"https://github.com/{REPO}/pull/7"
SHA = "a" * 40


class GhApiTests(unittest.TestCase):
    def run_with(self, stderr="", returncode=1, stdout="{}"):
        def fake(command, **kwargs):
            self.assertEqual(command[:2], ["gh", "api"])
            if returncode:
                raise subprocess.CalledProcessError(returncode, command, output="", stderr=stderr)
            return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")
        with patch.object(acceptance.subprocess, "run", side_effect=fake):
            return acceptance.gh_api("repos/acme/app/pulls/7?x=1")

    def test_permission_refusal_is_denied_without_stderr(self):
        with self.assertRaises(acceptance.Denied) as caught:
            self.run_with("gh: Resource not accessible by personal access token (HTTP 403) token=ghp_SECRET")
        self.assertEqual(caught.exception.status, "403")
        self.assertNotIn("SECRET", str(caught.exception))
        self.assertIn("repos/acme/app/pulls/7", str(caught.exception))

    def test_rate_limit_is_unavailable_not_denied(self):
        with self.assertRaises(acceptance.Unavailable):
            self.run_with("gh: API rate limit exceeded for user (HTTP 403)")

    def test_reply_is_parsed(self):
        self.assertEqual(self.run_with(returncode=0, stdout='{"state": "open"}'), {"state": "open"})


class FakeGitHub:
    """GitHub Actions reads only: the PR, its exact-head runs and their jobs, and the base's required checks.

    ``runs`` are workflow runs; each may carry ``jobs``. ``rules`` and ``classic`` answer the branch
    rules and classic protection reads (None: 404). Any check-runs read fails the test.
    """

    def __init__(self, *, state="open", merged=False, runs=None, refuse=(), rules=None, classic=None):
        self.pr = {"state": state, "merged": merged, "head": {"sha": SHA}, "base": {"ref": "main"}}
        self.runs = runs if runs is not None else [{"status": "completed", "conclusion": "success"}]
        self.rules, self.classic = rules, classic
        self.refuse = set(refuse)
        self.calls = []

    def __call__(self, endpoint, *, paginate=False):
        self.calls.append(endpoint)
        if "check-runs" in endpoint or "check-suites" in endpoint or "/status" in endpoint:
            raise AssertionError(f"not an Actions read: {endpoint}")
        for prefix in self.refuse:
            if endpoint.startswith(prefix):
                raise acceptance.Denied(f"HTTP 403 on {prefix}", "403")
        runs = [dict({k: v for k, v in run.items() if k != "jobs"}, id=index, head_sha=run.get("head_sha", SHA))
                for index, run in enumerate(self.runs, start=1)]
        if endpoint == f"repos/{REPO}/pulls/7":
            return self.pr
        if endpoint == f"repos/{REPO}/actions/runs?head_sha={SHA}&per_page=100":
            return {"total_count": len(runs), "workflow_runs": runs}
        for index, run in enumerate(self.runs, start=1):
            if endpoint == f"repos/{REPO}/actions/runs/{index}/jobs?per_page=100":
                jobs = [{key: value for key, value in {"head_sha": SHA, "id": index * 100 + n, **job}.items()
                         if value is not DROP} for n, job in enumerate(run.get("jobs", []))]
                return {"total_count": len(jobs), "jobs": jobs}
        if endpoint == f"repos/{REPO}/rules/branches/main?per_page=100":
            if self.rules is None:
                raise acceptance.Denied("HTTP 404", "404")
            return [{"type": "required_status_checks", "parameters": {"required_status_checks": [
                {"context": name, "integration_id": app} for name, app in self.rules]}}]
        if endpoint == f"repos/{REPO}/branches/main/protection/required_status_checks":
            if self.classic is None:
                raise acceptance.Denied("HTTP 404", "404")
            return {"contexts": [name for name, _app in self.classic],
                    "checks": [{"context": name, "app_id": app} for name, app in self.classic]}
        raise AssertionError(endpoint)


DROP = object()  # a job field GitHub left out


def job(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion}


ACTIONS = bridge.ACTIONS_APP_ID


class PrStateTests(unittest.TestCase):
    def test_merged_closed_and_open_states(self):
        cases = (
            (FakeGitHub(state="closed", merged=True), "merged"),
            (FakeGitHub(state="closed", merged=False), "closed without merging"),
            (FakeGitHub(), "open, checks passed"),
            (FakeGitHub(runs=[{"status": "completed", "conclusion": "success"},
                              {"status": "completed", "conclusion": "failure"}]), "open, a check failed"),
            (FakeGitHub(runs=[{"status": "in_progress", "conclusion": None}]), "open, checks still running"),
            (FakeGitHub(runs=[]), "open, no checks reported"),
            (FakeGitHub(runs=[{"status": "completed", "conclusion": "success", "head_sha": "b" * 40}]),
             "open, no checks reported"),  # a run of another commit is not this head's
            (FakeGitHub(refuse=[f"repos/{REPO}/actions/"]), "open"),  # the Actions read alone is refused
        )
        for github, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(bridge.pr_state(URL, gh=github), expected)
                self.assertFalse([call for call in github.calls if "check-run" in call or "check-suite" in call])

    def test_required_checks_are_matched_to_actions_jobs_by_name(self):
        green = {"status": "completed", "conclusion": "success"}
        ci = dict(green, jobs=[job("source-checks"), job("history-root"), job("preflight", conclusion="skipped")])
        other = dict(green, conclusion="failure", jobs=[job("optional lint", conclusion="failure")])
        required = [("source-checks", ACTIONS), ("history-root", ACTIONS), ("preflight", ACTIONS)]
        cases = (
            # An unrequired red workflow does not fail a PR whose required jobs passed.
            (dict(runs=[ci, other], classic=required), "open, checks passed"),
            (dict(runs=[ci, other], rules=required), "open, checks passed"),
            (dict(runs=[ci], rules=[("source-checks", None)]), "open, checks passed"),  # any app: the job counts
            (dict(runs=[dict(ci, jobs=[job("source-checks", conclusion="failure"), job("history-root"),
                                       job("preflight")])], classic=required), "open, a check failed"),
            (dict(runs=[dict(ci, status="in_progress", jobs=[job("source-checks", "in_progress", None),
                                                             job("history-root"), job("preflight")])],
                  classic=required), "open, checks still running"),
            # Not started yet while the run still goes; never started once every run has finished.
            (dict(runs=[dict(ci, status="queued", jobs=[job("history-root"), job("preflight")])], classic=required),
             "open, checks still running"),
            (dict(runs=[dict(ci, jobs=[job("history-root"), job("preflight")])], classic=required),
             "open, a required check did not run"),
            # A required context from another app is not something Actions jobs can confirm.
            (dict(runs=[ci], classic=[*required, ("external scan", 99)]),
             "open, a required check is outside github actions"),
            (dict(runs=[ci], rules=[("source-checks", 99)]), "open, a required check is outside github actions"),
            # Required checks unknown (both reads refused): every run on the head counts.
            (dict(runs=[ci, other]), "open, a check failed"),
        )
        for kwargs, expected in cases:
            with self.subTest(expected=expected, kwargs=str(kwargs)[:120]):
                github = FakeGitHub(**kwargs)
                self.assertEqual(bridge.pr_state(URL, gh=github), expected)
                self.assertFalse([call for call in github.calls if "check-run" in call or "check-suite" in call])

    def test_an_incomplete_or_refused_actions_read_reports_only_open(self):
        many = [{"status": "completed", "conclusion": "success"}] * 100
        self.assertEqual(bridge.pr_state(URL, gh=FakeGitHub(runs=many)), "open")
        refused_jobs = FakeGitHub(runs=[{"status": "completed", "conclusion": "success", "jobs": [job("ci")]}],
                                  classic=[("ci", ACTIONS)], refuse=[f"repos/{REPO}/actions/runs/1/jobs"])
        self.assertEqual(bridge.pr_state(URL, gh=refused_jobs), "open")
        # A malformed job reply reports only "open"; it never raises into the Done closeout.
        for bad in ({"id": None}, {"id": DROP}, {"id": "x"}, {"status": DROP}, {"conclusion": DROP}, {"name": DROP}):
            malformed = FakeGitHub(runs=[{"status": "completed", "conclusion": "success", "jobs": [dict(job("ci"), **bad)]}],
                                   classic=[("ci", ACTIONS)])
            self.assertEqual(bridge.pr_state(URL, gh=malformed), "open", bad)

    def test_an_unreadable_pr_or_a_non_pr_link_says_nothing(self):
        self.assertIsNone(bridge.pr_state(URL, gh=FakeGitHub(refuse=["repos/"])))
        self.assertIsNone(bridge.pr_state("https://example.test/findings", gh=FakeGitHub()))

    def test_the_closing_note_names_each_pr_once_with_its_state(self):
        with patch.object(bridge, "pr_state", side_effect=["merged", None]):
            lines = bridge._pr_lines([URL, "https://example.test/x", URL, "https://github.com/acme/app/pull/8"])
        self.assertEqual(lines, f"\n\nPull request: {URL} (merged)\nPull request: https://github.com/acme/app/pull/8")
        self.assertEqual(bridge._pr_lines(["https://example.test/x"]), "")

    def test_every_state_line_survives_the_captured_outcome_check(self):
        for said in ("open, a required check did not run", "open, a required check is outside github actions"):
            self.assertTrue(bridge._CAPTURED_TAIL.fullmatch(f"\n\nPull request: {URL} ({said})"), said)


if __name__ == "__main__":
    unittest.main()
