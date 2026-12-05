"""Calculate the same screening features for the separately captured research set."""
import json
import pandas as pd

from market_analysis.prices import price_frame
from market_analysis.screening import technical_metrics
from market_analysis.storage import atomic_csv
from market_analysis.utils import atomic_json


from market_analysis.reports.recipe_replay import replay_job


@replay_job('alpha-2026-11-07', 'output/runs/investment-research/alpha_2026-11-07')
def main(work):
    folder = work
    source = folder / "fresh"
    spy = price_frame(pd.read_csv(source / "SPY.csv", index_col=0, parse_dates=True)).Close
    rows = []
    for path in sorted(source.glob("*.csv")):
        raw = pd.read_csv(path, index_col=0, parse_dates=True)
        if raw.empty:
            continue
        metrics, adjusted = technical_metrics(path.stem, raw, spy)
        rows.append(metrics)
        atomic_csv(adjusted, folder / f"{path.stem}_fresh_adjusted.csv")
        print(path.stem, adjusted.tail(6)[["High", "Low", "Close", "Volume"]].round(3).to_string())
    table = pd.DataFrame(rows)
    atomic_csv(table, folder / "fresh_technicals.csv", index=False)
    atomic_json(folder / "fresh_technicals.json", json.loads(table.to_json(orient="records")))
    print(table.round(3).to_string(index=False))


if __name__ == "__main__":
    main()
