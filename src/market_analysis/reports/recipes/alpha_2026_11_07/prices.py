"""Screen the shared cache using the preserved alpha trend and risk features."""
from dataclasses import fields
import json

import pandas as pd

from market_analysis import CacheStore, Instrument, ReportConfig, price_frame
from market_analysis.paths import CACHE_DIR
from market_analysis.screening import technical_metrics
from market_analysis.storage import atomic_csv
from market_analysis.utils import atomic_json

EXPORT_SYMBOLS = [
    "AXTI",
    "AAOI",
    "VIAV",
    "TSEM",
    "OUST",
    "BKSY",
    "AEHR",
    "CRCL",
    "005930.KS",
    "FSLR",
    "TE",
    "INOD",
    "SIVEF",
    "SPY",
    "QQQ",
    "^VIX",
]


from market_analysis.reports.recipe_replay import replay_job


@replay_job('alpha-2026-11-07', 'output/runs/investment-research/alpha_2026-11-07')
def main(work):
    folder = work
    store = CacheStore(ReportConfig(data_mode="cache_only"))
    universe_path = folder / "technical_screen.json"
    universe = (
        {row["symbol"] for row in json.loads(universe_path.read_text())} if universe_path.exists() else None
    )
    prices = {}
    for metadata_path in sorted((CACHE_DIR / "yahoo/daily/parquet").glob("*.json")):
        if universe is not None and metadata_path.stem not in universe:
            continue
        metadata = json.loads(metadata_path.read_text())
        item = Instrument(
            **{field.name: metadata[field.name] for field in fields(Instrument) if field.name in metadata}
        )
        raw, _ = store.load(item)
        if raw is not None:
            raw = raw.loc[:"2026-11-06"]
            if not raw.empty:
                prices[item.symbol] = raw
    if "SPY" not in prices:
        raise ValueError("SPY history is required for relative-strength screening")
    spy = price_frame(prices["SPY"]).Close
    rows = []
    for symbol, raw in prices.items():
        metrics, adjusted = technical_metrics(symbol, raw, spy)
        rows.append(metrics)
        if symbol in EXPORT_SYMBOLS:
            atomic_csv(adjusted, folder / f"{symbol}_adjusted.csv")
    table = pd.DataFrame(rows)
    table["rs63_percentile_cache"] = table.ret63.rank(pct=True) * 100
    atomic_csv(table, folder / "technical_screen.csv", index=False)
    atomic_json(folder / "technical_screen.json", json.loads(table.to_json(orient="records")))
    print(table.loc[table.symbol.isin(EXPORT_SYMBOLS)].round(3).to_string(index=False))
    print(
        "Universe",
        len(table),
        "above50",
        int((table.price > table.ma50).sum()),
        "above200",
        int((table.price > table.ma200).sum()),
        "rules8",
        int(table.template_count.eq(8).sum()),
    )


if __name__ == "__main__":
    main()
