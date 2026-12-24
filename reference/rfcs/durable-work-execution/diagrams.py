"""The Design page's picture set for the delivery RFC, drawn with ProductOS's shared diagram kit.

The kit is not copied here, and it is not on ProductOS main yet. It is a commit on the branch
rfc-working-example-page. Until that merges, clone ProductOS beside this repository and check out
the commit:

    git clone https://github.com/mekenthompson/ProductOS ../ProductOS
    git -C ../ProductOS checkout 47c57ce5e64f0ee380bfcde21e15c109f034a1a9
    python3 reference/rfcs/durable-work-execution/diagrams.py

If the checkout lives somewhere else, set PRODUCTOS_DIR to it. The script writes the SVG files beside
itself. The four Overview pictures come from diagrams.json. They need the same commit, and so does the
label check, which covers every SVG here:

    node ../ProductOS/tools/rfc-pages/diagram.mjs reference/rfcs/durable-work-execution
    node ../ProductOS/tools/rfc-pages/browser-test.mjs labels reference/rfcs/durable-work-execution

"Today" is the code on main at 23ae0e0, read on 24 December 2026. The launch note is the Job Spec's
test example, not a customer's. Quoted screen text comes from plugins/linear/bridge.py.
"""
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PRODUCTOS = Path(os.environ.get("PRODUCTOS_DIR") or REPO.parent / "ProductOS")
KIT = PRODUCTOS / "tools" / "rfc-pages" / "diagram-set"
if not (KIT / "kit.py").is_file():
    sys.exit(f"No diagram kit at {KIT}. Check ProductOS out beside this repository, or set PRODUCTOS_DIR.")
sys.path.insert(0, str(KIT))
from kit import BLU, MUT, RED, data, journey, lanes, save, states  # noqa: E402

OUT = str(HERE)
CODE = ("n", "Checked in code: main at 23ae0e0, 24 Dec 2026")
UNPROVEN = ("u", "Dashed: not proven yet")
EXAMPLE = ("n", "The launch note is a test example")

# 1. The system today
save(OUT, "system-today", lanes("today", "One task per issue, but the handover and the final check are yours", [CODE], [
    ("The principal", 280, [
        dict(r=0, t="Assigns an issue in Linear", sub="Needs the webhook receiver"),
        dict(r=1, t="Asks in Telegram, Slack or Hermes Desktop", sub="Needs only the agent's Linear app"),
        dict(r=2, t="Asks another specialist to take over", sub="Must pause the first one by hand", k="r", pin=1)]),
    ("One agent's gateway", 320, [
        dict(r=0, t="Linear plugin", sub="Admits one task per issue and queues the reports"),
        dict(r=1, t="Hermes Kanban", sub="Owns the task, the worker, recovery and Stop"),
        dict(r=2, t="Refuses the request", sub="The issue is delegated to another agent", k="r")]),
    ("Outside the gateway", 320, [
        dict(r=0, t="The Linear issue", sub="Status, checkpoints and the closing note"),
        dict(r=1, t="The draft", sub="Not read back before the issue says Done", k="r", pin=2),
        dict(r=2, t="The first specialist", sub="Its own gateway, tasks and credentials")])],
    [((0, 0), (1, 0), MUT, False), ((0, 1), (1, 0), MUT, False), ((1, 0), (1, 1), MUT, False),
     ((1, 0), (2, 0), MUT, False), ((1, 1), (2, 1), MUT, False), ((0, 2), (1, 2), RED, False)],
    [(1, RED, "No request moves work between agents", "Removed from the plugin on 22 December 2026"),
     (2, RED, "Done rests on the worker's own closing note", "A missing section is flagged on the issue")],
    "Today. An assignment in Linear or a request in chat reaches the Linear plugin, which admits one task per issue. Hermes Kanban runs it. "
    "A request to take over work from another agent is refused, and nothing reads the draft back before the issue says Done.", legcols=2))

# 2. The system proposed: the same parts in the same places
save(OUT, "system-proposed", lanes("proposed", "The same parts: every route shown to work, and the draft checked", [CODE, UNPROVEN], [
    ("The principal", 280, [
        dict(r=0, t="Assigns an issue in Linear", sub="Shown through a real assignment", k="b", dash=True, pin="A", pc=BLU),
        dict(r=1, t="Asks in Telegram, Slack or Hermes Desktop", sub="Each one shown separately", k="b", dash=True),
        dict(r=2, t="Asks another specialist to take over", sub="No second confirmation", k="b", dash=True)]),
    ("One agent's gateway", 320, [
        dict(r=0, t="Linear plugin", sub="Admits one task per issue and queues the reports"),
        dict(r=1, t="Hermes Kanban", sub="Owns the task, the worker, recovery and Stop"),
        dict(r=2, t="One takeover route", sub="Starts only what remains", k="b", dash=True, pin="B", pc=BLU)]),
    ("Outside the gateway", 320, [
        dict(r=0, t="The Linear issue", sub="Status, checkpoints and the closing note"),
        dict(r=1, t="The draft", sub="Opened and compared with the brief", k="b", dash=True, pin="C", pc=BLU),
        dict(r=2, t="The first specialist", sub="Has stopped before the second one writes", k="b", dash=True)])],
    [((0, 0), (1, 0), MUT, False), ((0, 1), (1, 0), MUT, False), ((1, 0), (1, 1), MUT, False),
     ((1, 0), (2, 0), MUT, False), ((1, 1), (2, 1), BLU, True), ((0, 2), (1, 2), BLU, True), ((1, 2), (2, 2), BLU, True)],
    [("A", BLU, "Each claimed route passes on its own", "One working chat proves nothing about the next"),
     ("B", BLU, "Which route is open: D4", "The removed one, a new one, or none"),
     ("C", BLU, "A fresh reviewer opens the result", "A closed issue isn't delivery")],
    "Proposed. The same parts in the same places. Each route is shown to work on its own, one takeover route stops the first specialist before the "
    "second one writes, and the draft is compared with the brief.",
    note="No new service, store or scheduler. How the draft is checked, and how milestones are worded, are free to vary."))

