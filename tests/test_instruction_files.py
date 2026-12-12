"""One instruction file per directory: AGENTS.md, with CLAUDE.md and AGENT.md as symlinks to it.

Rule (12 Dec 2026): any AGENTS.md is the single instruction file. A CLAUDE.md or AGENT.md
beside it is a relative symlink whose target is exactly ``AGENTS.md``, committed as git mode
120000. No other instruction file name may exist. The guard reads ``git ls-files``, so it
judges what is committed, not what happens to be in a working tree.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYMLINK_NAMES = ('CLAUDE.md', 'AGENT.md')
FORBIDDEN_NAMES = ('SWITCHROOM.md', 'GEMINI.md', '.cursorrules', 'copilot-instructions.md',
                   'AGENTS.override.md')

ROOT_LINKS = {'CLAUDE.md': 'AGENTS.md', 'AGENT.md': 'AGENTS.md'}


def git(repo, *args):
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return result.stdout


def violations(repo):
    """Every way the committed tree breaks the single-instruction-file rule."""
    found = []
    entries = {}
    for line in git(repo, 'ls-files', '-s', '-z').split('\0'):
        if line:
            meta, path = line.split('\t', 1)
            entries[path] = (meta.split()[0], meta.split()[1])
    for path, (mode, blob) in sorted(entries.items()):
        name = Path(path).name
        if name in FORBIDDEN_NAMES:
            found.append(f'{path}: forbidden instruction file; put the content in AGENTS.md')
        if name not in SYMLINK_NAMES:
            continue
        if mode != '120000':
            found.append(f'{path}: mode {mode}, must be a symlink (120000) to AGENTS.md')
        else:
            target = git(repo, 'cat-file', 'blob', blob)
            if target != 'AGENTS.md':
                found.append(f'{path}: link target {target!r}, must be exactly \'AGENTS.md\'')
        sibling = str(Path(path).with_name('AGENTS.md'))
        if sibling not in entries:
            found.append(f'{path}: orphan, {sibling} is not committed')
    for path in sorted(entries):
        if Path(path).name != 'AGENTS.md':
            continue
        for name in SYMLINK_NAMES:
            link = str(Path(path).with_name(name))
            if link not in entries:
                found.append(f'{link}: missing, {path} needs a committed symlink to it')
    return found


def make_repo(files, links=()):
    """A throwaway git repo with `files` {path: text} and `links` {path: target} committed."""
    tmp = tempfile.TemporaryDirectory()
    repo = Path(tmp.name)
    git(repo, 'init', '-q')
    for rel, text in dict(files).items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    for rel, target in dict(links).items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, repo / rel)
    git(repo, 'add', '-A')
    return tmp, repo


class InstructionFileGuardTests(unittest.TestCase):
    def test_repository_has_one_instruction_file_per_directory(self):
        self.assertEqual(violations(ROOT), [])

    def test_repository_keeps_the_root_and_plugin_symlinks(self):
        for directory in ('', 'plugins/claude-subscription-directsdk/'):
            for name in SYMLINK_NAMES:
                with self.subTest(path=directory + name):
                    path = ROOT / directory / name
                    self.assertTrue(path.is_symlink())
                    self.assertEqual(os.readlink(path), 'AGENTS.md')
            self.assertTrue((ROOT / directory / 'AGENTS.md').is_file())


class InstructionFileGuardSelfTests(unittest.TestCase):
    def check(self, files, links=(), expect=(), fill=True):
        links = dict(links)
        if fill:  # keep the root pair complete so each case isolates one violation
            for name in SYMLINK_NAMES:
                if name not in files and name not in links:
                    links[name] = 'AGENTS.md'
        tmp, repo = make_repo(files, links)
        with tmp:
            found = violations(repo)
        if not expect:
            self.assertEqual(found, [])
        for needle in expect:
            self.assertTrue(any(needle in item for item in found), (needle, found))
        if expect:
            self.assertEqual(len(found), len(expect), found)

    def test_valid_layout_passes(self):
        self.check({'AGENTS.md': 'x', 'sub/AGENTS.md': 'y'},
                   {'CLAUDE.md': 'AGENTS.md', 'AGENT.md': 'AGENTS.md',
                    'sub/CLAUDE.md': 'AGENTS.md', 'sub/AGENT.md': 'AGENTS.md'})

    def test_missing_symlink_is_rejected(self):
        self.check({'AGENTS.md': 'x'}, {'AGENT.md': 'AGENTS.md'}, expect=('CLAUDE.md: missing',), fill=False)
        self.check({'AGENTS.md': 'x'}, {'CLAUDE.md': 'AGENTS.md'}, expect=('AGENT.md: missing',), fill=False)
        self.check({'AGENTS.md': 'x', 'sub/AGENTS.md': 'y'},
                   {'CLAUDE.md': 'AGENTS.md', 'AGENT.md': 'AGENTS.md'},
                   expect=('sub/CLAUDE.md: missing', 'sub/AGENT.md: missing'), fill=False)

    def test_regular_file_is_rejected(self):
        self.check({'AGENTS.md': 'x', 'CLAUDE.md': '@AGENTS.md'}, expect=('CLAUDE.md: mode 100644',))
        self.check({'AGENTS.md': 'x', 'AGENT.md': 'x'}, expect=('AGENT.md: mode 100644',))

    def test_wrong_target_is_rejected(self):
        self.check({'AGENTS.md': 'x', 'other.md': 'y'}, {'CLAUDE.md': 'other.md'},
                   expect=("link target 'other.md'",))
        self.check({'AGENTS.md': 'x'}, {'CLAUDE.md': './AGENTS.md'}, expect=("link target './AGENTS.md'",))
        self.check({'AGENTS.md': 'x'}, {'AGENT.md': '/abs/AGENTS.md'}, expect=("link target '/abs/AGENTS.md'",))

    def test_orphan_without_sibling_agents_is_rejected(self):
        self.check({'AGENTS.md': 'x', 'sub/keep': ''}, {**ROOT_LINKS, 'sub/CLAUDE.md': 'AGENTS.md'},
                   expect=('sub/CLAUDE.md: orphan',))

    def test_other_instruction_files_are_rejected(self):
        for name in FORBIDDEN_NAMES:
            with self.subTest(name=name):
                self.check({'AGENTS.md': 'x', 'pkg/' + name: 'rules'}, ROOT_LINKS, expect=('pkg/' + name + ': forbidden',))

    def test_uncommitted_working_tree_files_are_ignored(self):
        tmp, repo = make_repo({'AGENTS.md': 'x'}, ROOT_LINKS)
        with tmp:
            (repo / 'stray').mkdir()
            (repo / 'stray/CLAUDE.md').write_text('stray')
            self.assertEqual(violations(repo), [])


class PublicTreeVerifierTests(unittest.TestCase):
    """scripts/verify-public-tree.py allows only the instruction symlinks and no other symlink."""

    def verify(self, files, links):
        tmp, repo = make_repo(files, links)
        with tmp:
            (repo / 'scripts').mkdir(exist_ok=True)
            (repo / 'scripts/verify-public-tree.py').write_text(
                (ROOT / 'scripts/verify-public-tree.py').read_text(encoding='utf-8'), encoding='utf-8')
            git(repo, 'add', '-A')
            result = subprocess.run(['python3', 'scripts/verify-public-tree.py'], cwd=repo,
                                    capture_output=True, text=True)
        return result.returncode, result.stdout

    def test_instruction_symlinks_pass(self):
        code, out = self.verify({'AGENTS.md': 'x'}, {'CLAUDE.md': 'AGENTS.md', 'AGENT.md': 'AGENTS.md'})
        self.assertEqual(code, 0, out)

    def test_other_symlinks_still_need_review(self):
        for links in ({'notes.md': 'AGENTS.md'}, {'CLAUDE.md': 'elsewhere.md'}, {'CLAUDE.md': '../AGENTS.md'}):
            with self.subTest(links=links):
                code, out = self.verify({'AGENTS.md': 'x', 'elsewhere.md': 'y'}, links)
                self.assertNotEqual(code, 0)
                self.assertIn('symlink requires review: ' + next(iter(links)), out)

    def test_orphan_instruction_symlink_still_needs_review(self):
        code, out = self.verify({'README.md': 'x'}, {'CLAUDE.md': 'AGENTS.md'})
        self.assertNotEqual(code, 0)
        self.assertIn('symlink requires review: CLAUDE.md', out)


if __name__ == '__main__':
    unittest.main()
