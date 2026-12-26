"""The program's rule (rule.py) on a made-up market: no decision reads anything after it; both sleeves take the
documented sides, follow a planted trend and go flat below 10 positions; the blend has the target expected volatility
under the gross cap of 2."""
import numpy as np
import pandas as pd

import bars
import rule
from made_up_bars import synthetic


def sleeve_inputs(m):
    at = m.decisions()
    return at, m.universe(rule.UNIVERSE).reindex(columns=m.coins, fill_value=False)


def changed_after(m, t, seed=1):
    """The market with every hourly close after the decision bar t, and every daily close and volume after t's day,
    redrawn."""
    rng = np.random.default_rng(seed)

    def bump(f, after):
        f = f.copy()
        later = f.index > after
        f.loc[later] = f.loc[later] * rng.uniform(0.5, 1.5, f.loc[later].shape)
        return f

    day = t.floor("1D")
    h = bars.Bars(bump(m.h1.c, t), m.h1.c.index)
    d = bars.Bars(bump(m.d1.c, day), m.d1.c.index, ntl=bump(m.d1.ntl, day))
    return bars.Market(h, d, m.start, m.end)


def test_no_decision_reads_anything_after_it():
    m = synthetic()
    t = m.decisions()[25]
    m2 = changed_after(m, t)
    a, b = rule.weights(m).loc[:t], rule.weights(m2).loc[:t]
    assert a.loc[t].abs().sum() > 0
    pd.testing.assert_frame_equal(a, b)
    assert not rule.weights(m).loc[t:].iloc[1:].equals(rule.weights(m2).loc[t:].iloc[1:])   # later ones do change


def test_sleeves_sides_trend_and_the_ten_position_floor():
    m = synthetic(drift={"K03": 0.002, "K07": -0.002})
    at, uni = sleeve_inputs(m)
    mo = rule.momentum_sleeve(m, at, uni)
    live = (mo != 0).any(axis=1)
    assert live.sum() > 20 and ((mo != 0).sum(axis=1)[live] >= 10).all()
    assert np.allclose(mo.clip(lower=0).sum(axis=1)[live], 0.5)
    assert np.allclose(mo.clip(upper=0).sum(axis=1)[live], -0.5)
    tr = rule.trend_sleeve(m, at, uni)
    live = (tr != 0).any(axis=1)
    assert live.sum() > 20 and (tr.K03[live] > 0).all() and (tr.K07[live] < 0).all()
    assert (tr.abs().sum(axis=1)[live] <= 1 + 1e-12).all()
    # the floor: a book of fewer than 10 positions is flat that week
    few = rule._flat_below(mo.where(mo.abs().rank(axis=1, method="first", ascending=False) <= 9, 0.0))
    assert (few == 0).all().all()


def test_the_blend_has_the_target_volatility_under_the_cap():
    m = synthetic()
    at, uni = sleeve_inputs(m)
    sleeves = [rule.trend_sleeve(m, at, uni), rule.momentum_sleeve(m, at, uni)]
    w = rule.combine(m, sleeves)
    pd.testing.assert_frame_equal(rule.weights(m), w)
    live = (w != 0).any(axis=1)
    assert live.sum() > 20
    assert np.allclose(rule.expected_vol(m, w)[live], 0.10)
    pd.testing.assert_frame_equal(rule.combine(m, sleeves + [sleeves[0] * 0.0]), w)     # a flat sleeve adds nothing
    big = rule.combine(m, sleeves, target=1.0)                                          # a target the cap must cut
    gross, ev = big.abs().sum(axis=1), rule.expected_vol(m, big)
    assert (gross <= 2.0 + 1e-9).all() and (gross[live] > 2.0 - 1e-9).any()
    assert np.allclose(ev[live & (gross < 2.0 - 1e-9)], 1.0)
