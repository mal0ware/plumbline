"""Isotonic recalibration of prices, fitted on one split and scored on another.

If a venue's prices are off in a way that is stable over time, a monotone map
from price to win rate learned on earlier markets should lower the Brier score
on later ones. If the in-sample miscalibration is noise, the map fitted on one
split will not help on the other, and can make things worse.

The fit is pool-adjacent-violators on the training rows. Between the fitted
points the map is linear; outside them it is flat. The split assigns whole
clusters (the bootstrap unit) to one side, so markets that share an outcome
never sit on both sides.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from plumbline import calibration as cal
from plumbline import config
from plumbline.experiments import ALL, LIVE, _counts, _edges, _seed, take

Array = NDArray[np.float64]

TIME = "earlier clusters fit, later scored"
RANDOM = "random half of clusters fit, rest scored"


@dataclass(frozen=True)
class IsotonicMap:
    """A non-decreasing map from price to probability, as knots for interpolation."""

    x: Array
    y: Array

    def __call__(self, p: Array) -> Array:
        return np.asarray(np.interp(p, self.x, self.y), dtype=np.float64)


def isotonic_fit(p: Array, y: Array, weights: Array | None = None) -> IsotonicMap:
    """Weighted least-squares non-decreasing fit of y on p (pool adjacent violators)."""
    if p.shape != y.shape or p.ndim != 1 or p.size == 0:
        raise ValueError("p and y must be non-empty, one-dimensional and the same length")
    w = np.ones(p.size) if weights is None else np.asarray(weights, dtype=np.float64)
    order = np.argsort(p, kind="mergesort")
    xs, ys, ws = p[order], y[order], w[order]
    # one block per distinct price first, so ties get one fitted value
    ux, start = np.unique(xs, return_index=True)
    wsum = np.add.reduceat(ws, start)
    ysum = np.add.reduceat(ws * ys, start)
    keep = wsum > 0
    ux, wsum, ysum = ux[keep], wsum[keep], ysum[keep]
    means: list[float] = []
    weights_: list[float] = []
    lows: list[int] = []
    for i in range(ux.size):
        means.append(ysum[i] / wsum[i])
        weights_.append(wsum[i])
        lows.append(i)
        while len(means) > 1 and means[-2] > means[-1]:
            m2, w2 = means.pop(), weights_.pop()
            lows.pop()
            m1, w1 = means[-1], weights_[-1]
            means[-1] = (m1 * w1 + m2 * w2) / (w1 + w2)
            weights_[-1] = w1 + w2
    fitted = np.empty(ux.size)
    bounds = [*lows, ux.size]
    for k, m in enumerate(means):
        fitted[bounds[k] : bounds[k + 1]] = m
    return IsotonicMap(x=ux.astype(np.float64), y=fitted)


def split_clusters(
    frame: pd.DataFrame, how: str, seed: int
) -> tuple[NDArray[np.bool_], NDArray[np.bool_]]:
    """Boolean masks (fit, score) that put each cluster wholly on one side.

    ``TIME`` orders clusters by the earliest close in them and fits on the
    first half of markets; ``RANDOM`` draws half the clusters with a seed.
    """
    units = frame["unit"].to_numpy(dtype=str)
    if how == TIME:
        first = frame.groupby("unit")["close_ts"].min().sort_values(kind="mergesort")
        sizes = frame["unit"].value_counts().reindex(first.index).to_numpy()
        cum = np.cumsum(sizes)
        cut = int(np.searchsorted(cum, cum[-1] / 2.0))
        fit_units = set(first.index[: cut + 1])
    elif how == RANDOM:
        names = np.unique(units)
        rng = np.random.default_rng(seed)
        fit_units = set(names[rng.permutation(names.size)[: names.size // 2]])
    else:
        raise ValueError(f"unknown split {how!r}")
    fit = np.array([u in fit_units for u in units])
    return fit, ~fit


def _row(
    frame: pd.DataFrame, sample: str, venue: str, days: int, how: str, n_boot: int, seed: int
) -> dict[str, float | int | str]:
    fit, score = split_clusters(frame, how, _seed(seed, "split", sample, venue, days))
    p = frame["price"].to_numpy(dtype=np.float64)
    y = frame["outcome"].to_numpy(dtype=np.float64)
    iso = isotonic_fit(p[fit], y[fit])
    ps, ys, q = p[score], y[score], iso(p[score])
    in_sample = cal.brier(iso(p[fit]), y[fit]) - cal.brier(p[fit], y[fit])
    edges = _edges(sample)
    raw = cal.brier_decomposition(ps, ys, edges)
    rec = cal.brier_decomposition(q, ys, edges)
    codes = cal.cluster_codes(frame["unit"].to_numpy(dtype=str)[score])

    def change(weights: Array | None) -> Array:
        return np.array([cal.brier(q, ys, weights) - cal.brier(ps, ys, weights)])

    draws = cal.cluster_bootstrap(change, codes, n_boot, _seed(seed, "iso", sample, venue, days))
    low, high = cal.percentile_interval(draws)
    sub = frame[score]
    return {
        "sample": sample,
        "venue": venue,
        "days_before_close": days,
        "split": how,
        "fit_markets": int(fit.sum()),
        **{f"score_{k}": v for k, v in _counts(sub).items()},
        "brier_price": cal.brier(ps, ys),
        "brier_recalibrated": cal.brier(q, ys),
        "change": float(change(None)[0]),
        "change_low": float(low[0]),
        "change_high": float(high[0]),
        "change_in_sample": in_sample,
        "reliability_price": raw.reliability,
        "reliability_recalibrated": rec.reliability,
        "resolution_price": raw.resolution,
        "resolution_recalibrated": rec.resolution,
        "uncertainty": raw.uncertainty,
        "within_bin_price": raw.within_bin,
        "within_bin_recalibrated": rec.within_bin,
    }


def out_of_sample_table(
    obs: pd.DataFrame, n_boot: int, seed: int, splits: tuple[str, ...] = (TIME, RANDOM)
) -> pd.DataFrame:
    """Brier score of the price and of the isotonic map, on clusters the map never saw."""
    before = obs[obs["kind"] == "before_close"]
    rows: list[dict[str, float | int | str]] = []
    for sample in (LIVE, ALL):
        subset = take(before, sample)
        for (venue, days), frame in subset.groupby(["venue", "days"], sort=True):
            frame = frame.reset_index(drop=True)
            if frame["unit"].nunique() < 4:
                continue
            for how in splits:
                rows.append(_row(frame, sample, str(venue), int(days), how, n_boot, seed))
    return pd.DataFrame(rows)


def curves(obs: pd.DataFrame, days: int = config.PRIMARY_HORIZON_DAYS) -> pd.DataFrame:
    """The isotonic map fitted on every live price at one horizon, per venue, for the figure."""
    before = take(obs[(obs["kind"] == "before_close") & (obs["days"] == days)], LIVE)
    out = []
    for venue, frame in before.groupby("venue", sort=True):
        iso = isotonic_fit(
            frame["price"].to_numpy(dtype=np.float64), frame["outcome"].to_numpy(dtype=np.float64)
        )
        grid = np.linspace(config.LIVE_LOW, config.LIVE_HIGH, 91)
        out.append(pd.DataFrame({"venue": venue, "price": grid, "recalibrated": iso(grid)}))
    return pd.concat(out, ignore_index=True)
