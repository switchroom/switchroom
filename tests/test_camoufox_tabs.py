"""camoufox-desktop keeps the agent and the human on the same Camoufox tab (HF-826).

camofox-browser registers every popup as a managed tab in the opener's session group, but the
vendored camofox plugin tracks one tab per task and never moves to a popup. These tests drive the
plugin's real middleware, hooks and browser_tabs tool against a stand-in camofox-browser server on
loopback (``GET /tabs``, ``POST /tabs/<id>/evaluate|activate``, ``DELETE /tabs/<id>``) and a stand-in
for the camofox plugin's session map, the shape the real plugin keeps (``camofox_client._sessions``).
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
from tests.camoufox_sdk_fixture import Driver

_spec = importlib.util.spec_from_file_location("camoufox_desktop_tab_test_helpers",
                                               ROOT / "tests" / "test_camoufox_desktop_plugin.py")
helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helpers)

USER, KEY, TASK = "hermes-agent", "task_chat1", "chat1"
PW = "hunter2-pw"
CAMOFOX_TOOLSETS = {name: "camofox" for name in (
    "browser_navigate", "browser_snapshot", "browser_console", "browser_vision", "browser_get_images",
    "browser_click", "browser_type", "browser_press", "browser_tabs", "browser_click_at", "browser_drag")}


class FakeCamofox:
    """camofox-browser stand-in: ordered tabs (tabId, listItemId, url, title), per-tab password-scan
    answers; records evaluates, activations and closes."""

    def __init__(self):
        self.tabs: list[dict] = []
        self.scan: dict[str, list[str]] = {}
        self.evaluated: list[tuple[str, str]] = []
        self.activated: list[str] = []
        self.clicked: list = []
        self.dragged: list = []
        self.closed: list[str] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parts = urlsplit(self.path)
                user = parse_qs(parts.query).get("userId", [""])[0]
                if parts.path == "/tabs":
                    return self._send(200, {"running": True, "tabs": [dict(t) for t in fake.tabs
                                                                      if t.get("user", USER) == user]})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                _, _, tab, route = self.path.split("/")[:4]
                if not any(t["tabId"] == tab for t in fake.tabs):
                    return self._send(404, {"error": "Tab not found"})
                if route == "activate":
                    fake.activated.append(tab)
                    return self._send(200, {"ok": True, "tabId": tab})
                if route == "drag":
                    fake.dragged.append((tab, body))
                    return self._send(200, {"ok": True})
                if route == "click":
                    fake.clicked.append((tab, body))
                    return self._send(200, {"ok": True})
                expression = body.get("expression", "")
                fake.evaluated.append((tab, expression))
                if "password" in expression:
                    return self._send(200, {"ok": True, "result": json.dumps(
                        {"values": fake.scan.get(tab, []), "opaque": False})})
                return self._send(200, {"ok": True, "result": 0})

            def do_DELETE(self):
                tab = urlsplit(self.path).path.split("/")[2]
                fake.closed.append(tab)
                fake.tabs = [t for t in fake.tabs if t["tabId"] != tab]
                return self._send(200, {"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, tab, key=KEY, url="https://x.test/", title="", user=USER):
        self.tabs.append({"tabId": tab, "listItemId": key, "url": url, "title": title, "user": user})

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def fake_camofox_plugin(sessions: dict, fetch=None):
    client = types.ModuleType("plugins.camofox.camofox_client")
    client._sessions = sessions
    client._session_key = lambda task_id: ("home", task_id or "default")
    client.get_session = lambda task_id: sessions.setdefault(
        ("home", task_id or "default"), {"user_id": USER, "tab_id": None, "session_key": f"task_{task_id}"})
    tools = types.ModuleType("plugins.camofox.camofox_tools")
    tools._fetch_snapshot = fetch or (lambda session: {"snapshot": "", "element_count": 0})
    return {"plugins.camofox.camofox_client": client, "plugins.camofox.camofox_tools": tools}


class TabTests(Driver, unittest.TestCase):
    def setUp(self):
        self.camofox = FakeCamofox()
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home), "CAMOFOX_URL": self.camofox.url,
                                                "CAMOFOX_CHECKPOINT_SECONDS": "0", "CAMOFOX_KEEPALIVE_SECONDS": "0",
                                                "CAMOFOX_API_KEY": "k" * 64}, clear=False)
        self.env.start()
        os.environ.pop("CAMOFOX_USER_ID", None)
        self.toolsets = mock.patch.dict(helpers.FakeRegistry.TOOLSETS, CAMOFOX_TOOLSETS)
        self.toolsets.start()
        self.plugin, self.lease, _, self.patcher = helpers.load_plugin(self.home)
        self.tabs = sys.modules[self.plugin.__name__ + ".tabs"]
        self.session = {"user_id": USER, "tab_id": "t1", "session_key": KEY}
        self.sessions = {("home", TASK): self.session}
        self.snapshots: list[tuple[str, int]] = []
        self.front: list[str] = []
        self.front_real = self.tabs.front_window_titles
        self.front_patch = mock.patch.object(self.tabs, "front_window_titles", lambda: list(self.front))
        self.front_patch.start()
        self.modules = mock.patch.dict(sys.modules, fake_camofox_plugin(self.sessions, self._fetch))
        self.modules.start()
        self.camofox.add("t1", url="https://x.test/start", title="Start")

    def tearDown(self):
        self.front_patch.stop()
        self.modules.stop()
        self.patcher.stop()
        self.toolsets.stop()
        self.env.stop()
        self.tmp.cleanup()
        self.camofox.close()

    def _fetch(self, session):
        text, count, *following = self.snapshots.pop(0) if self.snapshots else ("", 0)
        return {"snapshot": text, "element_count": count, **({"next_offset": following[0]} if following else {})}

    def run_tool(self, tool_name, result, effect=None, task_id=TASK):
        calls = []

        def next_call(payload=None):
            calls.append(payload)
            if effect:
                effect()
            return result
        out = self.run_wrapper(tool_name, next_call, task_id=task_id)
        self.assertEqual(len(calls), 1, "the tool must run exactly once")
        return out

    def hand_off(self, reply, action, reason="", task_id=TASK):
        """``screen_handoff`` with the handoff itself answered by ``reply``: (its result, the reason it was given)."""
        with mock.patch.object(self.plugin.handoff, "handle", return_value=json.dumps(reply)) as handle:
            out = self.call_tool("screen_handoff", {"action": action, "reason": reason}, task_id=task_id)
        return out, handle.call_args.args[1]

    # ---- popup follow ----

    def test_a_click_that_opens_a_popup_moves_the_tools_to_it(self):
        out = self.run_tool("browser_click", json.dumps({"success": True, "clicked": "e3", "url": ""}),
                               effect=lambda: self.camofox.add("t2", url="https://x.test/guest"))
        data = json.loads(out)
        self.assertEqual(data["popup_opened"], {"tab_id": "t2", "url": "https://x.test/guest", "opener_tab_id": "t1"})
        self.assertIn("browser_snapshot", data["tab_note"])
        self.assertEqual(self.session["tab_id"], "t2")

    def test_a_popup_registered_just_after_the_click_answers_is_still_followed(self):
        def late():
            threading.Timer(0.15, lambda: self.camofox.add("t2", url="https://x.test/late")).start()
        out = self.run_tool("browser_console", json.dumps({"success": True, "result": None}), effect=late)
        self.assertEqual(json.loads(out)["popup_opened"]["tab_id"], "t2")
        self.assertEqual(self.session["tab_id"], "t2")

    def test_no_popup_leaves_the_result_and_the_tab_alone(self):
        raw = json.dumps({"success": True, "typed": "abc", "element": "e1"})
        out = self.run_tool("browser_type", raw)
        self.assertEqual(out, raw)
        self.assertEqual(self.session["tab_id"], "t1")

    def test_another_sessions_tab_and_a_human_ctrl_t_tab_are_not_followed(self):
        def others():
            self.camofox.add("tX", key="task_otherchat")
            self.camofox.add("tY", key="desktop")
        raw = json.dumps({"success": True, "pressed": "Enter"})
        out = self.run_tool("browser_press", raw, effect=others)
        self.assertEqual(out, raw)
        self.assertEqual(self.session["tab_id"], "t1")

    def test_several_new_tabs_follow_the_newest_and_name_the_rest(self):
        def many():
            self.camofox.add("t2")
            self.camofox.add("t3")
        data = json.loads(self.run_tool("browser_click", json.dumps({"success": True}), effect=many))
        self.assertEqual(data["popup_opened"]["tab_id"], "t3")
        self.assertEqual(data["popup_opened"]["other_new_tab_ids"], ["t2"])

    def test_a_tool_that_cannot_open_tabs_is_not_diffed(self):
        raw = json.dumps({"success": True, "scrolled": "down"})
        self.assertEqual(self.run_tool("browser_scroll", raw, effect=lambda: self.camofox.add("t2")), raw)
        self.assertEqual(self.session["tab_id"], "t1")

    # ---- the password scrub scans only the tracked tab ----

    def test_the_scrub_scans_the_tracked_tab_only_so_orphans_can_idle_out(self):
        self.camofox.add("orphan", url="https://x.test/orphan")
        self.camofox.scan["t1"] = [PW]
        out = self.run_tool("browser_snapshot", json.dumps(
            {"success": True, "snapshot": f"- textbox [e2]: {PW}", "element_count": 1}))
        self.assertNotIn(PW, out)
        scanned = {tab for tab, expr in self.camofox.evaluated if "password" in expr}
        self.assertEqual(scanned, {"t1"})

    def test_a_followed_popup_and_its_opener_are_both_scanned(self):
        self.camofox.scan["t1"] = [PW]
        out = self.run_tool("browser_console", json.dumps({"success": True, "result": PW}),
                               effect=lambda: self.camofox.add("t2"))
        self.assertNotIn(PW, out)
        self.assertEqual({tab for tab, expr in self.camofox.evaluated if "password" in expr}, {"t1", "t2"})

    # ---- empty first snapshot ----

    def test_an_empty_first_snapshot_is_reread_until_the_page_renders(self):
        self.snapshots = [("", 0), ('- button "Book" [e1]', 1, 900)]
        with mock.patch.object(self.tabs, "SNAPSHOT_POLL_SECONDS", 0.01):
            out = self.run_tool("browser_navigate", json.dumps(
                {"success": True, "url": "https://x.test/lwc", "title": "", "snapshot": "", "element_count": 0}))
        data = json.loads(out)
        self.assertEqual(data["element_count"], 1)
        self.assertIn("Book", data["snapshot"])
        self.assertIn("snapshot_wait_ms", data)
        self.assertEqual(data["next_offset"], 900, "a long page keeps its continuation")

    def test_the_wait_is_bounded_and_a_settled_text_page_stops_early(self):
        with mock.patch.object(self.tabs, "SNAPSHOT_POLL_SECONDS", 0.01):
            started = __import__("time").monotonic()
            self.tabs.settle_snapshot(TASK, json.dumps({"success": True, "snapshot": "", "element_count": 0}),
                                      budget=0.3)
            self.assertLess(__import__("time").monotonic() - started, 1.5)
            self.snapshots = [("- paragraph: Closed today", 0)] * 5
            out = self.tabs.settle_snapshot(TASK, json.dumps(
                {"success": True, "snapshot": "- paragraph: Closed today", "element_count": 0}), budget=5)
        self.assertEqual(len(self.snapshots), 3, "two equal reads end the wait")
        self.assertEqual(json.loads(out)["element_count"], 0)

    def test_a_page_with_elements_is_not_polled(self):
        raw = json.dumps({"success": True, "snapshot": "- link [e1]", "element_count": 1})
        self.snapshots = [("x", 0)]
        self.assertEqual(self.tabs.settle_snapshot(TASK, raw), raw)
        self.assertEqual(len(self.snapshots), 1)

    # ---- hand-back ----

    def test_hand_back_adopts_the_tab_the_human_left_focused(self):
        self.camofox.add("t2", url="https://x.test/guest-details", title="Guest details")
        self.front = ["Guest details", "Start"]
        self.lease.take_over()
        self.before_tool("browser_click", {"ref": "e1"}, session_id="s1", task_id=TASK)
        self.lease.hand_back()
        with mock.patch.object(self.plugin, "_checkpoint_async"):
            note = self.turn_note("s1")
        self.assertIn("now on https://x.test/guest-details", note)
        self.assertIn("no longer apply", note)
        self.assertEqual(self.session["tab_id"], "t2")
        # Told at hand-back: the next action runs normally instead of being refused.
        raw = json.dumps({"success": True})
        self.assertEqual(self.run_tool("browser_click", raw), raw)

    def test_with_no_camoufox_window_of_ours_in_front_the_groups_newest_tab_is_adopted(self):
        self.camofox.add("t2", url="https://x.test/popup", title="Popup")
        self.camofox.add("tX", key="task_other", url="https://x.test/other", title="Other")
        self.front = ["Other", "Somebody's Ctrl+T tab"]
        self.assertEqual(self.tabs.adopt_focused_tab(TASK),
                         {"url": "https://x.test/popup", "tab_id": "t2", "switched": True})

    def test_a_title_shared_by_several_tabs_keeps_the_tracked_one(self):
        self.camofox.tabs[0]["title"] = "Booking"
        self.camofox.add("t2", title="Booking")
        self.front = ["Booking"]
        self.assertEqual(self.tabs.adopt_focused_tab(TASK)["tab_id"], "t1")

    def test_front_windows_come_from_the_window_manager(self):
        # Page JavaScript cannot tell (Playwright emulates focus); the window manager's focused window
        # and stacking order can. The fake xprop answers what a Bot Desktop showed in the HF-826 probe.
        replies = {
            ("-root", "_NET_ACTIVE_WINDOW", "_NET_CLIENT_LIST_STACKING"):
                "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x180024d, 0x0\n"
                "_NET_CLIENT_LIST_STACKING(WINDOW): window id # 0x80002c, 0xc00002, 0x180021f, 0x180024d, 0x600003\n",
            ("-id", "0x180024d", "_NET_WM_NAME"): '_NET_WM_NAME(UTF8_STRING) = "Guest \\"form\\" — Camoufox"\n',
            ("-id", "0x180021f", "_NET_WM_NAME"): '_NET_WM_NAME(UTF8_STRING) = "Opener — Camoufox"\n',
            ("-id", "0xc00002", "_NET_WM_NAME"): '_NET_WM_NAME(UTF8_STRING) = "about:blank - Chromium"\n',
            ("-id", "0x80002c", "_NET_WM_NAME"): '_NET_WM_NAME(UTF8_STRING) = "Desktop"\n',
            ("-id", "0x600003", "_NET_WM_NAME"): '_NET_WM_NAME(UTF8_STRING) = "xfce4-panel"\n',
        }
        runtime = sys.modules["bots.desktop"].runtime
        runtime.env = {"DISPLAY": ":20", "XAUTHORITY": "/x/Xauthority"}
        with mock.patch.object(self.tabs, "_xprop", side_effect=lambda env, *a: replies.get(a, "")), \
                mock.patch.object(self.tabs.shutil, "which", return_value="/usr/bin/xprop"):
            self.assertEqual(self.front_real(), ['Guest "form"', "Opener"])
        runtime.env = {}
        self.assertEqual(self.front_real(), [])  # screen down: nothing to read

    def test_hand_back_on_the_same_tab_just_names_it(self):
        self.camofox.add("t2", url="https://x.test/older-popup", title="Older")
        self.front = ["Start", "Older"]
        self.before_tool("screen_handoff", {"action": "link"}, session_id="s1", task_id=TASK)
        self.lease.take_over()
        self.lease.hand_back()
        with mock.patch.object(self.plugin, "_checkpoint_async"):
            note = self.turn_note("s1")
        self.assertIn("now on https://x.test/start", note)
        self.assertNotIn("no longer apply", note)

    def test_an_unannounced_take_over_is_caught_on_the_next_action(self):
        self.run_tool("browser_snapshot", json.dumps({"success": True, "snapshot": "", "element_count": 0}))
        self.camofox.add("t2", url="https://x.test/where-they-went", title="Where")
        self.front = ["Where"]
        self.lease.take_over()
        self.lease.hand_back()
        calls = []
        out = self.run_wrapper("browser_click", lambda: calls.append(1), task_id=TASK)
        self.assertEqual(calls, [], "an input action with a ref from the old tab must not run")
        self.assertEqual(json.loads(out)["code"], "tab_changed_after_takeover")
        self.assertIn("where-they-went", out)
        self.assertEqual(self.session["tab_id"], "t2")

    # ---- keep-alive and session end ----

    def test_tabs_are_kept_alive_only_while_a_human_holds_the_screen(self):
        self.camofox.add("t2")
        self.camofox.add("tX", key="desktop")
        self.assertEqual(self.tabs.keepalive_once(), "agent")
        self.assertEqual(self.camofox.evaluated, [])
        self.lease.take_over()
        self.assertEqual(self.tabs.keepalive_once(), "kept 2")
        self.assertEqual({tab for tab, _ in self.camofox.evaluated}, {"t1", "t2"})

    def test_session_end_closes_the_groups_untracked_tabs(self):
        self.camofox.add("t2")
        self.camofox.add("t3")
        self.camofox.add("tX", key="task_other")
        self.before_tool("browser_snapshot", {}, session_id="s1", task_id=TASK)
        self.run_tool("browser_snapshot", json.dumps({"success": True, "snapshot": "x", "element_count": 1}))
        self.sessions.clear()  # the camofox plugin's own finalize hook may run first
        self.fire("session.close", session_id="s1")
        self.assertEqual(sorted(self.camofox.closed), ["t2", "t3"])

    def test_turn_end_closes_agent_popups_no_longer_used_but_keeps_the_opener_and_human_tabs(self):
        for new in ("t2", "t3", "t4"):  # each click opens a popup from the tab before it
            self.run_tool("browser_click", json.dumps({"success": True}), effect=lambda new=new: self.camofox.add(new))
        self.camofox.add("tH")  # a tab a human opened from the agent's page (never followed)
        self.assertEqual(self.session["tab_id"], "t4")
        self.fire("turn.end", session_id="s1", task_id=TASK)
        self.assertEqual(self.camofox.closed, ["t2"])  # t4 tracked, t3 its opener, t1 and tH not agent popups
        self.fire("turn.end", session_id="s1", task_id=TASK)
        self.assertEqual(self.camofox.closed, ["t2"])

    def test_turn_end_keeps_popups_while_waiting_for_a_human(self):
        self.run_tool("browser_click", json.dumps({"success": True}), effect=lambda: self.camofox.add("t2"))
        self.run_tool("browser_click", json.dumps({"success": True}), effect=lambda: self.camofox.add("t3"))
        self.before_tool("screen_handoff", {"action": "link"}, session_id="s1", task_id=TASK)
        self.fire("turn.end", session_id="s1", task_id=TASK)
        self.lease.take_over()
        self.fire("turn.end", session_id="other", task_id=TASK)
        self.assertEqual(self.camofox.closed, [])

    def test_session_end_closes_nothing_while_a_human_holds_the_screen(self):
        self.camofox.add("t2")
        self.lease.take_over()
        self.fire("session.close", session_id=TASK)
        self.assertEqual(self.camofox.closed, [])

    # ---- browser_tabs ----

    def tabs_tool(self, **args):
        return json.loads(self.call_tool("browser_tabs", args, task_id=TASK))

    def test_list_shows_only_this_sessions_tabs(self):
        self.camofox.add("t2", url="https://x.test/popup", title="Popup")
        self.camofox.add("tX", key="task_other")
        self.camofox.add("tZ", user="someone-else")
        listed = self.tabs_tool(action="list")
        self.assertEqual([t["tab_id"] for t in listed["tabs"]], ["t1", "t2"])
        self.assertEqual(listed["current_tab_id"], "t1")
        self.assertTrue(listed["tabs"][0]["current"])

    def test_switch_moves_the_tools_and_brings_the_tab_to_front(self):
        self.camofox.add("t2")
        out = self.tabs_tool(action="switch", tab_id="t2")
        self.assertTrue(out["success"])
        self.assertEqual(self.session["tab_id"], "t2")
        self.assertEqual(self.camofox.activated, ["t2"])
        self.assertFalse(self.tabs_tool(action="switch", tab_id="tX")["success"])  # not ours
        self.camofox.add("tX", key="task_other")
        self.assertFalse(self.tabs_tool(action="switch", tab_id="tX")["success"])
        self.assertEqual(self.session["tab_id"], "t2")

    def test_close_closes_own_tabs_and_falls_back_when_the_current_one_goes(self):
        self.camofox.add("t2")
        self.camofox.add("tX", key="task_other")
        self.assertFalse(self.tabs_tool(action="close", tab_id="tX")["success"])
        self.assertEqual(self.camofox.closed, [])
        out = self.tabs_tool(action="close", tab_id="t1")
        self.assertEqual(self.camofox.closed, ["t1"])
        self.assertEqual(out["current_tab_id"], "t2")
        self.assertEqual(self.session["tab_id"], "t2")

    def test_browser_tabs_output_is_password_scrubbed(self):
        self.camofox.add("t2", title=f"pw is {PW}")
        self.camofox.scan["t2"] = [PW]
        raw = self.call_tool("browser_tabs", {"action": "list"}, task_id=TASK)
        self.assertNotIn(PW, raw)

    def test_browser_tabs_is_fenced_while_a_human_holds_the_screen(self):
        self.lease.take_over()
        blocked = self.before_tool("browser_tabs", {"action": "close", "tab_id": "t1"}, session_id="s1")
        self.assertIsNotNone(blocked)

    def test_browser_tabs_is_registered_in_the_camofox_toolset(self):
        _, options = self.plugin.plugin.tools["browser_tabs"]
        self.assertEqual((options["toolset"], options["available"]), ("camofox", self.plugin._camofox_live))

    def test_click_at_sends_a_coordinate_click_to_the_current_tab(self):
        out = json.loads(self.call_tool("browser_click_at", {"x": 293, "y": 337.5}, task_id=TASK))
        self.assertTrue(out["success"])
        self.assertEqual(out["input"], "injected")  # no Bot Desktop display in the test: server fallback
        self.assertEqual(self.camofox.clicked, [("t1", {"userId": USER, "coordinates": {"x": 293.0, "y": 337.5}})])
        bad = json.loads(self.call_tool("browser_click_at", {"x": "no", "y": 1}, task_id=TASK))
        self.assertFalse(bad["success"])
        self.assertEqual(len(self.camofox.clicked), 1)

    def test_click_at_is_fenced_while_a_human_holds_the_screen(self):
        self.lease.take_over()
        blocked = self.before_tool("browser_click_at", {"x": 1, "y": 1}, session_id="s1")
        self.assertIsNotNone(blocked)

    def test_drag_sends_a_humanised_drag_to_the_current_tab(self):
        out = json.loads(self.call_tool(
            "browser_drag", {"from_x": 100, "from_y": 200.5, "to_x": 340, "to_y": 210}, task_id=TASK))
        self.assertTrue(out["success"])
        (tab, body), = self.camofox.dragged
        self.assertEqual(tab, "t1")
        self.assertEqual((body["userId"], body["button"]), (USER, "left"))
        self.assertEqual(body["start"], {"x": 100.0, "y": 200.5})
        self.assertEqual(body["end"], {"x": 340.0, "y": 210.0})
        self.assertTrue(1 <= body["steps"] <= 24)
        self.assertTrue(500 <= body["durationMs"] <= 5000)
        self.assertIsInstance(body["durationMs"], int)

    def _device(self, returncode=0, stdout='{"ok": true}', origin=(6, 156, 1)):
        """Pretend the Bot Desktop is up: origin (6, 156) at 1x, and the X11 helper process returns as given."""
        patches = [mock.patch.object(self.tabs, "_display", lambda: ":20"),
                   mock.patch.object(self.tabs, "_xauthority", lambda: "/state/Xauthority"),
                   mock.patch.object(self.tabs, "evaluate", lambda *a, **k: json.dumps(origin))]
        run = mock.Mock(return_value=types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=""))
        patches.append(mock.patch.object(self.tabs.subprocess, "run", run))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return run

    def test_click_at_uses_real_device_input_in_screen_coordinates(self):
        run = self._device()
        out = json.loads(self.call_tool("browser_click_at", {"x": 293, "y": 337}, task_id=TASK))
        self.assertEqual((out["success"], out["input"]), (True, "device"))
        self.assertEqual(self.camofox.clicked, [])      # no injected click
        self.assertEqual(self.camofox.activated, ["t1"])  # the tab is brought to the front first
        argv, kw = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(argv[1], "-I")
        self.assertTrue(argv[2].endswith("trusted_input.py"))
        self.assertEqual(json.loads(argv[3]), {"display": ":20", "action": "click", "points": [[299.0, 493.0]]})
        self.assertEqual((kw["env"]["DISPLAY"], kw["env"]["XAUTHORITY"]), (":20", "/state/Xauthority"))
        self.assertNotIn("CAMOFOX_API_KEY", kw["env"])  # the child gets no browser key

    def test_drag_uses_real_device_input_in_screen_coordinates(self):
        run = self._device()
        out = json.loads(self.call_tool(
            "browser_drag", {"from_x": 526, "from_y": 174, "to_x": 455, "to_y": 250}, task_id=TASK))
        self.assertEqual((out["success"], out["input"]), (True, "device"))
        self.assertEqual(self.camofox.dragged, [])
        self.assertEqual(json.loads(run.call_args.args[0][3]),
                         {"display": ":20", "action": "drag", "points": [[532.0, 330.0], [461.0, 406.0]]})

    def test_device_input_scales_the_window_origin_with_the_point(self):
        for dpr, origin, expected in ((1, (6, 156), [506, 456]), (1.25, (4.8, 129.6), [631, 537])):
            run = self._device(origin=(*origin, dpr))
            self.call_tool("browser_click_at", {"x": 500, "y": 300}, task_id=TASK)
            points = json.loads(run.call_args.args[0][3])["points"]
            self.assertEqual([[round(v) for v in p] for p in points], [expected], dpr)

    def _vision(self, viewport, image=(1427, 760)):
        """Two browser_vision calls whose camofox client fetches an ``image``-sized screenshot of a
        ``viewport``-sized page, with a stand-in Pillow that records the size asked for."""
        client = sys.modules["plugins.camofox.camofox_client"]
        client.get_raw = lambda path, params=None, timeout=None: types.SimpleNamespace(
            content=b"%dx%d" % image, headers={}, status_code=200)
        sizes = []

        class Image:
            Resampling = types.SimpleNamespace(LANCZOS=1)
            size = image

            @classmethod
            def open(cls, data):
                return cls()

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def resize(self, size, resample):
                sizes.append(size)
                return types.SimpleNamespace(save=lambda out, fmt: out.write(b"%dx%d" % size))

        pil = types.ModuleType("PIL")
        pil.Image = Image
        seen = []

        def look():
            seen.append(client.get_raw("/tabs/t1/screenshot", params={"userId": USER}).content)
            return json.dumps({"success": True})

        with mock.patch.dict(sys.modules, {"PIL": pil}), \
                mock.patch.object(self.tabs, "evaluate", lambda *a, **k: json.dumps(viewport)):
            for _ in range(2):  # the second call must not scale twice
                self.run_wrapper("browser_vision", look, task_id=TASK)
        return seen, sizes

    def test_vision_screenshot_is_resized_to_the_viewport(self):
        self.assertEqual(self._vision((1142, 608)), ([b"1142x608"] * 2, [(1142, 608)] * 2))

    def test_vision_screenshot_follows_the_viewport_when_the_page_is_zoomed(self):
        # 80% zoom on a 1.25 screen: devicePixelRatio is 1, but the image is still 1.25x the viewport.
        self.assertEqual(self._vision((1428, 760), image=(1785, 950))[0], [b"1428x760"] * 2)

    def test_vision_screenshot_is_untouched_when_it_already_matches_the_viewport(self):
        self.assertEqual(self._vision((1427, 760)), ([b"1427x760"] * 2, []))

    def test_vision_screenshot_is_untouched_when_the_viewport_is_nonsense(self):
        self.assertEqual(self._vision((0, 608)), ([b"1427x760"] * 2, []))

    def test_click_at_falls_back_to_the_server_click_when_device_input_fails(self):
        self._device(returncode=1, stdout='{"ok": false, "error": "RuntimeError: cannot open X display :20"}')
        out = json.loads(self.call_tool("browser_click_at", {"x": 10, "y": 20}, task_id=TASK))
        self.assertEqual((out["success"], out["input"]), (True, "injected"))
        self.assertEqual(len(self.camofox.clicked), 1)

    def test_drag_falls_back_to_the_server_drag_when_device_input_fails(self):
        self._device(returncode=1, stdout="")
        out = json.loads(self.call_tool(
            "browser_drag", {"from_x": 1, "from_y": 2, "to_x": 30, "to_y": 40}, task_id=TASK))
        self.assertEqual((out["success"], out["input"]), (True, "injected"))
        self.assertEqual(len(self.camofox.dragged), 1)

    def test_drag_rejects_bad_input_without_calling_the_browser(self):
        for args in ({"from_x": "no", "from_y": 1, "to_x": 2, "to_y": 3},
                     {"from_x": 1, "from_y": 1, "to_x": 1, "to_y": 1},
                     {"from_x": -5, "from_y": 1, "to_x": 2, "to_y": 3},
                     {"from_x": 1, "from_y": 1, "to_x": 2}):
            self.assertFalse(json.loads(self.call_tool("browser_drag", args, task_id=TASK))["success"], args)
        self.assertEqual(self.camofox.dragged, [])

    def test_drag_is_fenced_while_a_human_holds_the_screen(self):
        self.lease.take_over()
        blocked = self.before_tool("browser_drag", {"from_x": 1, "from_y": 1, "to_x": 5, "to_y": 5},
                                            session_id="s1")
        self.assertIsNotNone(blocked)

    def test_drag_is_registered_in_the_camofox_toolset_and_steering_names_it(self):
        self.assertEqual(self.plugin.plugin.tools["browser_drag"][1]["toolset"], "camofox")
        self.assertIn("browser_drag", self.plugin.STEERING)

    # ---- screen handoff naming ----

    def test_handoff_names_camoufox_and_the_live_tab_and_brings_it_to_front(self):
        self.camofox.tabs[0]["url"] = "https://council.example/s/booking?x=1"
        self.run_tool("browser_snapshot", json.dumps({"success": True, "snapshot": "x", "element_count": 1}))
        out, reason = self.hand_off({"ok": True, "url": "https://b.test/screen/"}, "link", "pick a booking time")
        self.assertEqual(reason, "pick a booking time in Camoufox (council.example/s/booking)")
        self.assertEqual(self.camofox.activated, ["t1"])
        data = json.loads(out)
        self.assertEqual((data["browser"], data["tab_url"]), ("Camoufox", "https://council.example/s/booking?x=1"))

    def test_handoff_after_browser_exec_names_chromium(self):
        self.run_tool("browser_exec", "ok")
        with mock.patch.object(self.tabs, "_chromium_url", return_value="https://accounts.example/signin"):
            _, reason = self.hand_off({"ok": True}, "link", "Sign in to Google")
        self.assertEqual(reason, "Sign in to Google in Chromium (accounts.example/signin)")
        self.assertEqual(self.camofox.activated, [])

    def test_handoff_without_a_browser_and_status_calls_are_unchanged(self):
        self.sessions.clear()
        with mock.patch.object(self.tabs, "_chromium_url", return_value=""):
            out, reason = self.hand_off({"ok": True}, "link", "Approve the payment", task_id="t-none")
        self.assertEqual((out, reason), (json.dumps({"ok": True}), "Approve the payment"))
        self.assertEqual(self.hand_off({"ok": True}, "status"), (json.dumps({"ok": True}), ""))

    def test_a_long_reason_keeps_the_browser_and_stays_within_the_shown_length(self):
        reason = self.tabs.handoff_reason("x" * 200, {"browser": "Camoufox", "url": "https://h.example/" + "p" * 300})
        self.assertLessEqual(len(reason), self.tabs.REASON_MAX)
        self.assertIn("in Camoufox (h.example/", reason)

    # ---- guidance ----

    def test_steering_tells_the_agent_how_to_handle_tabs_in_both_browsers(self):
        for phrase in ("popup_opened", "browser_tabs", "list_tabs()", "switch_tab()", "close_tab()"):
            self.assertIn(phrase, self.plugin.STEERING)


class LiveProbeSourceTests(unittest.TestCase):
    PROBE = ROOT / "scripts" / "camoufox-tabs-probe.py"

    def test_live_probe_uses_a_throwaway_identity_the_real_middleware_and_cleans_up(self):
        source = self.PROBE.read_text(encoding="utf-8")
        compile(source, str(self.PROBE), "exec")
        for token in ("run_tool_execution_middleware", "manager._discovered = True", '"tabs-probe-"',
                      "lease.release(VIEWER)", "DELETE", "window.open", "popup_opened", "on_session_finalize",
                      "scrub_leaves_orphans_idle", '"/opt/hermes/plugins/camoufox-desktop"'):
            with self.subTest(token=token):
                self.assertIn(token, source)


if __name__ == "__main__":
    unittest.main()
