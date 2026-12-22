"""Registry push retry (scripts/push-image-with-retry.py), driven against a fake ``docker`` on PATH."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/push-image-with-retry.py"
EXTRACT = ROOT / "scripts/extract-pushed-image-digest.py"
WORKFLOW = ROOT / ".github/workflows/fleet-image.yml"
REF = "ghcr.io/example/fleet:fleet-stage-1-1"
DIGEST = "sha256:" + "b" * 64

# The fake docker plays one scripted outcome per call, in order, and records each call's argv.
FAKE_DOCKER = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys
    state = os.environ["FAKE_DOCKER_STATE"]
    with open(state, encoding="utf-8") as handle:
        data = json.load(handle)
    outcome = data["outcomes"][len(data["calls"])]
    data["calls"].append(sys.argv[1:])
    with open(state, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    sys.stdout.write(outcome["stdout"])
    sys.stdout.flush()
    sys.stderr.write(outcome.get("stderr", ""))
    raise SystemExit(outcome["status"])
""")

PROGRESS = "The push refers to repository [ghcr.io/example/fleet]\nlayer1: Pushed\n"
SUCCESS = {"status": 0, "stdout": PROGRESS + f"fleet-stage-1-1: digest: {DIGEST} size: 742\n"}
UNKNOWN_BLOB = {"status": 1, "stdout": PROGRESS, "stderr": "unknown blob\n"}


class PushImageWithRetryTests(unittest.TestCase):
    def run_push(self, *outcomes: dict, attempts: int = 3):
        with tempfile.TemporaryDirectory() as directory:
            bin_dir = Path(directory) / "bin"
            bin_dir.mkdir()
            docker = bin_dir / "docker"
            docker.write_text(FAKE_DOCKER, encoding="utf-8")
            docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
            state = Path(directory) / "state.json"
            state.write_text(json.dumps({"outcomes": list(outcomes), "calls": []}), encoding="utf-8")
            env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                   "FAKE_DOCKER_STATE": str(state)}
            result = subprocess.run(
                ["python3", str(SCRIPT), REF, "--attempts", str(attempts), "--backoff-seconds", "0"],
                env=env, text=True, capture_output=True, check=False, timeout=60,
            )
            calls = json.loads(state.read_text(encoding="utf-8"))["calls"]
        return result, calls

    def extract(self, stdout: str) -> subprocess.CompletedProcess:
        return subprocess.run(["python3", str(EXTRACT)], input=stdout, text=True,
                              capture_output=True, check=False, timeout=30)

    def test_first_push_succeeds_without_retry(self) -> None:
        result, calls = self.run_push(SUCCESS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [["push", REF]])
        self.assertEqual(self.extract(result.stdout).stdout, DIGEST + "\n")

    def test_unknown_blob_is_retried_and_only_the_successful_attempt_reaches_stdout(self) -> None:
        result, calls = self.run_push(UNKNOWN_BLOB, UNKNOWN_BLOB, SUCCESS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [["push", REF]] * 3)
        self.assertEqual(result.stdout, SUCCESS["stdout"])
        self.assertEqual(self.extract(result.stdout).stdout, DIGEST + "\n")
        self.assertEqual(result.stderr.count("::warning title=docker push retried::"), 2)
        self.assertEqual(result.stderr.count("unknown blob\n"), 2)  # every attempt stays in the log

    def test_unknown_blob_on_every_attempt_fails_loudly(self) -> None:
        result, calls = self.run_push(UNKNOWN_BLOB, UNKNOWN_BLOB, UNKNOWN_BLOB)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("::error title=docker push failed::", result.stderr)
        self.assertIn("on all 3 attempts", result.stderr)

    def test_any_other_failure_is_not_retried(self) -> None:
        for message in ("denied: permission_denied: write_package\n",
                        "blob unknown: blob unknown to registry\n",
                        "unknown blob\nretrying later\n"):
            with self.subTest(message=message):
                result, calls = self.run_push({"status": 1, "stdout": PROGRESS, "stderr": message}, SUCCESS)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(len(calls), 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("not retried", result.stderr)

    def test_docker_exit_status_is_kept(self) -> None:
        result, _ = self.run_push({"status": 125, "stdout": "", "stderr": "unknown blob\n"}, attempts=1)
        self.assertEqual(result.returncode, 125)
        result, calls = self.run_push({"status": 125, "stdout": "", "stderr": "denied\n"}, SUCCESS)
        self.assertEqual((result.returncode, len(calls)), (125, 1))

    def test_publish_push_goes_through_the_retry_and_preflight_never_pushes(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        publish = text.split("\n  publish:\n", 1)[1]
        preflight = text.split("\n  preflight_bake:\n", 1)[1].split("\n  preflight:\n", 1)[0]
        self.assertIn('push_output=$(python3 scripts/push-image-with-retry.py "$STAGING_IMAGE")', publish)
        self.assertNotIn("docker push", publish)
        self.assertNotIn("push-image-with-retry", preflight)


if __name__ == "__main__":
    unittest.main()
