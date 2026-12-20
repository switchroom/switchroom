"""HF-775: Agent Session steps read as plain words.

Linear shows an action activity as "<action> <parameter>". Every live step's action is "Working",
and Core's status phrase ("is running…") is written to follow a bot's name, so sessions read
"Working is running…". Steps now name only the kind of tool in plain words, still never an
argument preview. The worker template asks for same-card review.
"""
from __future__ import annotations

import unittest

import test_linear_native_bridge_scenarios as native  # puts the pinned Agent (HERMES_AGENT_SRC) on the path
from linear_fake_api import load_plugin

load_plugin()
from hermes_fleet_linear_plugin import native_input  # noqa: E402
from hermes_fleet_linear_plugin.bridge import TASK_BODY, Bridge  # noqa: E402



def build_status_phrase(tool, args):
    """Core's own phrase; scripts/run-linear-scenarios.py puts the pinned Agent on the path."""
    from agent.display import build_status_phrase as core_phrase
    return core_phrase(tool, args)


@unittest.skipIf(native.CORE, f"needs the pinned Agent: {native.CORE}")
class StepPhraseTests(unittest.TestCase):
    def test_every_core_phrase_maps_to_plain_words_after_working(self):
        for tool, parameter in native_input.STEP_PARAMETERS.items():
            with self.subTest(tool=tool):
                self.assertEqual(native_input.step_phrase(build_status_phrase(tool, None)), parameter)
                self.assertFalse(parameter.startswith("is "))
                self.assertNotIn("Working", parameter)
                self.assertNotIn("…", parameter)

    def test_tools_sharing_a_core_phrase_share_one_step(self):
        by_brief: dict[str, set[str]] = {}
        for tool, parameter in native_input.STEP_PARAMETERS.items():
            by_brief.setdefault(build_status_phrase(tool, None), set()).add(parameter)
        self.assertEqual({brief: steps for brief, steps in by_brief.items() if len(steps) > 1}, {})

    def test_a_longer_exact_phrase_beats_a_shorter_prefix(self):
        # "is reading skill…" starts with "is reading ", which belongs to the file and page readers.
        self.assertEqual(native_input.step_phrase(build_status_phrase("skill_view", None)), "from a skill")
        self.assertEqual(native_input.step_phrase(build_status_phrase("read_file", {"path": "a.txt"})), "on reading")

    def test_argument_previews_never_reach_the_step(self):
        phrase = build_status_phrase("terminal", {"command": "echo PRIVATE_CANARY"})
        self.assertIn("PRIVATE_CANARY", phrase)
        self.assertEqual(native_input.step_phrase(phrase), "in the terminal")
        self.assertEqual(native_input.step_phrase("custom tool PRIVATE_CANARY"), native_input.STEP_FALLBACK)
        self.assertEqual(native_input.step_phrase(None), native_input.STEP_FALLBACK)

    def test_known_steps_are_stable_so_the_send_time_guard_accepts_them(self):
        for parameter in (*native_input.STEP_PARAMETERS.values(), native_input.STEP_FALLBACK):
            with self.subTest(parameter=parameter):
                self.assertEqual(native_input.step_phrase(parameter), parameter)
                self.assertTrue(Bridge._conversation_step_safe(
                    {"content": {"type": "action", "action": "Working", "parameter": parameter}}))

    def test_steps_queued_by_an_earlier_build_still_deliver(self):
        for parameter in (build_status_phrase("terminal", None), "Working on your request."):
            with self.subTest(parameter=parameter):
                self.assertTrue(Bridge._conversation_step_safe(
                    {"content": {"type": "action", "action": "Working", "parameter": parameter}}))

    def test_the_guard_still_refuses_free_text_and_other_actions(self):
        for content in ({"type": "action", "action": "Working", "parameter": "is running echo PRIVATE_CANARY…"},
                        {"type": "action", "action": "Working", "parameter": "anything at all"},
                        {"type": "action", "action": "Deleting", "parameter": "in the terminal"}):
            with self.subTest(content=content):
                self.assertFalse(Bridge._conversation_step_safe({"content": content}))


class WorkerTemplateTests(unittest.TestCase):
    def test_workers_are_not_asked_to_keep_a_plan_between_milestones(self):
        # 2026-12-20: one issue per piece of work; progress is published from the native task.
        for phrase in ("Status line says what is happening now", "indented sub-steps",
                       "only when a checklist item changes"):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, TASK_BODY)

    def test_workers_are_not_asked_for_timed_resends_or_per_step_heartbeats(self):
        # HF-917: each plan resend is a description write plus its issue read; a timed resend or a
        # heartbeat per sub-step costs Linear requests and says nothing new.
        for phrase in ("every 15 minutes", "sub-step begins", "kanban_heartbeat"):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, TASK_BODY)

    def test_code_changes_use_same_card_review(self):
        for phrase in ("kanban_request_review", "exact head SHA", "fresh reviewer run on this same task",
                       "required checks pass on that head", "Never create a separate review task"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, TASK_BODY)

    def test_workers_are_told_to_wait_without_sleep_loops(self):
        for phrase in ("Wait without sleep loops", "CI gate: <PR URL or OWNER/REPO@SHA>", "kanban_schedule",
                       "Delivery gate: <plugin>/<file> contains <exact text>", "Waits on: <KEY>",
                       "end the run",
                       "process_manage wait", "cronjob"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, TASK_BODY)
        TASK_BODY.format(ident="ABC-1", url="https://linear.app/x/issue/ABC-1", context="")


if __name__ == "__main__":
    unittest.main()
