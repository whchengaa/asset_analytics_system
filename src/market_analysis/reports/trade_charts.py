"""Structural trade-plan rendering through the authoritative chart implementation."""
from pathlib import Path
import json
from math import isclose
import pandas as pd
from ..paths import OUTPUT_DIR, project_output
from ..prices import price_frame, add_indicators
from ..config import ReportConfig
from ..charts import MA_COLOURS, BACKGROUND
from ..utils import atomic_json
from .charts import render_saved_frame

THEME_VERSION = "market-analysis-v2"


def make_charts(work, symbols=None, *, plans_path=None):
    work = project_output(work)
    data = json.loads(
        Path(plans_path or OUTPUT_DIR / "runs/investment-research/structural_trade_ranking_2026-11-01.json").read_text()
    )
    cutoff = pd.Timestamp(data["sources"]["equity_price_asof"])
    selected = [p for p in data["plans"] if symbols is None or p["symbol"] in symbols]
    if symbols is not None and {p["symbol"] for p in selected} != set(symbols):
        raise ValueError("Some requested symbols have no saved trade plan")
    archived_prices = (
        OUTPUT_DIR / "runs/weekly/2026-11-08/movement_revision_20261109/cache_snapshots"
    )
    audit = []
    for plan in selected:
        expected = {"Close": plan["close"], **{f"SMA_{n}": plan["ma"][str(n)] for n in (10, 20, 50, 150, 200)}}
        for path in (Path(plan["cache_audit"]["cache_file"]), archived_prices / f"{plan['symbol']}.parquet"):
            if not path.is_file():
                continue
            raw = pd.read_parquet(path).sort_index().loc[:cutoff]
            if raw.empty or raw.index[-1] != cutoff:
                continue
            bars = add_indicators(price_frame(raw), ReportConfig())
            if all(isclose(bars[column].iloc[-1], value, rel_tol=0, abs_tol=1e-6)
                   for column, value in expected.items()):
                break
        else:
            raise ValueError(f"{plan['symbol']}: no saved prices match the plan close and moving averages")
        target = work / "charts" / f"{plan['rank']:02d}_{plan['symbol']}"
        render_saved_frame(
            plan["symbol"],
            raw,
            target,
            as_of=data["sources"]["report_asof_utc"],
            entry=plan["entry_band"][0],
            entry_high=plan["entry_band"][1],
            stop=plan["stop"],
            formats=("pdf", "png"),
            size_points=(922, 505),
        )
        visible = bars.loc[
            bars.index >= ReportConfig().chart_start(pd.Timestamp(data["sources"]["report_asof_utc"]))
        ]
        audit.append(
            dict(
                symbol=plan["symbol"],
                theme=THEME_VERSION,
                background=BACKGROUND,
                ma_colors=MA_COLOURS,
                first=str(visible.index[0].date()),
                last=str(visible.index[-1].date()),
                price_bars=len(visible),
                volume_bars=len(visible),
                shared_x_axis=True,
                price_source=str(path),
                right_axis_close=plan["close"],
                ma10_value=plan["ma"]["10"],
            )
        )
    work.mkdir(parents=True, exist_ok=True)
    atomic_json(work / "chart_audit.json", audit)
    (work / "theme_version.txt").write_text(THEME_VERSION)
    return audit
