"""Why the TA plans no longer equal the goldens of 64ef514, one cause at a time.

Two changes since then reach these plans: the new field ``SwingPlan.vetoes``, and an RSI that
is unknown while it warms up (it read 100). This puts the old RSI back in memory and compares
again. What still differs then has another cause.

The exit code is 1 unless the difference is exactly the one reviewed on 2026-12-31: ``vetoes``
added to all 200 plans, 52 plans with another changed field, and nothing left with the old RSI.
The old goldens are read from git, so this gives the same answer before and after the freeze.

    python docs/bot-audit-64ef514/ta_drift.py              # report, writes nothing
    python docs/bot-audit-64ef514/ta_drift.py --freeze     # also writes the goldens and ta-golden-v2.txt
"""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path.cwd()))
sys.stdout.reconfigure(encoding="utf-8")
from stockanalyzer.analysis import indicators  # noqa: E402
from stockanalyzer.explain.swing import HARD_VETOES, SOFT_VETOES  # noqa: E402
from tests.valuation import golden_ta as g  # noqa: E402

BEFORE = "64ef514:tests/valuation/fixtures/ta_golden.json"
RECORD = Path(__file__).with_name("ta-golden-v2.txt")
PLANS, CHANGED = 200, 52                    # what the review of 2026-12-31 accepted


def old_rsi(close, length=14):
    """``indicators.rsi`` as it was at 64ef514."""
    delta = close.diff()
    gain, loss = delta.clip(lower=0.0), -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    out = 100 - (100 / (1 + avg_gain / avg_loss.replace(0.0, np.nan)))
    return out.fillna(100.0).where(avg_loss != 0, 100.0)


def compute():
    return json.loads(json.dumps(g.compute_goldens(), sort_keys=True, ensure_ascii=False))


def drifted(expected, plans):
    """The plans that differ in a field other than ``vetoes``."""
    old = {k: {f: v for f, v in plan.items() if f != "vetoes"} for k, plan in plans.items()}
    return {k: lines for k in expected if (lines := g.drift(expected[k], old.get(k)))}


def report(title, found):
    return [f"{title}: {len(found)} plans",
            *(f"  {key}\n      " + "\n      ".join(lines) for key, lines in found.items()), ""]


golden = json.loads(subprocess.run(["git", "show", BEFORE], capture_output=True, check=True).stdout)
now = compute()
changed = drifted(golden, now)
indicators.rsi = old_rsi                    # add_indicators looks it up here on every call
left = drifted(golden, compute())

added = [k for k, plan in now.items() if "vetoes" in plan and "vetoes" not in golden.get(k, {})]
wrong = [k for k, plan in now.items() if plan["go"] != (not plan["vetoes"])
         or not set(plan["vetoes"]) <= HARD_VETOES | SOFT_VETOES]
problems = [text for bad, text in (
    (now.keys() != golden.keys(), "the plans are not the same ones"),
    (len(added) != PLANS, f"{len(added)} plans gained vetoes, {PLANS} were reviewed"),
    (len(changed) != CHANGED, f"{len(changed)} plans changed another field, {CHANGED} were reviewed"),
    (left, f"{len(left)} plans still differ with the old RSI"),
    (wrong, f"vetoes and go disagree, or a veto has no known name: {wrong}")) if bad]

text = "\n".join([
    f"TA goldens, version 2 against {BEFORE}", "",
    f"`vetoes` added: {len(added)} of {len(now)} plans", "",
    *report("Changed in a field version 1 holds (the RSI warm-up)", changed),
    *report("Still different with the old RSI", left)])
print(text)
if problems:
    sys.exit("NOT the reviewed difference: " + "; ".join(problems))
if "--freeze" in sys.argv:
    g.rebuild(now)
    RECORD.write_text(text, encoding="utf-8")
    print(f"wrote {RECORD}")
