"""The read-only source plugin's path checks are a security boundary: every trick has one exact refusal.

Shared by test_readonly_source_snapshot.py (the checks alone, no Hermes) and
test_plugin_sdk_readonly_source.py (the same cases through the SDK tools).
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "readonly_source_snapshot", ROOT / "plugins" / "readonly-source" / "snapshot.py")
snapshot = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = snapshot
_SPEC.loader.exec_module(snapshot)

SECRET = "needle SECRET"

# (path argument, refusal) for a repository that exists.
REFUSED_PATHS = [
    ("../outside/secret.txt", "path_not_allowed"),
    ("sub/../../outside/secret.txt", "path_not_allowed"),
    ("sub/../a.txt", "path_not_allowed"),
    ("../demo-evil/secret.txt", "path_not_allowed"),
    ("../demo/a.txt", "path_not_allowed"),
    ("linkdir/../a.txt", "path_not_allowed"),
    ("..", "path_not_allowed"),
    (".", "path_not_allowed"),
    ("/", "path_not_allowed"),
    ("/etc/passwd", "path_not_allowed"),
    ("", "path_not_allowed"),
    (" ", "path_not_allowed"),
    (" a.txt", "path_not_allowed"),
    ("a.txt\n", "path_not_allowed"),
    ("a.txt\0", "path_not_allowed"),
    ("..\\outside\\secret.txt", "path_not_allowed"),
    (None, "path_not_allowed"),
    (5, "path_not_allowed"),
    (True, "path_not_allowed"),
    (["a.txt"], "path_not_allowed"),
    ({"a": 1}, "path_not_allowed"),
    ("link.txt", "symlink_not_allowed"),
    ("linkdir", "symlink_not_allowed"),
    ("linkdir/secret.txt", "symlink_not_allowed"),
    ("inlink.txt", "symlink_not_allowed"),
    ("dangling", "symlink_not_allowed"),
    ("loop", "symlink_not_allowed"),
    ("~/x", "not_found"),
    ("%2e%2e/outside/secret.txt", "not_found"),
    ("file:///etc/passwd", "not_found"),
    ("sub", "not_found"),
    ("missing.txt", "not_found"),
    ("pipe", "not_found"),
    ("big.txt", "file_too_large"),
    ("nul.bin", "binary_file"),
    ("latin.txt", "binary_file"),
]
REFUSED_REPOSITORIES = ["nope", "", "gone", "filer", "looped", "notstr", "blank", "Demo", "../demo", 5, True, ["demo"], {"demo": 1}]
REFUSED_LINES = [0, -1, 501, 10_000_001, 10**30, True, "5", "", 5.0, 1.5, [], {}]


def refusal(code: str) -> dict[str, object]:
    return {"ok": False, "error": code}


class SnapshotCase(unittest.TestCase):
    """A snapshot with files outside it, and links that try to reach them."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        demo = self.demo = self.base / "demo"
        (demo / "sub").mkdir(parents=True)
        (demo / "a.txt").write_text("hello\nNeedle here\n")
        (demo / "sub/b.py").write_text("".join(f"line {n}\n" for n in range(1, 601)))
        (demo / ".hermes-snapshot.json").write_text('{"needle": 1}')
        (demo / "big.txt").write_bytes(b"a" * (snapshot.MAX_FILE_BYTES + 1))
        (demo / "nul.bin").write_bytes(b"needle\0")
        (demo / "latin.txt").write_bytes(b"needle \xff")
        for outside in ("outside", "demo-evil"):
            (self.base / outside).mkdir()
            (self.base / outside / "secret.txt").write_text(SECRET)
        (demo / "link.txt").symlink_to(self.base / "outside/secret.txt")
        (demo / "linkdir").symlink_to(self.base / "outside")
        (demo / "inlink.txt").symlink_to(demo / "a.txt")
        (demo / "dangling").symlink_to(self.base / "nowhere")
        (demo / "loop").symlink_to(demo / "loop")
        os.mkfifo(demo / "pipe")
        (self.base / "rootloop").symlink_to(self.base / "rootloop")
        self.roots = {
            "demo": str(demo), "gone": str(self.base / "gone"), "filer": str(demo / "a.txt"),
            "looped": str(self.base / "rootloop"), "notstr": 5, "blank": "", "": str(self.base / "outside"),
        }

    def call(self, tool: str, arguments: dict[str, object]) -> object:
        source = snapshot.ReadonlySourceSnapshot(self.roots)
        if tool == "source_list":
            return source.list_files(arguments.get("repository"))
        if tool == "source_read":
            return source.read_file(arguments.get("repository"), arguments.get("path"),
                                    offset=arguments.get("offset"), limit=arguments.get("limit"))
        return source.search(arguments.get("query"), arguments.get("repository"))


