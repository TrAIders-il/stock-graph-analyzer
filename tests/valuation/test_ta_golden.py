"""R5 regression: the TA plan output must stay byte-identical to the Phase 0
goldens. Today this pins the unmodified engine; once fusion lands it runs with
the valuation layer disabled / ``W_MAX = 0`` and must still match exactly."""
from __future__ import annotations

import json

import pytest

from tests.valuation import golden_ta as g

pytestmark = pytest.mark.skipif(not g.GOLDEN_PATH.exists(),
                                reason="TA goldens not captured")


def test_ta_output_matches_goldens():
    """Every field of every plan, ``vetoes`` included. The versions of the goldens and what
    changed in each are listed in ``golden_ta``. Freeze new ones only after a review."""
    expected = json.loads(g.GOLDEN_PATH.read_text(encoding="utf-8"))
    actual = json.loads(json.dumps(g.compute_goldens(), sort_keys=True,
                                   ensure_ascii=False))
    assert actual.keys() == expected.keys()
    drifted = {k: lines for k in expected if (lines := g.drift(expected[k], actual[k]))}
    assert not drifted, f"{len(drifted)} TA plans drifted:\n" + "\n".join(
        f"{key}\n    " + "\n    ".join(lines) for key, lines in drifted.items())


def test_the_drift_report_names_the_field_and_both_values():
    old = {"score": 40, "checks": [{"ok": True}, {"ok": False}], "gone": 1}
    new = {"score": 43, "checks": [{"ok": True}, {"ok": True}], "vetoes": []}
    assert g.drift(old, new) == [
        "checks[1].ok: False -> True", "gone: 1 -> '(no such field)'", "score: 40 -> 43",
        "vetoes: '(no such field)' -> []"]
    assert g.drift([1], [1, 2], "reasons") == ["reasons: [1] -> [1, 2]"]
    assert g.drift(old, old) == []
