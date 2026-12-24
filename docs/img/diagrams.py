"""The flow picture in docs/linear-native-execution.md, drawn with ProductOS's shared diagram kit.

It has the same boxes and arrows as the flowchart it replaced. The kit is not copied here, and it is
not on ProductOS main yet. Until it is, clone ProductOS beside this repository and check out the commit
that has it:

    git clone https://github.com/mekenthompson/ProductOS ../ProductOS
    git -C ../ProductOS checkout 47c57ce5e64f0ee380bfcde21e15c109f034a1a9
    python3 docs/img/diagrams.py

If the checkout lives somewhere else, set PRODUCTOS_DIR to it. The script writes the SVG beside itself.
Check the labels fit before sharing:

    node ../ProductOS/tools/rfc-pages/browser-test.mjs labels docs/img
"""
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PRODUCTOS = Path(os.environ.get("PRODUCTOS_DIR") or REPO.parent / "ProductOS")
KIT = PRODUCTOS / "tools" / "rfc-pages" / "diagram-set"
if not (KIT / "kit.py").is_file():
    sys.exit(f"No diagram kit at {KIT}. Check ProductOS out beside this repository, or set PRODUCTOS_DIR.")
sys.path.insert(0, str(KIT))
from kit import MUT, lanes, save  # noqa: E402

save(str(HERE), "linear-native-execution", lanes(
    "today", "Linear reports native Hermes work", [("n", "Same boxes and arrows as the flowchart this replaced")], [
        ("Where a request comes from", 290, [
            dict(r=0, t="Verified Linear request"),
            dict(r=1, t="Authorized conversation")]),
        ("Native Hermes", 340, [
            dict(r=0, t="Native guarded admission"),
            dict(r=1, t="Native task controls"),
            dict(r=2, t="Native dispatcher and worker")]),
        ("Reporting", 290, [
            dict(r=0, t="Persisted native events"),
            dict(r=1, t="Durable reporting outbox"),
            dict(r=2, t="Linear outcome")])],
    [((0, 0), (1, 0), MUT, False), ((1, 0), (1, 1), MUT, False), ((0, 1), (1, 1), MUT, False), ((1, 1), (1, 2), MUT, False),
     ((1, 2), (2, 0), MUT, False), ((2, 0), (2, 1), MUT, False), ((2, 1), (2, 2), MUT, False)],
    [],
    "A verified Linear request goes through native guarded admission to the native task controls. An authorized conversation "
    "reaches the native task controls directly. The controls lead to the native dispatcher and worker. The worker's persisted "
    "native events feed the durable reporting outbox, which produces the Linear outcome.",
    note="Persisted native history feeds the reporting outbox. Notifications grant no execution."))
print("ok")
