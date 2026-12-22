"""Release tools the Agent repository runs from this repository at a pinned commit.

The Agent's Fork Agent Image and Release Handoff workflows call
``.github/actions/release-tools`` (scripts/ at the pinned commit) and
``.github/actions/agent-image-evidence``. These tests hold the behaviour those
workflows depend on; the Agent repository keeps the tests of its own workflow
structure (gate before registry access, least privilege, pins).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE_TOOLS = ROOT / ".github/actions/release-tools/action.yml"
EVIDENCE_ACTION = ROOT / ".github/actions/agent-image-evidence/action.yml"
EVIDENCE_SCRIPT = ROOT / ".github/actions/agent-image-evidence/run.sh"
FETCH_ASSET = ROOT / "scripts/fetch-pinned-release-asset.sh"
MANIFEST = ROOT / "scripts/emit-agent-image-manifest.py"
READ_MANIFEST = ROOT / "scripts/read-agent-image-manifest.py"
REMOTE_CONFIG = ROOT / "scripts/verify-remote-image-config.py"
PUSH_DIGEST = ROOT / "scripts/extract-pushed-image-digest.py"
SYFT_SHA256 = "8fcb33017a0dc1058298c923c436d19dfa68ae93968e0b423248542e3afb9fc3"
TRIVY_SHA256 = "8b4376d5d6befe5c24d503f10ff136d9e0c49f9127a4279fd110b727929a5aa9"
SHA = "1" * 40
DIGEST = "sha256:" + "2" * 64
REPOSITORY = "ghcr.io/switchroom/hermes-agent"


def _load(path: Path) -> dict:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _run_script(script: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["python3", str(script), *args], cwd=ROOT, input=stdin, text=True,
                          capture_output=True, check=False)


class ReleaseToolsActionTests(unittest.TestCase):
    def _locate(self, action_dir: Path) -> tuple[subprocess.CompletedProcess, str]:
        step = _load(RELEASE_TOOLS)["runs"]["steps"][0]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            output.touch()
            env = {**os.environ, "GITHUB_ACTION_PATH": str(action_dir), "GITHUB_OUTPUT": str(output)}
            result = subprocess.run(["bash", "-c", step["run"]], env=env, text=True,
                                    capture_output=True, check=False)
            return result, output.read_text(encoding="utf-8")

    def test_action_exposes_this_commits_scripts_directory(self) -> None:
        action = _load(RELEASE_TOOLS)
        self.assertEqual(action["runs"]["using"], "composite")
        self.assertEqual(action["outputs"]["path"]["value"], "${{ steps.locate.outputs.path }}")
        result, output = self._locate(RELEASE_TOOLS.parent)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(output, f"path={(ROOT / 'scripts').resolve()}\n")

    def test_every_listed_tool_exists_and_a_missing_one_fails_before_use(self) -> None:
        listed = re.findall(r"^\s+([a-z0-9-]+\.py)\s*\\?$", _load(RELEASE_TOOLS)["runs"]["steps"][0]["run"], re.M)
        self.assertEqual(sorted(listed), sorted({
            "verify-exact-main-ci.py", "compact-spdx-sbom.py", "extract-pushed-image-digest.py",
            "push-image-with-retry.py",
            "verify-remote-image-config.py", "emit-agent-image-manifest.py", "open-agent-pin-pr.py",
        }))
        for name in listed:
            self.assertTrue((ROOT / "scripts" / name).is_file(), name)
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            shutil.copytree(RELEASE_TOOLS.parent, tree / ".github/actions/release-tools")
            (tree / "scripts").mkdir()
            for name in listed[1:]:
                (tree / "scripts" / name).write_text("", encoding="utf-8")
            result, output = self._locate(tree / ".github/actions/release-tools")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"release tool {listed[0]} missing", result.stdout)
        self.assertEqual(output, "")

    def test_actions_pin_every_external_action_to_a_commit(self) -> None:
        for path in (RELEASE_TOOLS, EVIDENCE_ACTION):
            for action in re.findall(r"(?m)^\s*-?\s*uses:\s*([^\s#]+)", path.read_text(encoding="utf-8")):
                self.assertRegex(action, r"^[^@]+@[0-9a-f]{40}$", f"{path.name}: {action}")


class AgentPublicationScriptTests(unittest.TestCase):
    def test_push_digest_extractor_accepts_actual_docker_push_summary(self) -> None:
        output = """The push refers to repository [ghcr.io/switchroom/hermes-agent]