class BoundaryCases:
    """The cases, run once against the path checks and once through the SDK tools."""

    def test_every_path_trick_keeps_its_own_refusal(self) -> None:
        for path, code in REFUSED_PATHS:
            with self.subTest(path=path):
                self.assertEqual(self.call("source_read", {"repository": "demo", "path": path}), refusal(code))

    def test_only_a_configured_folder_is_a_repository(self) -> None:
        for name in [*REFUSED_REPOSITORIES, None, str(self.demo)]:
            with self.subTest(repository=name):
                self.assertEqual(self.call("source_list", {"repository": name}), refusal("unknown_repository"))
                self.assertEqual(self.call("source_read", {"repository": name, "path": "a.txt"}),
                                 refusal("unknown_repository"))

    def test_line_ranges_are_whole_positive_numbers_within_the_limit(self) -> None:
        for value in REFUSED_LINES:
            for key in ("offset", "limit"):
                if key == "offset" and value == 501:
                    continue
                with self.subTest(key=key, value=value):
                    self.assertEqual(self.call("source_read", {"repository": "demo", "path": "a.txt", key: value}),
                                     refusal("invalid_line_range"))

    def test_missing_arguments_are_refused_by_name(self) -> None:
        self.assertEqual(self.call("source_list", {}), refusal("unknown_repository"))
        self.assertEqual(self.call("source_read", {"path": "a.txt"}), refusal("unknown_repository"))
        self.assertEqual(self.call("source_read", {"repository": "demo"}), refusal("path_not_allowed"))
        self.assertEqual(self.call("source_search", {}), refusal("empty_query"))

    def test_queries_are_nonempty_text_within_the_limit(self) -> None:
        for query, code in (("", "empty_query"), (" \n", "empty_query"), (5, "empty_query"), (["x"], "empty_query"),
                            ("q" * 257, "query_too_long")):
            with self.subTest(query=query):
                self.assertEqual(self.call("source_search", {"query": query}), refusal(code))

    def test_listing_and_search_never_follow_a_link_out(self) -> None:
        listed = self.call("source_list", {"repository": "demo"})
        self.assertEqual(listed["files"], ["a.txt", "big.txt", "latin.txt", "nul.bin", "sub/b.py"])
        found = self.call("source_search", {"query": "NEEDLE"})
        self.assertEqual(found["matches"], [{"repository": "demo", "path": "a.txt", "line": 2, "text": "Needle here"}])
        self.assertEqual(self.call("source_search", {"query": "SECRET"})["matches"], [])

    def test_an_allowed_file_is_read_in_numbered_lines(self) -> None:
        self.assertEqual(
            self.call("source_read", {"repository": "demo", "path": "sub/b.py", "offset": 599, "limit": 5}),
            {"ok": True, "repository": "demo", "path": "sub/b.py", "start_line": 599, "end_line": 600,
             "total_lines": 600, "content": "599|line 599\n600|line 600"})
        self.assertEqual(self.call("source_read", {"repository": "demo", "path": "sub/b.py"})["end_line"], 200)

    def test_nothing_is_served_while_the_snapshot_is_being_replaced(self) -> None:
        (self.demo / ".hermes-publishing").touch()
        for tool, arguments in (("source_list", {}), ("source_read", {"path": "a.txt"}), ("source_search", {"query": "x"})):
            with self.subTest(tool=tool):
                self.assertEqual(self.call(tool, {"repository": "demo", **arguments}), refusal("snapshot_updating"))
