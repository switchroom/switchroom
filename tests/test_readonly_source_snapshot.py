"""The read-only source plugin's path checks, on their own. Runs without Hermes."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from readonly_source_cases import BoundaryCases, SnapshotCase


class SnapshotTests(BoundaryCases, SnapshotCase):
    pass


if __name__ == "__main__":
    unittest.main()
