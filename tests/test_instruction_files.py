"""Instruction files: one AGENTS.md per directory, CLAUDE.md and AGENT.md as symlinks to it."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
TARGET = "AGENTS.md"
LINKS = ("CLAUDE.md", "AGENT.md")
# Instruction files for other tools: the single AGENTS.md is the only one allowed.
FORBIDDEN = {
    "switchroom.md", "gemini.md", "copilot.md", "qwen.md", ".cursorrules",
    ".windsurfrules", ".clinerules", ".aider.conf.yml", "copilot-instructions.md",
}
FORBIDDEN_DIRS = {".cursor", ".windsurf", ".clinerules"}


def tracked(root: Path) -> list[tuple[str, str]]:
    """(mode, path) for every tracked file, from the index."""
    out = subprocess.check_output(["git", "-C", str(root), "ls-files", "-s", "-z"], text=True)
    entries = []
    for record in filter(None, out.split("\0")):
        meta, path = record.split("\t", 1)
        entries.append((meta.split()[0], path))
    return entries


def violations(root: Path) -> list[str]:
    entries = tracked(root)
    paths = {path for _, path in entries}
    problems: list[str] = []
    for mode, path in entries:
        pure = PurePosixPath(path)
        name = pure.name
        directory = str(pure.parent)
        sibling = (pure.parent / TARGET).as_posix()
        if name in LINKS:
            if mode != "120000":
                problems.append(f"{path}: must be a symlink (git mode 120000), found {mode}")
            else:
                target = os.readlink(root / path)
                if target != TARGET:
                    problems.append(f"{path}: symlink target must be exactly {TARGET}, found {target!r}")
            if sibling not in paths:
                problems.append(f"{path}: orphan, {directory}/ has no {TARGET}")
        elif name.lower() in FORBIDDEN or FORBIDDEN_DIRS & set(pure.parts[:-1]):
            problems.append(f"{path}: other tools' instruction files are not allowed; use {TARGET}")
    return problems


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.test",
                    *args], check=True, capture_output=True)


class InstructionFileTests(unittest.TestCase):
    def repo(self, files: dict[str, str], links: dict[str, str] | None = None) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        git(root, "init", "-q")
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        for rel, target in (links or {}).items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, root / rel)
        git(root, "add", "-A")
        return root

    def test_this_repository_follows_the_rule(self) -> None:
        self.assertEqual(violations(ROOT), [])
        self.assertTrue(any(path == TARGET for _, path in tracked(ROOT)))

    def test_correct_layout_passes(self) -> None:
        root = self.repo({"AGENTS.md": "x", "sub/AGENTS.md": "y"},
                         {"CLAUDE.md": "AGENTS.md", "AGENT.md": "AGENTS.md", "sub/CLAUDE.md": "AGENTS.md"})
        self.assertEqual(violations(root), [])

    def test_regular_file_is_rejected(self) -> None:
        root = self.repo({"AGENTS.md": "x", "CLAUDE.md": "@AGENTS.md\n"})
        self.assertEqual(len(violations(root)), 1)
        self.assertIn("CLAUDE.md: must be a symlink", violations(root)[0])

    def test_wrong_target_is_rejected(self) -> None:
        root = self.repo({"AGENTS.md": "x", "other.md": "z"}, {"CLAUDE.md": "other.md", "AGENT.md": "./AGENTS.md"})
        text = "\n".join(violations(root))
        self.assertIn("CLAUDE.md: symlink target must be exactly AGENTS.md", text)
        self.assertIn("AGENT.md: symlink target must be exactly AGENTS.md", text)

    def test_orphan_is_rejected(self) -> None:
        root = self.repo({"AGENTS.md": "x"}, {"sub/CLAUDE.md": "AGENTS.md"})
        self.assertIn("sub/CLAUDE.md: orphan", "\n".join(violations(root)))

    def test_other_tools_instruction_files_are_rejected(self) -> None:
        root = self.repo({"AGENTS.md": "x", "SWITCHROOM.md": "a", "sub/GEMINI.md": "b", ".cursorrules": "c",
                          ".github/copilot-instructions.md": "d", "README.md": "ok"})
        problems = violations(root)
        self.assertEqual(len(problems), 4, problems)

    def test_untouched_docs_are_not_flagged(self) -> None:
        root = self.repo({"AGENTS.md": "x", "docs/guide.md": "a", "skills/demo/SKILL.md": "b"})
        self.assertEqual(violations(root), [])


if __name__ == "__main__":
    unittest.main()
