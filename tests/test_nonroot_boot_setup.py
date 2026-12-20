"""scripts/nonroot-boot-setup.sh: the stage2 boot steps a start pinned to the hermes user skips.

The Fleet image starts as root and the Agent stage2 hook then runs every step itself, so on that
start the script does nothing. A deployment may pin the container to the hermes user (Compose
`user: "1000:1000"`); there the hook's root-only `drop_to_hermes` fails for config migration,
dependency refresh and the default-plugin preflight, and the cont-init script re-runs them as the
current user: migration by default, the other two only on opt-in. Each case runs the real script
against a stub install tree and a stub stage2 hook.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "nonroot-boot-setup.sh"
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")

# The four lines of the pinned Agent's docker/stage2-hook.sh that the script keys on.
HOOK_LINES = (
    "_config_backend=$(drop_to_hermes \"$INSTALL_DIR/.venv/bin/python\" -c '",
    '    drop_to_hermes "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/scripts/docker_config_migrate.py" \\',
    "drop_to_hermes \"$INSTALL_DIR/.venv/bin/python\" -c '",
    '    drop_to_hermes "$INSTALL_DIR/.venv/bin/python" -m hermes_cli.default_plugins ensure \\',
)

STUB_PYTHON = """#!/bin/sh
log="$STUB_LOG"
case "$*" in
  *selected_config_backend_name*) echo backend >> "$log"; printf '%s\\n' "${STUB_BACKEND-file}"; exit 0 ;;
  *docker_config_migrate.py*) echo migrate >> "$log"; [ -n "${STUB_SLEEP:-}" ] && sleep "$STUB_SLEEP"; exit "${STUB_RC:-0}" ;;
  *refresh_dependencies*) echo deps >> "$log"; exit "${STUB_RC:-0}" ;;
  *default_plugins*) echo "plugins $*" >> "$log"; exit "${STUB_RC:-0}" ;;
