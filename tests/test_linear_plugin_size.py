"""The Linear plugin was cut by about 3,000 lines in December 2026. This keeps it from growing back unnoticed."""
from pathlib import Path
import unittest

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "linear"
MAX_LINES = 13_600


class LinearPluginSizeTests(unittest.TestCase):
    def test_the_plugin_stays_within_its_size_limit(self):
        files = [path for path in PLUGIN.rglob("*.py") if "__pycache__" not in path.parts]
        self.assertGreater(len(files), 10, "the plugin moved: point this check at it")
        others = {path.name for path in PLUGIN.rglob("*") if path.is_file() and path.suffix not in (".py", ".md") and "__pycache__" not in path.parts}
        self.assertLessEqual(others, {"plugin.yaml"}, "code in another file type would not be counted")
        total = sum(len(path.read_text(encoding="utf-8").splitlines()) for path in files)
        self.assertLessEqual(total, MAX_LINES, f"plugins/linear has {total} lines of Python; the limit is {MAX_LINES}. "
                             "Remove code before adding more. Raising the limit is the owner's decision.")


if __name__ == "__main__":
    unittest.main()
