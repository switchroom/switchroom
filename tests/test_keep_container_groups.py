"""scripts/keep-container-groups.sh: groups given to the container survive the drop to hermes.

The image starts as root and every service drops to hermes with s6-setuidgid, which rebuilds the
supplementary groups from /etc/group. A group from Compose `group_add` is not in that file, so
without this step the agent loses it. Each case runs the real script with stub `id`, `groupadd`
and `usermod` against a scratch group file.
"""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "keep-container-groups.sh"
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")

GROUP_FILE = """root:x:0:
daemon:x:1:
tty:x:5:
wheel:x:10:root
hermes:x:1000:
"""

STUBS = {
    "id": """#!/bin/sh
case "$*" in
  "-u") echo "${STUB_UID:-0}" ;;
  "-u hermes") [ -z "${STUB_NO_AGENT:-}" ] || exit 1; echo 1000 ;;
  "-g root") echo 0 ;;
  "-g hermes") echo 1000 ;;
  "-G") echo "${STUB_GROUPS:-0}" ;;
  *) echo "unexpected id $*" >&2; exit 3 ;;
esac
""",
    "groupadd": """#!/bin/sh
echo "groupadd $*" >> "$STUB_LOG"
[ -z "${STUB_GROUPADD_FAILS:-}" ] || exit 4
[ "$1" = -g ] || exit 3
printf '%s:x:%s:\\n' "$3" "$2" >> "$KEEP_GROUPS_GROUP_FILE"
""",
    "usermod": """#!/bin/sh
echo "usermod $*" >> "$STUB_LOG"
[ -z "${STUB_USERMOD_FAILS:-}" ] || exit 4
[ "$1" = -aG ] || exit 3
awk -F: -v OFS=: -v name="$2" -v user="$3" '$1 == name { $4 = ($4 == "" ? user : $4 "," user) } { print }' \\
    "$KEEP_GROUPS_GROUP_FILE" > "$KEEP_GROUPS_GROUP_FILE.new" && mv "$KEEP_GROUPS_GROUP_FILE.new" "$KEEP_GROUPS_GROUP_FILE"
""",
}


class KeepContainerGroupsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            stub = self.bin / name
            stub.write_text(body, encoding="utf-8")
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        self.groups = self.tmp / "group"
        self.groups.write_text(GROUP_FILE, encoding="utf-8")
        self.log = self.tmp / "calls.log"
        text = SCRIPT.read_text(encoding="utf-8")
        for old, new in (("/usr/bin/id ", f"{self.bin}/id "),
                         ("PATH=/command:/usr/sbin:/usr/bin:/sbin:/bin\n", f"PATH={self.bin}:/usr/bin:/bin\n")):
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.script = self.tmp / "keep-container-groups.sh"
        self.script.write_text(text, encoding="utf-8")

    def run_script(self, **env: str):
        environ = {"PATH": "/usr/bin:/bin", "KEEP_GROUPS_GROUP_FILE": str(self.groups),
                   "STUB_LOG": str(self.log), **env}
        result = subprocess.run(["sh", str(self.script)], env=environ, text=True, capture_output=True,
                                timeout=30, check=False)
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls

    def group_lines(self) -> list[str]:
        return self.groups.read_text(encoding="utf-8").splitlines()

    def test_root_start_gives_hermes_a_group_the_container_was_started_with(self) -> None:
        result, calls = self.run_script(STUB_GROUPS="0 980")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["groupadd -g 980 container-980", "usermod -aG container-980 hermes"])
        self.assertIn("container-980:x:980:hermes", self.group_lines())
        self.assertEqual(result.stdout.splitlines(),
                         ["[container-groups] hermes keeps group container-980 (GID 980) given to the container"])

    def test_a_group_the_image_already_names_is_reused(self) -> None:
        result, calls = self.run_script(STUB_GROUPS="0 5 980")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["usermod -aG tty hermes", "groupadd -g 980 container-980",
                                 "usermod -aG container-980 hermes"])
        self.assertIn("tty:x:5:hermes", self.group_lines())

    def test_second_boot_of_the_same_container_changes_nothing(self) -> None:
        self.run_script(STUB_GROUPS="0 980")
        before = self.group_lines()
        self.log.unlink()
        result, calls = self.run_script(STUB_GROUPS="0 980")
        self.assertEqual((result.returncode, result.stdout, calls), (0, "", []))
        self.assertEqual(self.group_lines(), before)

    def test_roots_own_groups_and_the_hermes_group_are_left_alone(self) -> None:
        # 0 is root's group, 10 lists root as a member, 1000 is hermes's own group.
        result, calls = self.run_script(STUB_GROUPS="0 10 1000")
        self.assertEqual((result.returncode, result.stdout, calls), (0, "", []))
        self.assertEqual(self.group_lines(), GROUP_FILE.splitlines())

    def test_a_start_pinned_to_the_hermes_user_does_nothing(self) -> None:
        result, calls = self.run_script(STUB_UID="1000", STUB_GROUPS="1000 980")
        self.assertEqual((result.returncode, result.stdout, calls), (0, "", []))
        self.assertEqual(self.group_lines(), GROUP_FILE.splitlines())

    def test_a_failure_warns_and_never_fails_the_boot(self) -> None:
        result, calls = self.run_script(STUB_GROUPS="0 980 981", STUB_GROUPADD_FAILS="1")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, ["groupadd -g 980 container-980", "groupadd -g 981 container-981"])
        self.assertIn("Warning: could not add a group for GID 980", result.stdout)
        self.log.unlink()
        result, calls = self.run_script(STUB_GROUPS="0 5", STUB_USERMOD_FAILS="1")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Warning: could not add hermes to group tty (GID 5)", result.stdout)

    def test_an_image_without_the_agent_user_is_a_no_op(self) -> None:
        result, calls = self.run_script(STUB_GROUPS="0 980", STUB_NO_AGENT="1")
        self.assertEqual((result.returncode, calls), (0, []))

    def test_image_installs_it_after_the_stage2_hook_and_before_any_service(self) -> None:
        self.assertIn("COPY --chmod=0755 scripts/keep-container-groups.sh /etc/cont-init.d/014-keep-container-groups",
                      DOCKERFILE)
        # cont-init.d runs in lexicographic order, all of it before s6 starts a service.
        order = sorted(["01-hermes-setup", "014-keep-container-groups", "015-supervise-perms",
                        "016-nonroot-boot-setup", "017-bot-screen-stale-lock", "02-reconcile-profiles"])
        self.assertEqual(order[:2], ["01-hermes-setup", "014-keep-container-groups"])
        self.assertEqual(order[-1], "02-reconcile-profiles")
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/command/with-contenv /bin/sh\n"))
        self.assertIn("Installed as /etc/cont-init.d/014-keep-container-groups", text)
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == "__main__":
    unittest.main()