abc123: Pushed
candidate-123-1: digest: sha256:2222222222222222222222222222222222222222222222222222222222222222 size: 1234
"""
        result = _run_script(PUSH_DIGEST, stdin=output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), DIGEST)

    def test_push_digest_extractor_rejects_missing_or_ambiguous_summaries(self) -> None:
        for output in (
            "The push refers to repository [ghcr.io/switchroom/hermes-agent]\n",
            f"tag-a: digest: {DIGEST} size: 1\ntag-b: digest: {DIGEST} size: 2\n",
        ):
            with self.subTest(output=output):
                result = _run_script(PUSH_DIGEST, stdin=output)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("expected exactly one", result.stderr)

    def test_remote_config_verifier_binds_remote_manifest_to_scanned_image_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "manifest.json"
            source.write_text(json.dumps({"schemaVersion": 2, "config": {"digest": DIGEST}}), encoding="utf-8")
            result = _run_script(REMOTE_CONFIG, "--image-id", DIGEST, "--manifest", str(source))
            self.assertEqual(result.returncode, 0, result.stderr)
            mismatch = _run_script(REMOTE_CONFIG, "--image-id", "sha256:" + "3" * 64, "--manifest", str(source))
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("does not match", mismatch.stderr)

    def test_manifest_generator_emits_the_handoff_the_fleet_reader_accepts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "manifest.json"
            result = _run_script(MANIFEST, "--repository", REPOSITORY, "--revision", SHA,
                                 "--digest", DIGEST, "--output", str(output))
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(manifest, {
                "schema_version": 1, "repository": REPOSITORY, "revision": SHA,
                "digest": DIGEST, "immutable_ref": f"{REPOSITORY}@{DIGEST}",
            })
            read = _run_script(READ_MANIFEST, "--manifest", str(output))
            self.assertEqual(read.returncode, 0, read.stderr)
            self.assertEqual(json.loads(read.stdout)["AGENT_IMAGE"], f"{REPOSITORY}@{DIGEST}")

    def test_manifest_generator_rejects_malformed_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "manifest.json"
            result = _run_script(MANIFEST, "--repository", REPOSITORY, "--revision", "main",
                                 "--digest", "sha256:bad", "--output", str(output))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output.exists())


class AgentImageEvidenceActionTests(unittest.TestCase):
    """SBOM and critical scan run together but remain two fail-closed gates."""

    def test_action_uses_pinned_tools_shared_downloader_and_trivy_cache(self) -> None:
        action = _load(EVIDENCE_ACTION)
        steps = action["runs"]["steps"]
        by_uses = {str(s.get("uses", "")).split("@")[0]: s for s in steps if s.get("uses")}
        by_name = {s["name"]: s for s in steps}
        syft = by_name["Install pinned Syft"]
        self.assertEqual(syft["id"], "syft")
        self.assertEqual(syft["env"]["SYFT_SHA256"], SYFT_SHA256)
        self.assertIn("syft_1.51.1_linux_amd64.tar.gz", syft["run"])
        self.assertIn('echo "cmd=$dir/syft" >> "$GITHUB_OUTPUT"', syft["run"])
        trivy = by_name["Install pinned Trivy"]
        self.assertEqual(trivy["env"]["TRIVY_SHA256"], TRIVY_SHA256)
        self.assertIn("trivy_0.70.0_Linux-64bit.tar.gz", trivy["run"])
        downloader = '"$GITHUB_ACTION_PATH/../../../scripts/fetch-pinned-release-asset.sh"'
        self.assertEqual((EVIDENCE_ACTION.parent / "../../../scripts/fetch-pinned-release-asset.sh").resolve(),
                         FETCH_ASSET.resolve())
        for step in (syft, trivy):
            self.assertNotIn("uses", step)
            self.assertIn(downloader, step["run"])
            self.assertEqual(step["env"]["GH_TOKEN"], "${{ github.token }}")
        cache = by_uses["actions/cache"]["with"]
        self.assertEqual(cache["path"], "${{ github.workspace }}/.cache/trivy")
        self.assertEqual(cache["key"], "cache-trivy-${{ steps.date.outputs.date }}")
        run = steps[-1]
        self.assertEqual(run["env"]["TRIVY_CACHE_DIR"], "${{ github.workspace }}/.cache/trivy")
        self.assertEqual(run["env"]["SYFT_CMD"], "${{ steps.syft.outputs.cmd }}")
        self.assertIn("run.sh", run["run"])
        script = EVIDENCE_SCRIPT.read_text(encoding="utf-8")
        for flag in ("-o spdx-json", "--format json", "--scanners vuln", "--severity CRITICAL",
                     "--ignore-unfixed", "--exit-code 1"):
            self.assertIn(flag, script)
        self.assertIn("SYFT_CHECK_FOR_APP_UPDATE=false", script)
        self.assertIn('wait "$sbom_pid" || sbom_status=$?', script)
        self.assertIn('wait "$scan_pid" || scan_status=$?', script)

    # --- behaviour, with stub docker/syft/trivy on PATH -------------------

    STUBS = {
        "docker": """#!/usr/bin/env bash
case "$*" in
  *"{{.Id}}"*) cat "$STUB_STATE/image_id" ;;
  *"{{.Size}}"*) echo "${STUB_IMAGE_SIZE:-1000}" ;;
  *) echo "unexpected docker $*" >&2; exit 99 ;;
esac
""",
        "syft": """#!/usr/bin/env bash