esac
echo "unexpected $*" >> "$log"
exit 3
"""


class NonrootBootSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.install = self.tmp / "opt-hermes"
        python = self.install / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(STUB_PYTHON, encoding="utf-8")
        python.chmod(python.stat().st_mode | stat.S_IXUSR)
        (self.install / "docker").mkdir()
        self.write_hook(HOOK_LINES)
        self.home = self.tmp / "data"
        self.home.mkdir()
        (self.home / "config.yaml").write_text("_config_version: 60\n", encoding="utf-8")
        self.log = self.tmp / "calls.log"

    def write_hook(self, lines) -> None:
        (self.install / "docker" / "stage2-hook.sh").write_text(
            "#!/bin/sh\n# stub of the Agent stage2 hook\n" + "\n".join(lines) + "\n", encoding="utf-8")

    def script(self, uid: str = "1000", edits: dict[str, str] | None = None) -> Path:
        text = SCRIPT.read_text(encoding="utf-8")
        replacements = {"INSTALL_DIR=/opt/hermes\n": f"INSTALL_DIR={self.install}\n",
                        '"$(/usr/bin/id -u)"': f'"{uid}"',
                        "/usr/bin/timeout ": f"{shutil.which('timeout')} "}
        replacements.update(edits or {})
        for old, new in replacements.items():
            self.assertIn(old, text)
            text = text.replace(old, new)
        path = self.tmp / "nonroot-boot-setup.sh"
        path.write_text(text, encoding="utf-8")
        return path

    def run_setup(self, uid: str = "1000", edits: dict[str, str] | None = None, **env: str):
        environ = {"PATH": "/usr/bin:/bin", "HERMES_HOME": str(self.home), "STUB_LOG": str(self.log), **env}
        result = subprocess.run(["sh", str(self.script(uid, edits))], env=environ, text=True,
                                capture_output=True, timeout=60, check=False)
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls

    def test_non_root_start_runs_config_migration_only_by_default(self) -> None:
        result, calls = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["backend", "migrate"])

    def test_opt_ins_run_dependency_refresh_and_default_plugins(self) -> None:
        result, calls = self.run_setup(HERMES_FLEET_BOOT_DEPENDENCY_REFRESH="1",
                                       HERMES_FLEET_BOOT_DEFAULT_PLUGINS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[:3], ["backend", "migrate", "deps"])
        self.assertEqual(len(calls), 4)
        self.assertIn("ensure --json --timeout 300", calls[3])

    def test_root_start_leaves_everything_to_the_stage2_hook(self) -> None:
        result, calls = self.run_setup(uid="0", HERMES_FLEET_BOOT_DEPENDENCY_REFRESH="1",
                                       HERMES_FLEET_BOOT_DEFAULT_PLUGINS="1")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, [])
        self.assertEqual(result.stdout, "")

    def test_remote_backend_skips_migration_and_plugins(self) -> None:
        result, calls = self.run_setup(STUB_BACKEND="remote", HERMES_FLEET_BOOT_DEFAULT_PLUGINS="1")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, ["backend"])
        self.assertIn("remote: skipping config migration", result.stdout)
        self.assertIn("remote: skipping default plugins preflight", result.stdout)

    def test_undecided_backend_or_missing_config_skips_migration(self) -> None:
        result, calls = self.run_setup(STUB_BACKEND="")
        self.assertEqual(calls, ["backend"])
        self.assertIn("could not determine the config backend", result.stdout)
        self.log.unlink()
        (self.home / "config.yaml").unlink()
        result, calls = self.run_setup()
        self.assertEqual((result.returncode, calls), (0, ["backend"]))

    def test_a_failing_step_never_fails_the_boot(self) -> None:
        result, calls = self.run_setup(STUB_RC="1", HERMES_FLEET_BOOT_DEPENDENCY_REFRESH="1",
                                       HERMES_FLEET_BOOT_DEFAULT_PLUGINS="1")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(calls), 4)
        for warning in ("config migration failed", "dependency refresh failed", "default plugins not settled"):
            self.assertIn(warning, result.stdout)

    def test_a_hung_step_is_cut_off(self) -> None:
        result, calls = self.run_setup(edits={"bounded 180 ": "bounded 1 "}, STUB_SLEEP="30")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, ["backend", "migrate"])
        self.assertIn("config migration failed or timed out", result.stdout)

    def test_a_hook_that_runs_the_step_itself_is_not_repeated(self) -> None:
        fixed = [line.replace("drop_to_hermes", "as_hermes") for line in HOOK_LINES]
        self.write_hook(fixed)
        result, calls = self.run_setup(HERMES_FLEET_BOOT_DEPENDENCY_REFRESH="1",
                                       HERMES_FLEET_BOOT_DEFAULT_PLUGINS="1")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, [])
        for step in ("config backend probe", "config migration", "dependency refresh", "default plugins preflight"):
            self.assertIn(f"changed how it runs the {step}", result.stdout)

    def test_a_hook_that_handles_non_root_starts_leaves_everything_to_it(self) -> None:
        # The pinned Agent hook that runs these steps itself on a non-root start reads this
        # opt-in; its call-site lines are unchanged, so the line match alone would repeat them.
        self.write_hook([*HOOK_LINES, 'if [ "${HERMES_BOOT_DEPENDENCY_REFRESH:-}" != 1 ]; then :; fi'])
        result, calls = self.run_setup(HERMES_FLEET_BOOT_DEPENDENCY_REFRESH="1",
                                       HERMES_FLEET_BOOT_DEFAULT_PLUGINS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])
        self.assertEqual(result.stdout.splitlines(),
                         ["[nonroot-boot-setup] the Agent stage2 hook handles non-root starts itself; nothing to do"])

    def test_missing_agent_tree_is_a_no_op(self) -> None:
        shutil.rmtree(self.install)
        result, calls = self.run_setup()
        self.assertEqual((result.returncode, calls), (0, []))

    def test_image_installs_it_between_the_stage2_hook_and_profile_reconcile(self) -> None:
        self.assertIn("COPY --chmod=0755 scripts/nonroot-boot-setup.sh /etc/cont-init.d/016-nonroot-boot-setup",
                      DOCKERFILE)
        # cont-init.d runs in lexicographic order.
        order = sorted(["01-hermes-setup", "014-keep-container-groups", "015-supervise-perms",
                        "016-nonroot-boot-setup", "017-bot-screen-stale-lock", "02-reconcile-profiles"])
        self.assertEqual(order.index("016-nonroot-boot-setup"), 3)
        self.assertEqual(order[0], "01-hermes-setup")
        self.assertEqual(order[-1], "02-reconcile-profiles")
        self.assertTrue(SCRIPT.read_text(encoding="utf-8").startswith("#!/command/with-contenv /bin/sh\n"))
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    @unittest.skipUnless(os.environ.get("HERMES_AGENT_SRC"), "needs the pinned Agent source")
    def test_pinned_stage2_hook_still_has_the_lines_this_keys_on(self) -> None:
        hook = (Path(os.environ["HERMES_AGENT_SRC"]) / "docker" / "stage2-hook.sh").read_text(encoding="utf-8")
        lines = hook.splitlines()
        for line in HOOK_LINES:
            with self.subTest(line=line):
                self.assertIn(line, lines)


if __name__ == "__main__":
    unittest.main()
