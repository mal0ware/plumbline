"""Isotonic recalibration and the out-of-sample split."""

from __future__ import annotations

import numpy as np
import pandas as pd

from plumbline import observe, recalibrate, simulate


def test_isotonic_fit_is_monotone_and_pools_violators() -> None:
    p = np.array([0.1, 0.2, 0.3, 0.4])
    y = np.array([0.0, 1.0, 0.0, 1.0])
    iso = recalibrate.isotonic_fit(p, y)
    assert np.all(np.diff(iso.y) >= 0)
    # the 0.2 and 0.3 points violate order and are pooled to their mean
    assert iso.y.tolist() == [0.0, 0.5, 0.5, 1.0]
    assert recalibrate.isotonic_fit(p, np.array([0.0, 0.0, 1.0, 1.0])).y.tolist() == [0, 0, 1, 1]


def test_isotonic_fit_matches_bin_means_for_monotone_data() -> None:
    p = np.repeat([0.2, 0.5, 0.8], 100)
    y = np.concatenate(
        [
            np.r_[np.ones(20), np.zeros(80)],
            np.r_[np.ones(50), np.zeros(50)],
            np.r_[np.ones(80), np.zeros(20)],
        ]
    )
    iso = recalibrate.isotonic_fit(p, y)
    assert np.allclose(iso(np.array([0.2, 0.5, 0.8])), [0.2, 0.5, 0.8])
    assert np.isclose(iso(np.array([0.35]))[0], 0.35)


def test_splits_keep_clusters_whole_and_cover_everything() -> None:
    obs = observe.build_table(simulate.simulate_markets(600, seed=3, events_per_series=2))
    frame = obs[(obs["kind"] == "before_close") & (obs["days"] == 7)].reset_index(drop=True)
    for how in (recalibrate.TIME, recalibrate.RANDOM):
        fit, score = recalibrate.split_clusters(frame, how, 0)
        assert (fit ^ score).all()
        assert not set(frame["unit"][fit]) & set(frame["unit"][score])
        assert 0.3 < fit.mean() < 0.7
    fit, score = recalibrate.split_clusters(frame, recalibrate.TIME, 0)
    assert frame["close_ts"][fit].min() <= frame["close_ts"][score].min()


def test_recalibration_helps_a_biased_venue_and_not_a_fair_one() -> None:
    fair = simulate.simulate_markets(3000, seed=4, venue="fair")
    biased = simulate.simulate_markets(3000, seed=5, slope=1.6, venue="biased")
    obs = observe.build_table(fair + biased)
    table = recalibrate.out_of_sample_table(obs, n_boot=100, seed=1)
    pick = table[(table["days_before_close"] == 7) & (table["sample"] == "all prices")]
    rows: dict[str, pd.Series] = {
        str(v): pick[(pick["venue"] == v) & (pick["split"] == recalibrate.RANDOM)].iloc[0]
        for v in ("fair", "biased")
    }
    assert rows["biased"]["change_high"] < 0
    assert rows["biased"]["reliability_recalibrated"] < rows["biased"]["reliability_price"]
    assert (
        rows["fair"]["change_low"] < 0 < rows["fair"]["change_high"]
        or abs(rows["fair"]["change"]) < 0.002
    )
    # in sample the map always looks at least as good as the price
    assert (table["change_in_sample"] <= 1e-12).all()
