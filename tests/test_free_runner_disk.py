"""The Fleet image bake frees runner disk in the background and waits for it before the build.

Runs scripts/free-runner-disk.sh against temporary directories only (no sudo, nothing outside
the test's own directory is deleted), and checks the workflow starts it first and waits for it
before the first image build of each bake job.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/free-runner-disk.sh"
WORKFLOW = ROOT / ".github/workflows/fleet-image.yml"
RUNNER_PATHS = ["/usr/share/dotnet", "/usr/local/lib/android", "/opt/ghc", "/usr/local/.ghcup",
                "/opt/hostedtoolcache/CodeQL"]


class FreeRunnerDiskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"

    def run_script(self, *args: str, sudo: str = "") -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, FREE_RUNNER_DISK_SUDO=sudo)
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True,
                              check=False, timeout=60)

    def victim(self, name: str) -> Path:
        path = self.root / name
        (path / "nested").mkdir(parents=True)
        (path / "nested/file").write_text("x", encoding="utf-8")
        return path

    def stub(self, name: str, body: str) -> str:
        path = self.root / name
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    def test_start_returns_at_once_and_wait_reports_the_finished_deletion(self) -> None:
        first, second = self.victim("a"), self.victim("b")
        keep = self.victim("keep")
        # The privilege prefix holds the deletion back until released, as a multi-GB delete would:
        # `start` can only return here if it does not wait for the deletion.
        release = self.root / "release"
        held = self.stub("held", f'while [ ! -e {release} ]; do sleep 0.1; done\nexec "$@"\n')
        started = self.run_script("start", str(self.state), str(first), str(second), str(self.root / "absent"),
                                  sudo=held)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn("Filesystem", started.stdout)  # df before, kept as the record
        self.assertTrue(first.exists(), "the deletion is still held back")
        self.assertFalse((self.state / "status").exists())
        self.assertTrue((self.state / "pid").read_text(encoding="utf-8").strip().isdigit())
        release.touch()
        waited = self.run_script("wait", str(self.state), "30")
        self.assertEqual(waited.returncode, 0, waited.stdout + waited.stderr)
        self.assertIn("Filesystem", waited.stdout)  # df after
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.assertTrue(keep.exists())
        self.assertEqual((self.state / "status").read_text(encoding="utf-8"), "0\n")

    def test_failed_deletion_fails_the_wait_and_shows_its_log(self) -> None:
        failing = self.stub("failing", 'echo "cannot remove: permission denied" >&2\nexit 7\n')
        started = self.run_script("start", str(self.state), str(self.victim("a")), sudo=failing)
        self.assertEqual(started.returncode, 0, started.stderr)
        waited = self.run_script("wait", str(self.state), "30")
        self.assertEqual(waited.returncode, 1, waited.stdout + waited.stderr)
        self.assertIn("permission denied", waited.stdout)
        self.assertIn("exited 7", waited.stderr)

    def test_wait_times_out_fail_closed(self) -> None:
        hung = self.stub("hung", "sleep 20\n")
        victim = self.victim("a")
        self.assertEqual(self.run_script("start", str(self.state), str(victim), sudo=hung).returncode, 0)
        pid = int((self.state / "pid").read_text(encoding="utf-8"))
        self.addCleanup(lambda: subprocess.run(["pkill", "-s", str(pid)], check=False))
        waited = self.run_script("wait", str(self.state), "1")
        self.assertEqual(waited.returncode, 1, waited.stdout + waited.stderr)
        self.assertIn("not freed within 1s", waited.stderr)
        self.assertTrue(victim.exists())

    def test_wait_without_start_and_second_start_fail_closed(self) -> None:
        waited = self.run_script("wait", str(self.state))
        self.assertEqual(waited.returncode, 1)
        self.assertIn("was start run?", waited.stderr)
        victim = self.victim("a")
        self.assertEqual(self.run_script("start", str(self.state), str(victim)).returncode, 0)
        self.assertEqual(self.run_script("wait", str(self.state), "30").returncode, 0)
        again = self.run_script("start", str(self.state), str(self.victim("b")))
        self.assertEqual(again.returncode, 1)
        self.assertIn("refusing to start a second deletion", again.stderr)
        self.assertTrue((self.root / "b").exists())

    def test_refuses_paths_that_are_not_absolute_and_below_the_root(self) -> None:
        victim = self.victim("a")
        for bad in ("/", "//", "relative/dir", "", ".", f"{victim}/../a", f"{self.root}/./a", "/.."):
            with self.subTest(path=bad):
                result = self.run_script("start", str(self.state), str(victim), bad)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(self.state.exists(), "nothing may start when one path is refused")
                self.assertTrue(victim.exists())
        for args in ((), ("start",), ("start", str(self.state)), ("wait",), ("purge", str(self.state)),
                     ("start", "relative-state", str(victim)), ("wait", str(self.state), "soon"),
                     ("wait", str(self.state), "1", "2")):
            with self.subTest(args=args):
                self.assertEqual(self.run_script(*args).returncode, 2)
        self.assertTrue(victim.exists())


class FreeRunnerDiskWorkflowTests(unittest.TestCase):
    def test_both_bake_jobs_free_disk_in_the_background_and_wait_before_the_build(self) -> None:
        import yaml
        jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
        for name in ("preflight_bake", "publish"):
            with self.subTest(job=name):
                steps = jobs[name]["steps"]
                runs = [step.get("run", "") for step in steps]
                starts = [i for i, run in enumerate(runs) if "free-runner-disk.sh start" in run]
                waits = [i for i, run in enumerate(runs) if "free-runner-disk.sh wait" in run]
                builds = [i for i, step in enumerate(steps)
                          if step.get("uses", "").startswith("docker/build-push-action@")]
                self.assertEqual((len(starts), len(waits)), (1, 1))
                self.assertTrue(builds)
                # Started straight after checkout, so every install and pull overlaps it.
                self.assertEqual(starts[0], 1)
                self.assertTrue(steps[0]["uses"].startswith("actions/checkout@"))
                # Finished before any image build: the wait is the step right before the first one.
                self.assertEqual(waits[0], builds[0] - 1)
                pull = next(i for i, step in enumerate(steps)
                            if step.get("name", "").startswith("Pull exact Agent parent"))
                self.assertLess(pull, waits[0])
                for path in RUNNER_PATHS:
                    self.assertIn(f" {path}", runs[starts[0]])
                state = '"$RUNNER_TEMP/free-disk"'
                self.assertIn(f"free-runner-disk.sh start {state}", runs[starts[0]])
                self.assertIn(f"free-runner-disk.sh wait {state}", runs[waits[0]])
                for step in (steps[starts[0]], steps[waits[0]]):
                    self.assertNotIn("continue-on-error", step)
                    self.assertNotIn("if", step)
                # No blocking delete is left in the job.
                self.assertFalse(any("sudo rm -rf" in run for run in runs))


if __name__ == "__main__":
    unittest.main()
