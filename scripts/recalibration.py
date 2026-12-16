"""Brier decomposition and isotonic recalibration scored out of sample.

    uv run python scripts/recalibration.py          # from data/, into results/
    uv run python scripts/recalibration.py --fast   # synthetic markets, into results_fast/

Reads the same downloads as reproduce.py and makes no network requests. For each
venue, horizon and price sample it fits an isotonic map from price to win rate on
half of the clusters and scores it on the other half, two ways: earlier clusters
against later ones, and a seeded random half.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reproduce
from plumbline import config, dataset, observe, recalibrate

ROOT = Path(__file__).resolve().parents[1]
NO_HALF_VENUE = f"{dataset.NOFLOOR_VENUE}, no 50c quotes"


def figure(curve: pd.DataFrame, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(5.2, 4.8))
    for venue, frame in curve.groupby("venue", sort=True):
        ax.plot(frame["price"] * 100, frame["recalibrated"] * 100, label=str(venue))
    ax.plot([0, 100], [0, 100], color="grey", lw=0.8, ls="--", label="calibrated")
    ax.set_xlabel("price seven days before close (cents)")
    ax.set_ylabel("isotonic win rate (%)")
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.legend(fontsize=8)
    ax.set_title("Isotonic map on all live prices, in sample")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast", action="store_true", help="synthetic data, fewer resamples")
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    out: Path = args.out or (ROOT / ("results_fast" if args.fast else "results"))
    out.mkdir(parents=True, exist_ok=True)
    n_boot = reproduce.FAST_BOOTSTRAPS if args.fast else reproduce.FULL_BOOTSTRAPS
    pairs, free_pairs, *_ = reproduce.synthetic() if args.fast else reproduce.real(args.data)
    obs = pd.concat(
        [observe.build_table(pairs), observe.build_table(free_pairs)], ignore_index=True
    )
    # Check: the no-floor sample without the quotes at exactly 50c, which are mostly
    # empty books. Kept as its own venue label so the rows sit beside the others.
    free = obs[obs["venue"] == dataset.NOFLOOR_VENUE]
    no_half = free[free["price"] != 0.5].assign(venue=NO_HALF_VENUE)
    table = recalibrate.out_of_sample_table(
        pd.concat([obs, no_half], ignore_index=True), n_boot, config.SEED
    )
    reproduce.write_table(out, "recalibration", table)
    figure(recalibrate.curves(obs), out / "recalibration.png")
    print(f"wrote recalibration table ({len(table)} rows) and figure to {out}")


if __name__ == "__main__":
    main()