# 3. The journey, today and proposed: one principal, one launch note
save(OUT, "journey-today", journey("today", "One launch note, and three things to check yourself", [CODE, EXAMPLE], "The principal", [
    dict(name="Assign it", do="Assigns the issue in Linear.", see="\u201cOn it: the agent is working on this now; updates appear here.\u201d",
         ref="UI/UX: Assign an issue", sys="One task starts. No separate activation.", k=("n", "n", "n")),
    dict(name="Change it", do="From another chat, asks for Friday, not Thursday.", see="The agent says whether the note was saved",
         ref="UI/UX: Change the brief", sys="The note goes on the same task. No passing run in a real chat app is recorded.", k=("n", "n", "r")),
    dict(name="Move it", do="Asks another specialist to take over.", see="The agent says the issue belongs to another agent",
         ref="UI/UX: Ask another specialist", sys="Nothing starts and nothing stops.", k=("r", "r", "r")),
    dict(name="Come back", do="Opens the draft to see if it says Friday.", see="Delivered, Evidence, Remaining",
         ref="UI/UX: Read the result", sys="The closing note is the worker's own.", k=("r", "n", "r")),
    ], "You can leave the work. You can't yet trust what you come back to.",
    "Today. The principal assigns the launch note and one task starts. A correction from another chat is saved on that task. A request to another "
    "specialist is refused. On return the principal opens the draft to find out whether it changed."))

save(OUT, "journey-proposed", journey("proposed", "The same launch note, left and picked up again", [UNPROVEN, EXAMPLE], "The principal", [
    dict(name="Assign it", do="Assigns the issue in Linear.", see="\u201cOn it: the agent is working on this now; updates appear here.\u201d",
         ref="UI/UX: Assign an issue", sys="One task starts, shown through a real assignment.", k=("n", "n", "b"), dash=(0, 0, 1)),
    dict(name="Change it", do="From another chat, asks for Friday, not Thursday.", see="The same work, with the new day in the next checkpoint",
         ref="UI/UX: Change the brief", sys="The active worker acts on the note.", k=("n", "b", "b"), dash=(0, 1, 1)),
    dict(name="Move it", do="Asks another specialist to take over.", see="Who has it now, and what remains",
         ref="UI/UX: Ask another specialist", sys="The first owner stops. Only the remainder starts.", k=("n", "b", "b"), dash=(0, 1, 1)),
    dict(name="Come back", do="Reads the issue.", see="An issue that agrees with the draft",
         ref="UI/UX: Read the result", sys="A fresh reviewer has opened the draft.", k=("b", "b", "b"), dash=(1, 1, 1)),
    ], "You come back to Friday's draft, with one owner all the way through.",
    "Proposed. The principal assigns the launch note, changes the day from another chat and asks another specialist to take over. The first owner stops "
    "before the second starts. On return the issue agrees with the draft."))

# 4. What we store. The RFC adds no store, so this is the picture today.
save(OUT, "data", data("today", "The main records, and only one of them runs the work", [CODE], [
    [dict(name="Linear issue", tag="As today", note="What people read",
          fields=[("owner and status", False), ("checkpoint comments", False), ("closing note", False)], prose=True)],
    [dict(name="Plugin store: work", tag="As today", note="One row per issue",
          fields=[("issue_id (key)", False), ("task_id", False), ("project_id", False), ("linear_session_id", False), ("closed_at", False)]),
     dict(name="Plugin store: outbox", tag="As today", note="Reports waiting to reach Linear",
          fields=[("id (key)", False), ("kind, payload", False), ("attempts, next_at", False), ("state, hold_reason", False)])],
    [dict(name="Hermes Kanban task", tag="As today", note="The only record that runs work",
          fields=[("task, run and worker", False), ("history, including Stop", False)], prose=True)]],
    [((0, 0), (1, 0), "linked", False, MUT), ((1, 0), (2, 0), "linked", False, MUT)],
    "Today. The plugin store links a Linear issue to a Hermes Kanban task, and an outbox holds the reports waiting to reach Linear. Only the Kanban "
    "task runs work. This RFC adds no record.",
    "Not drawn: five smaller tables in the plugin store. This RFC adds no record."))

# 5. The states a piece of work moves through
save(OUT, "states", states("today", "A task is ready, running, then done or stopped", [CODE], [
    ("Ready", "Linear shows Todo until a worker is free.", "n", False),
    ("Running", "Linear shows In Progress.", "n", False),
    [("Done", "Linear shows Done, with the closing note.", "g", False),
     ("Stopped or blocked", "Linear shows Blocked until someone resumes it.", "r", False)],
    ], ["a worker claims it", "it ends"], [
    ("Planned wait", "Parked on a check or another issue. Resumes by itself and stays In Progress.", "q", False),
    ("In review", "A stage is finished and the agreed outcome isn't.", "q", False),
    ("Held report", "An uncertain write to Linear waits for someone to look. The work isn't repeated.", "q", False),
    ], "Today. A task is ready until a worker claims it, then running, then done or stopped. A planned wait resumes by itself. A report whose "
    "delivery is uncertain is held, not repeated.",
    "Other states", "Status names are the plugin's defaults. This RFC adds no state.", gap=140))
print("ok")
