"""claude-subscription-directsdk never updates Claude Code on a fleet agent.

Since 0.5.8 the plugin runs Claude Code's own `claude update` (or an npm install) once per new plugin version, in the
background, the first time a process uses the provider (``cli_update.maybe_update``). The fleet pins Claude Code in the
image (``CLAUDE_CODE_VERSION``), so it must not move under an agent. Two independent reasons it does not:

1. The image exports ``DISABLE_AUTOUPDATER=1`` (Claude Code's own switch, which the plugin honours from Hermes'
   environment, whatever a caller passes). The gateway and every child Hermes builds inherit it.
2. Even without it, the image's layout is one the plugin leaves alone: Claude Code is a project-style npm copy
   (``/opt/coding-clis/node_modules/.bin/claude``) that is not npm's global folder and not npm's link into a global
   prefix the agent user owns, so ``update_command`` returns None (skipped, no install).
"""
from __future__ import annotations

import importlib
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "claude-subscription-directsdk"
DOCKERFILE = ROOT / "Dockerfile"


def _load(name):
    sys.path.insert(0, str(PLUGIN))
    try:
        for stale in ("cli_update", "cli_facts", "directsdk_setup", "process_tree"):
            sys.modules.pop(stale, None)
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(PLUGIN))


def _final_stage(text: str) -> str:
    return re.split(r"(?m)^FROM\s", text)[-1]


class ImageOptOutTests(unittest.TestCase):
    def test_the_final_image_stage_exports_the_opt_out(self) -> None:
        stage = _final_stage(DOCKERFILE.read_text(encoding="utf-8"))
        self.assertRegex(stage, r"(?m)^ENV DISABLE_AUTOUPDATER=1\s*$")
        # Nothing later in the stage turns it back off.
        self.assertNotRegex(stage, r"(?m)^ENV\s+DISABLE_AUTOUPDATER=(?!1\s*$)")
        self.assertNotRegex(stage, r"(?m)^\s*(ENV|ARG)\s+.*DISABLE_AUTOUPDATER=(0|false|no|off|\s*$)")

    def test_no_tracked_compose_or_env_file_overrides_it(self) -> None:
        for path in ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "node_modules" in path.parts:
                continue
            if not (path.name.startswith(("compose", "docker-compose")) or path.suffix == ".env" or path.name.endswith(".env.example")):
                continue
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                match = re.search(r"DISABLE_AUTOUPDATER\s*[:=]\s*['\"]?([^'\"\s]*)", line)
                if match:
                    self.assertEqual(match.group(1), "1", f"{path.relative_to(ROOT)}: {line.strip()}")

    def test_the_plugin_starts_no_update_with_the_image_environment(self) -> None:
        # maybe_update swallows every exception, so a breach is checked on the mock afterwards, never raised inside.
        cli_update = _load("cli_update")
        # A caller's env cannot lift Hermes' own opt-out: missing, empty or "0" there still skips.
        for env in (None, {}, {"DISABLE_AUTOUPDATER": "0"}, {"DISABLE_AUTOUPDATER": ""}):
            with self.subTest(env=env), tempfile.TemporaryDirectory() as home, \
                    mock.patch.dict(os.environ, {"DISABLE_AUTOUPDATER": "1"}), \
                    mock.patch.object(cli_update.cli_facts, "state_dir", return_value=Path(home)), \
                    mock.patch.object(cli_update, "_started", set()), \
                    mock.patch.object(cli_update.threading, "Thread") as thread:
                cli_update.maybe_update(["claude"], env)
            thread.assert_not_called()

    def test_without_the_opt_out_the_plugin_would_start_one(self) -> None:
        """The opt-out above is what holds it, not an accident of the test: with the flag gone it is due."""
        cli_update = _load("cli_update")
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"DISABLE_AUTOUPDATER": ""}), \
                mock.patch.object(cli_update.cli_facts, "state_dir", return_value=Path(home)), \
                mock.patch.object(cli_update, "_started", set()), \
                mock.patch.object(cli_update.threading, "Thread") as thread:
            cli_update.maybe_update(["claude"], {})
        thread.assert_called_once()


class ImageLayoutTests(unittest.TestCase):
    """Belt and braces: the image's Claude Code layout is one the updater skips."""

    def test_a_project_style_npm_copy_outside_npm_root_is_left_alone(self) -> None:
        cli_update = _load("cli_update")
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "opt" / "coding-clis"
            package = prefix / "node_modules" / "@anthropic-ai" / "claude-code" / "bin"
            package.mkdir(parents=True)
            exe = package / "claude.exe"
            exe.write_text("#!/bin/sh\necho '2.1.357 (Claude Code)'\n")
            exe.chmod(0o755)
            link_dir = prefix / "node_modules" / ".bin"
            link_dir.mkdir()
            (link_dir / "claude").symlink_to(exe)
            npm_root = Path(tmp) / "data" / "home" / ".local" / "lib" / "node_modules"
            npm_root.mkdir(parents=True)
            env = {"HOME": str(Path(tmp) / "data"), "PATH": "/usr/bin:/bin"}
            with mock.patch.object(cli_update.shutil, "which", return_value="/usr/local/bin/npm"), \
                    mock.patch.object(cli_update, "_npm_answer", return_value=str(npm_root)) as npm:
                command = cli_update.update_command([str(link_dir / "claude")], env, "2.1.357")
            self.assertIsNone(command)  # skipped: no `claude update`, no npm install
            self.assertEqual([call.args[0][1:] for call in npm.call_args_list], [["root", "-g"]])  # never `npm view`
            # The PATH copy (/usr/local/bin/claude) is a plain link to the same binary: skipped too.
            usr_bin = Path(tmp) / "usr" / "local" / "bin"
            usr_bin.mkdir(parents=True)
            (usr_bin / "claude").symlink_to(exe)
            with mock.patch.object(cli_update.shutil, "which", return_value="/usr/local/bin/npm"), \
                    mock.patch.object(cli_update, "_npm_answer", return_value=str(npm_root)):
                self.assertIsNone(cli_update.update_command([str(usr_bin / "claude")], env, "2.1.357"))


if __name__ == "__main__":
    unittest.main()
