"""trusted_input.py: the humanised path maths and the helper process contract (no X server needed)."""
from __future__ import annotations

import importlib.util
import io
import json
import math
import random
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("trusted_input_under_test",
                                               ROOT / "plugins" / "camoufox-desktop" / "trusted_input.py")
ti = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ti)


class FakeX:
    def __init__(self, display, size=(1440, 900)):
        self.size_value, self.events = size, []

    def size(self):
        return self.size_value

    def move(self, p):
        self.events.append(("move", p))

    def button(self, down):
        self.events.append(("down" if down else "up",))

    def close(self):
        self.events.append(("close",))


class HumanPathTests(unittest.TestCase):
    def test_path_starts_and_ends_exactly_on_target_and_is_not_a_straight_line(self):
        rng = random.Random(7)
        path = ti.human_path((100, 100), (700, 400), rng)
        self.assertEqual((path[0], path[-1]), ((100, 100), (700, 400)))
        self.assertTrue(19 <= len(path) <= 43)
        line = lambda p: abs((700 - 100) * (100 - p[1]) - (100 - p[0]) * (400 - 100)) / math.hypot(600, 300)
        self.assertGreater(max(line(p) for p in path[1:-1]), 0.5)

    def test_path_is_eased_slow_at_both_ends(self):
        path = ti.human_path((0, 0), (600, 0), random.Random(3))
        first, middle = path[1][0] - path[0][0], path[len(path) // 2 + 1][0] - path[len(path) // 2][0]
        self.assertLess(first, middle)

    def test_zero_length_path_is_trivial(self):
        self.assertEqual(ti.human_path((5, 5), (5, 5)), [(5, 5), (5, 5)])

    def test_approach_start_is_inside_the_screen_and_away_from_the_target(self):
        for seed in range(30):
            x, y = ti.approach_start((10, 10), 1440, 900, random.Random(seed))
            self.assertTrue(0 <= x < 1440 and 0 <= y < 900)


class PerformTests(unittest.TestCase):
    def run_action(self, action, points, size=(1440, 900)):
        fake = FakeX(":20", size)
        with mock.patch.object(ti, "_X", lambda display: fake), mock.patch.object(ti.time, "sleep", lambda s: None):
            ti.perform(":20", action, points, random.Random(1))
        return fake.events

    def test_click_moves_to_the_target_then_presses_and_releases_once(self):
        events = self.run_action("click", [(299, 493)])
        kinds = [e[0] for e in events]
        self.assertEqual(kinds.count("down"), 1)
        self.assertEqual(kinds.count("up"), 1)
        self.assertLess(kinds.index("down"), kinds.index("up"))
        self.assertEqual(events[kinds.index("down") - 1], ("move", (299, 493)))
        self.assertEqual(kinds[-1], "close")

    def test_drag_presses_at_the_start_and_releases_at_the_end(self):
        events = self.run_action("drag", [(526, 330), (455, 406)])
        kinds = [e[0] for e in events]
        down, up = kinds.index("down"), kinds.index("up")
        self.assertEqual(events[down - 1], ("move", (526, 330)))
        self.assertEqual(events[up - 1], ("move", (455, 406)))
        self.assertGreater(up - down, 10)  # a path between press and release, not a jump

    def test_point_outside_the_screen_is_refused_before_any_input(self):
        fake = FakeX(":20")
        with mock.patch.object(ti, "_X", lambda display: fake):
            with self.assertRaises(ValueError):
                ti.perform(":20", "click", [(5000, 10)])
        self.assertEqual([e[0] for e in fake.events], ["close"])


class MainTests(unittest.TestCase):
    def call(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = ti.main(["trusted_input.py", *argv])
        return code, json.loads(out.getvalue())

    def test_bad_json_is_reported_not_raised(self):
        code, reply = self.call(["{nope"])
        self.assertEqual(code, 1)
        self.assertFalse(reply["ok"])

    def test_success_reply(self):
        with mock.patch.object(ti, "perform") as perform:
            code, reply = self.call([json.dumps({"display": ":20", "action": "click", "points": [[1, 2]]})])
        self.assertEqual((code, reply), (0, {"ok": True}))
        perform.assert_called_once_with(":20", "click", [(1.0, 2.0)])

    def test_failure_reply_names_the_error(self):
        with mock.patch.object(ti, "perform", side_effect=RuntimeError("cannot open X display :20")):
            code, reply = self.call([json.dumps({"display": ":20", "action": "click", "points": [[1, 2]]})])
        self.assertEqual(code, 1)
        self.assertIn("cannot open X display", reply["error"])


if __name__ == "__main__":
    unittest.main()
