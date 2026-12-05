"""Render the alpha research snapshots with the shared chart engine."""
from market_analysis.reports.charts import render_saved_frame
from market_analysis import Instrument
import pandas as pd

SYMBOLS = [
    "VIAV",
    "INDI",
    "AXTI",
    "SOI.PA",
    "AAOI",
    "BKSY",
    "AKAM",
    "JAKK",
    "AEHR",
    "OUST",
    "FSLR",
    "005930.KS",
]


from market_analysis.reports.recipe_replay import replay_job


@replay_job('alpha-2026-11-07', 'output/runs/investment-research/alpha_2026-11-07')
def main(work):
    folder = work
    for symbol in SYMBOLS:
        frame = pd.read_csv(folder / f"{symbol}_fresh_adjusted.csv", index_col=0, parse_dates=True)
        currency = "KRW" if symbol.endswith(".KS") else "EUR" if symbol.endswith(".PA") else "USD"
        item = Instrument(
            symbol, symbol, "KR" if currency == "KRW" else "FR" if currency == "EUR" else "US", currency
        )
        render_saved_frame(symbol, frame, folder / "charts" / symbol, basis="provider_close", instrument=item)


if __name__ == "__main__":
    main()
