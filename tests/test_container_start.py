"""scripts/verify-container-start.py: the candidate image boots as root and as a pinned hermes user.

The image starts as root like the Agent image and drops to hermes; a deployment may still pin
Compose `user: "1000:1000"`. Both Fleet Image bake jobs boot the candidate both ways through its
real entrypoint. These cases cover the verifier's own judgement with canned boot output.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts" / "verify-container-start.py"
WORKFLOW = (ROOT / ".github" / "workflows" / "fleet-image.yml").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def load():
    spec = importlib.util.spec_from_file_location("verify_container_start", VERIFIER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GOOD_PROBE = {"uid": 1000, "gid": 1000, "groups": [1000, 4242], "home": "/opt/data",
              "passwd_home": "/opt/data", "strays": []}
ROOT_BOOT = """/package/admin/s6-overlay/libexec/preinit: info: container permissions: uid=0 (root), euid=0, gid=0 (root), egid=0
cont-init: info: running /etc/cont-init.d/01-hermes-setup
[stage2] dependency environment: base
[stage2] Warning: default plugins not settled; continuing
[stage2] Setup complete; starting user services
[container-groups] hermes keeps group container-4242 (GID 4242) given to the container
"""
PINNED_BOOT = """/package/admin/s6-overlay/libexec/preinit: info: container permissions: uid=1000 (hermes), euid=1000, gid=1000 (hermes), egid=1000
s6-applyuidgid: fatal: unable to set supplementary group list: Operation not permitted
[stage2] Warning: could not determine the config backend; skipping docker_config_migrate.py
[stage2] Setup complete; starting user services
"""


class CheckStartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.m = load()

    def output(self, boot: str, **probe) -> str:
        return boot + self.m.MARK + json.dumps({**GOOD_PROBE, **probe}) + "\n"

    def test_root_start_that_drops_to_hermes_with_its_group_passes(self) -> None:
        self.assertEqual(self.m.check_start(self.output(ROOT_BOOT), 0, pinned=False), [])

    def test_offline_plugin_and_dependency_warnings_are_not_failures(self) -> None:
        # The bake boots with no network, where those two steps cannot settle, on an empty volume,
        # which the hook searches once for the Agent build UID's files.
        boot = (ROOT_BOOT + "[stage2] Warning: dependency refresh failed; continuing\n"
                + "[stage2] Re-owning /opt/data files from UID 10000 to 1000 (no completed re-own to this UID recorded)\n")
        self.assertEqual(self.m.check_start(self.output(boot), 0, pinned=False), [])

    def test_root_start_problems_are_each_named(self) -> None:
        cases = (
            ({"uid": 0, "gid": 0}, ROOT_BOOT, "command ran as 0:0"),
            ({"groups": [1000]}, ROOT_BOOT, "group 4242 given to the container did not reach the command"),
            ({"home": "/root"}, ROOT_BOOT, "HOME is '/root'"),
            ({"strays": ["/opt/data/.env (0:0)"]}, ROOT_BOOT, "/opt/data/.env (0:0)"),
            ({}, ROOT_BOOT + "s6-applyuidgid: fatal: unable to set supplementary group list\n", "s6-applyuidgid: fatal"),
            ({}, ROOT_BOOT + "[stage2] Warning: could not determine the config backend; skipping\n",
             "could not determine the config backend"),
            ({}, ROOT_BOOT + "[nonroot-boot-setup] anything\n", "[nonroot-boot-setup]"),
            ({}, ROOT_BOOT.replace("[container-groups]", "[other]"), "container group being kept"),
            ({}, ROOT_BOOT.replace("uid=0 (root)", "uid=1000 (hermes)"), "default start is not root"),
        )
        for probe, boot, expected in cases:
            with self.subTest(expected=expected):
                problems = self.m.check_start(self.output(boot, **probe), 0, pinned=False)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(expected, problems[0])

    def test_pinned_start_passes_with_the_lines_a_start_without_root_prints(self) -> None:
        self.assertEqual(self.m.check_start(self.output(PINNED_BOOT), 0, pinned=True), [])

    def test_pinned_start_problems_are_named(self) -> None:
        problems = self.m.check_start(self.output(PINNED_BOOT, uid=0, gid=0), 0, pinned=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("command ran as 0:0", problems[0])
        problems = self.m.check_start(self.output(PINNED_BOOT + "[container-groups] x\n"), 0, pinned=True)
        self.assertEqual(problems, ["the group step acted on a start that drops no privileges"])

    def test_failed_or_silent_boot_fails(self) -> None:
        self.assertEqual(self.m.check_start(self.output(ROOT_BOOT), 1, pinned=False), ["container exited 1"])
        self.assertIn("no usable probe result", self.m.check_start(ROOT_BOOT, 0, pinned=False)[0])
        twice = self.output(ROOT_BOOT) + self.m.MARK + "{}\n"
        self.assertIn("found 2", self.m.check_start(twice, 0, pinned=False)[0])
        self.assertIn("no usable probe result", self.m.check_start(ROOT_BOOT + self.m.MARK + "{\n", 0, pinned=False)[0])


class DockerCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.m = load()

    def test_both_boots_use_the_real_entrypoint_offline_under_no_new_privileges(self) -> None:
        for pinned in (False, True):
            argv = self.m.docker_argv("candidate", pinned=pinned)
            with self.subTest(pinned=pinned):
                self.assertEqual(argv[:9], ["docker", "run", "--rm", "--network", "none", "--security-opt",
                                            "no-new-privileges", "--group-add", "4242"])
                self.assertNotIn("--entrypoint", argv)
                self.assertEqual(("--user" in argv), pinned)
                self.assertEqual(argv[argv.index("candidate"):][:3], ["candidate", "python3", "-c"])
        self.assertIn("1000:1000", self.m.docker_argv("candidate", pinned=True))

    def test_probe_is_valid_python(self) -> None:
        compile(self.m.PROBE, "probe", "exec")

    def test_verify_boots_both_ways_and_reports_each_failure(self) -> None:
        seen = []

        def run(argv):
            pinned = "--user" in argv
            seen.append(pinned)
            boot = PINNED_BOOT if pinned else ROOT_BOOT.replace("uid=0 (root)", "uid=1000 (hermes)")
            return subprocess.CompletedProcess(argv, 0, boot + self.m.MARK + json.dumps(GOOD_PROBE) + "\n")

        with mock.patch("builtins.print"):
            failures = self.m.verify("candidate", run)
        self.assertEqual(seen, [False, True])
        self.assertEqual(failures, ["root start (image default): the image's default start is not root"])

    def test_main_needs_the_candidate_and_fails_on_any_problem(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(SystemExit):
            self.m.main()
        with mock.patch.dict("os.environ", {"TEST_IMAGE": "candidate"}), \
                mock.patch.object(self.m, "verify", return_value=["x"]), mock.patch("sys.stderr"):
            self.assertEqual(self.m.main(), 1)
        with mock.patch.dict("os.environ", {"TEST_IMAGE": "candidate"}), \
                mock.patch.object(self.m, "verify", return_value=[]):
            self.assertEqual(self.m.main(), 0)


class WiringTests(unittest.TestCase):
    def test_both_bake_jobs_boot_the_candidate_both_ways(self) -> None:
        self.assertEqual(WORKFLOW.count("          python3 scripts/verify-container-start.py\n"), 2)

    def test_image_default_user_is_root_and_hermes_stays_1000(self) -> None:
        users = [line for line in DOCKERFILE.splitlines() if line.startswith("USER ")]
        self.assertEqual(users, ["USER root"])
        self.assertIn("usermod -u 1000 -g 1000 hermes", DOCKERFILE)
        # The Agent's build UID record is left alone: volumes already carry a re-own marker for 1000,
        # and rewriting the record would make the boot hook drop it.
        self.assertNotIn("> /etc/hermes/build-uid", DOCKERFILE)


if __name__ == "__main__":
    unittest.main()
