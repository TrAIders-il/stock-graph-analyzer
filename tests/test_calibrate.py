"""The simulation that measures the verdicts (``algolab/calibrate.py``): right truth in, right
label out. The rates themselves come from running it."""
from __future__ import annotations

import numpy as np
import pytest

from algolab import calibrate, shadows

DESIGN = shadows.active_design()


@pytest.mark.parametrize("tail", calibrate.TAILS)
def test_the_invented_days_have_the_mean_and_spread_they_claim(tail):
    rng = np.random.default_rng(3)
    [null, real] = calibrate.family(rng, 60_000, .4, 20.0, tail, .3, .5, [0.0, 5.0])
    assert abs(np.mean(null)) < .6 and np.mean(real) == pytest.approx(5.0, abs=.6)
    assert np.mean(np.array(null) != 0) == pytest.approx(.4, abs=.02)
    assert np.std([x for x in null if x]) == pytest.approx(20, rel=.12)


@pytest.mark.parametrize("cell", [calibrate.cell, calibrate.gate_cell])
def test_noise_is_not_promoted_and_a_large_effect_is(cell):
    setting = dict(active=.5, spread=20.0, tail="normal", cluster=0.0, related=.5)
    count = len(DESIGN.shadows) if cell is calibrate.cell else calibrate.GATE_FAMILY
    null = cell((1, 60, DESIGN, 120, setting, [0.0] * count))
    assert null["false promotion"] <= .1 and null["promoted"] == null["false rejection"] == 0
    real = cell((2, 60, DESIGN, 120, setting, [12.0] + [0.0] * (count - 1)))
    assert real["promoted"] > .9
    assert real["promoted"] + real["false rejection"] + real["inconclusive"] == pytest.approx(1)
    short = cell((3, 30, DESIGN, 40, setting, [12.0] + [0.0] * (count - 1)))
    assert short["inconclusive"] > .9                       # too little evidence is never a pass