[ "$1 $2" = "scan $IMAGE" ] && [ "$3 $4" = "-o spdx-json" ] || { echo "bad syft args $*" >&2; exit 98; }
touch "$STUB_STATE/syft.started"
for _ in $(seq 1 "${STUB_WAIT_TICKS:-50}"); do
  [ -e "$STUB_STATE/trivy.started" ] && { echo overlap > "$STUB_STATE/syft.saw"; break; }
  sleep 0.1
done
[ -n "${STUB_RETAG:-}" ] && echo sha256:other > "$STUB_STATE/image_id"
echo "syft log line" >&2
[ -n "${STUB_SYFT_FAIL:-}" ] && { echo "syft exploded" >&2; echo partial; exit 3; }
echo '{"spdxVersion": "SPDX-2.3"}'
""",
        "trivy": """#!/usr/bin/env bash
touch "$STUB_STATE/trivy.started"
for _ in $(seq 1 "${STUB_WAIT_TICKS:-50}"); do
  [ -e "$STUB_STATE/syft.started" ] && { echo overlap > "$STUB_STATE/trivy.saw"; break; }
  sleep 0.1
done
out=""
while [ $# -gt 0 ]; do
  case "$1" in --output) out=$2; shift ;; esac
  shift
done
echo '{"Results": []}' > "$out"
echo "trivy log line"
[ -n "${STUB_TRIVY_FAIL:-}" ] && { echo "CRITICAL found" ; exit 1; }
exit 0
""",
    }

    def _run(self, **env_overrides: str):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        bin_dir, state, work = root / "bin", root / "state", root / "work"
        for d in (bin_dir, state, work):
            d.mkdir()
        for name, body in self.STUBS.items():
            (bin_dir / name).write_text(body, encoding="utf-8")
            (bin_dir / name).chmod(0o755)
        (state / "image_id").write_text("sha256:" + "a" * 64 + "\n", encoding="utf-8")
        env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(root),
            "RUNNER_TEMP": str(root),
            "IMAGE": "ghcr.io/example/image:sha-test",
            "SBOM_OUTPUT": str(work / "agent-image.spdx.json"),
            "SCAN_OUTPUT": str(work / "trivy-image.json"),
            "SYFT_CMD": str(bin_dir / "syft"),
            "TRIVY_CACHE_DIR": str(root / "cache"),
            "STUB_STATE": str(state),
        }
        env.update(env_overrides)
        result = subprocess.run(["bash", str(EVIDENCE_SCRIPT)], cwd=work, env=env,
                                capture_output=True, text=True, timeout=60, check=False)
        return result, state, work

    def test_runs_both_tools_concurrently_and_writes_unchanged_outputs(self) -> None:
        result, state, work = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((state / "syft.saw").exists(), "syft never overlapped trivy")
        self.assertTrue((state / "trivy.saw").exists(), "trivy never overlapped syft")
        self.assertEqual(json.loads((work / "agent-image.spdx.json").read_text())["spdxVersion"], "SPDX-2.3")
        self.assertTrue((work / "trivy-image.json").is_file())
        self.assertIn("syft log line", result.stdout)
        self.assertIn("trivy log line", result.stdout)

    def test_sbom_failure_fails_closed_with_logs_and_no_partial_sbom(self) -> None:
        result, _, work = self._run(STUB_SYFT_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SBOM generation failed with exit 3", result.stdout)
        self.assertIn("syft exploded", result.stdout + result.stderr)
        self.assertFalse((work / "agent-image.spdx.json").exists())
        self.assertTrue((work / "trivy-image.json").is_file())

    def test_scan_failure_fails_closed_and_keeps_report(self) -> None:
        result, _, work = self._run(STUB_TRIVY_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Critical vulnerability scan failed with exit 1", result.stdout)
        self.assertIn("CRITICAL found", result.stdout + result.stderr)
        self.assertTrue((work / "trivy-image.json").is_file())

    def test_both_failures_are_reported(self) -> None:
        result, _, _ = self._run(STUB_SYFT_FAIL="1", STUB_TRIVY_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SBOM generation failed", result.stdout)
        self.assertIn("Critical vulnerability scan failed", result.stdout)

    def test_image_changing_under_the_tools_fails_closed(self) -> None:
        result, _, _ = self._run(STUB_RETAG="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("changed from", result.stdout)

    def test_low_disk_falls_back_to_sequential_and_still_gates(self) -> None:
        huge = str(1 << 60)
        result, state, _ = self._run(STUB_IMAGE_SIZE=huge, STUB_WAIT_TICKS="2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("sequentially", result.stdout)
        self.assertFalse((state / "syft.saw").exists())
        result, _, _ = self._run(STUB_IMAGE_SIZE=huge, STUB_WAIT_TICKS="2", STUB_TRIVY_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        result, _, _ = self._run(STUB_IMAGE_SIZE=huge, STUB_WAIT_TICKS="2", STUB_SYFT_FAIL="1")
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
