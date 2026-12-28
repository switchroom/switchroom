"""scripts/verify-codex-approvals.py: the image build fails when Codex would review its own escalations."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts/verify-codex-approvals.py"
FAKE = """#!{python}
import json, sys
for line in sys.stdin:
    if json.loads(line).get("id") == 2:
        print("not json")
        print(json.dumps({{"id": 2, {answer}}}), flush=True)
        break
"""


def run(answer: str) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as tmp:
        fake = Path(tmp, "codex")
        fake.write_text(FAKE.format(python=sys.executable, answer=answer), encoding="utf-8")
        os.chmod(fake, 0o755)
        return subprocess.run([sys.executable, str(VERIFIER), str(fake)], text=True, capture_output=True, timeout=30)


def thread(reviewer: str, sandbox: str = "workspaceWrite") -> str:
    return f'"result": {{"approvalsReviewer": "{reviewer}", "sandbox": {{"type": "{sandbox}"}}}}'


class CodexApprovalsTests(unittest.TestCase):
    def test_a_person_as_reviewer_passes(self) -> None:
        result = run(thread("user"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_automatic_reviewer_fails(self) -> None:
        for reviewer in ("auto_review", "guardian_subagent", "something_new"):
            with self.subTest(reviewer):
                result = run(thread(reviewer))
                self.assertEqual(result.returncode, 1)
                self.assertIn(reviewer, result.stderr)

    def test_an_answer_that_proves_nothing_fails(self) -> None:
        for answer in (thread("user", "dangerFullAccess"), '"error": {"message": "no"}', '"result": {}'):
            with self.subTest(answer):
                self.assertEqual(run(answer).returncode, 1)

    def test_a_missing_codex_fails(self) -> None:
        self.assertEqual(subprocess.run([sys.executable, str(VERIFIER), "/nonexistent/codex"], capture_output=True).returncode, 1)

    def test_the_image_installs_the_setting_and_checks_the_real_binary(self) -> None:
        config = tomllib.loads((ROOT / "docker/codex/config.toml").read_text(encoding="utf-8"))
        self.assertEqual(config, {"approvals_reviewer": "user"})
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        install = dockerfile.index("COPY --chmod=0444 docker/codex/config.toml /etc/codex/config.toml\n")
        check = dockerfile.index("RUN runuser -u hermes -- python3 /opt/hermes-fleet/bin/verify-codex-approvals.py\n")
        self.assertLess(dockerfile.index("ln -s /opt/coding-clis/node_modules/.bin/codex /usr/local/bin/codex"), install)
        self.assertLess(install, check)

    def test_a_copy_without_x_never_creates_its_directory(self) -> None:
        """COPY --chmod=0444 made /etc/codex 0444 too, which locked every non-root user out of it."""
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        copies = [m for m in re.finditer(r"^COPY .*--chmod=0?([0-7]{3})\b.* (/\S+)$", dockerfile, re.M) if not int(m[1], 8) & 0o001]
        self.assertTrue(copies)
        for copy in copies:
            with self.subTest(copy[2]):
                self.assertIn(f"RUN install -d -m 0755 {Path(copy[2]).parent}\n", dockerfile[:copy.start()])

    def test_both_image_gates_check_the_finished_image_as_the_agents_user(self) -> None:
        workflow = (ROOT / ".github/workflows/fleet-image.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count('--user 1000:1000 --entrypoint python3 "$TEST_IMAGE" /opt/hermes-fleet/bin/verify-codex-approvals.py\n'), 2)


if __name__ == "__main__":
    unittest.main()
