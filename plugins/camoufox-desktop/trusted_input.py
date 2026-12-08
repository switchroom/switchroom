"""Real (OS-level) pointer input for the Camoufox window on the Bot Desktop.

Why: Cloudflare's managed-challenge checkbox ("Verify you are human" on a "Just a moment..." page) ignores
the mouse events Playwright injects into Firefox (Camofox's ``/click`` and ``/drag`` routes) and never ticks,
while the same click made through the X server passes. Same browser, same IP, same fingerprint: the page tells
injected input from device input. Moving the pointer through the X server's XTEST extension is device input.

Run as a script (``python -I trusted_input.py '<json>'``) so the X connection and its ``XAUTHORITY`` live in a
short-lived child process, never in the gateway. The module is stdlib only; the pure path maths is importable
for tests. The JSON request is ``{"display", "action": "click"|"drag", "points": [[x, y], ...]}`` in screen
pixels, and the child prints ``{"ok": true}`` or ``{"ok": false, "error": ...}``.
"""
from __future__ import annotations

import ctypes
import json
import math
import random
import sys
import time
from typing import Optional, Sequence

Point = tuple[float, float]


def _ease(t: float) -> float:
    return t * t * (3 - 2 * t)  # smoothstep: slow start, slow finish


def human_path(start: Point, end: Point, rng: Optional[random.Random] = None,
               min_steps: int = 18, max_steps: int = 42) -> list[Point]:
    """Points from start to end on a gently curved, eased path with a little hand jitter.
    The first point is the start and the last is exactly the end (the press and release land on target)."""
    rng = rng or random.Random()
    (x0, y0), (x1, y1) = start, end
    dist = math.hypot(x1 - x0, y1 - y0)
    if dist < 1:
        return [start, end]
    steps = max(min_steps, min(max_steps, int(dist / 12)))
    # One bow in the path, perpendicular to the line, up to ~6% of its length.
    nx, ny = -(y1 - y0) / dist, (x1 - x0) / dist
    bow = rng.uniform(-0.06, 0.06) * dist
    points: list[Point] = [start]
    for i in range(1, steps):
        t = _ease(i / steps)
        curve = math.sin(math.pi * i / steps) * bow
        jitter = 1.2 * math.sin(math.pi * i / steps)
        points.append((x0 + (x1 - x0) * t + nx * curve + rng.uniform(-jitter, jitter),
                       y0 + (y1 - y0) * t + ny * curve + rng.uniform(-jitter, jitter)))
    points.append(end)
    return points


def approach_start(end: Point, width: float, height: float, rng: Optional[random.Random] = None) -> Point:
    """Where a pointer plausibly comes from: a spot 150-400 px away, inside the screen."""
    rng = rng or random.Random()
    for _ in range(8):
        angle = rng.uniform(0, 2 * math.pi)
        r = rng.uniform(150, 400)
        x, y = end[0] + r * math.cos(angle), end[1] + r * math.sin(angle)
        if 0 <= x < width and 0 <= y < height:
            return (x, y)
    return (min(max(end[0] - 200, 0), width - 1), min(max(end[1] - 120, 0), height - 1))


class _X:
    def __init__(self, display: str):
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xtst = ctypes.CDLL("libXtst.so.6")
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XFlush.argtypes = [ctypes.c_void_p]
        self.x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.x11.XDisplayWidth.argtypes = self.x11.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                   ctypes.c_ulong]
        self.xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.dpy = self.x11.XOpenDisplay(display.encode())
        if not self.dpy:
            raise RuntimeError(f"cannot open X display {display}")

    def size(self) -> tuple[int, int]:
        return self.x11.XDisplayWidth(self.dpy, 0), self.x11.XDisplayHeight(self.dpy, 0)

    def move(self, p: Point) -> None:
        self.xtst.XTestFakeMotionEvent(self.dpy, -1, int(round(p[0])), int(round(p[1])), 0)
        self.x11.XFlush(self.dpy)

    def button(self, down: bool) -> None:
        self.xtst.XTestFakeButtonEvent(self.dpy, 1, 1 if down else 0, 0)
        self.x11.XFlush(self.dpy)

    def close(self) -> None:
        self.x11.XCloseDisplay(self.dpy)


def _walk(x: _X, path: Sequence[Point], total_s: float, rng: random.Random) -> None:
    gap = total_s / max(len(path) - 1, 1)
    for p in path:
        x.move(p)
        time.sleep(max(gap * rng.uniform(0.6, 1.4), 0.004))


def perform(display: str, action: str, points: Sequence[Point], rng: Optional[random.Random] = None) -> None:
    rng = rng or random.Random()
    x = _X(display)
    try:
        width, height = x.size()
        end = points[-1]
        for px, py in points:
            if not (0 <= px < width and 0 <= py < height):
                raise ValueError(f"point ({px:.0f}, {py:.0f}) is outside the {width}x{height} screen")
        if action == "click":
            start = approach_start(end, width, height, rng)
            x.move(start)
            time.sleep(rng.uniform(0.05, 0.15))
            _walk(x, human_path(start, end, rng), rng.uniform(0.35, 0.8), rng)
            time.sleep(rng.uniform(0.08, 0.22))   # settle on the target before pressing
            x.button(True)
            time.sleep(rng.uniform(0.05, 0.12))   # a real click is held for a moment
            x.button(False)
        elif action == "drag":
            start = approach_start(points[0], width, height, rng)
            x.move(start)
            time.sleep(rng.uniform(0.05, 0.15))
            _walk(x, human_path(start, points[0], rng), rng.uniform(0.3, 0.6), rng)
            time.sleep(rng.uniform(0.1, 0.2))
            x.button(True)
            time.sleep(rng.uniform(0.12, 0.25))   # grab, then pull
            _walk(x, human_path(points[0], end, rng, min_steps=24), rng.uniform(0.7, 1.3), rng)
            time.sleep(rng.uniform(0.1, 0.25))    # settle on the drop point
            x.button(False)
        else:
            raise ValueError(f"unknown action {action!r}")
    finally:
        x.close()


def main(argv: Sequence[str]) -> int:
    try:
        req = json.loads(argv[1])
        perform(str(req["display"]), str(req["action"]), [(float(a), float(b)) for a, b in req["points"]])
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps({"ok": True}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
