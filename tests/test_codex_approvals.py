"""scripts/verify-codex-approvals.py: the image build fails when Codex would review its own escalations."""
from __future__ import annotations

import os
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
        check = dockerfile.index("RUN python3 /opt/hermes-fleet/bin/verify-codex-approvals.py\n")
        self.assertLess(dockerfile.index("ln -s /opt/coding-clis/node_modules/.bin/codex /usr/local/bin/codex"), install)
        self.assertLess(install, check)


if __name__ == "__main__":
    unittest.main()
