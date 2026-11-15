"""Structural trade-plan rendering through the authoritative chart implementation."""
from pathlib import Path
import json
import pandas as pd
from ..paths import OUTPUT_DIR, project_output
from ..prices import price_frame, add_indicators
from ..config import ReportConfig
from ..charts import MA_COLOURS, BACKGROUND
from ..utils import atomic_json
from .charts import render_saved_frame

THEME_VERSION = "market-analysis-v1"


def make_charts(work, symbols=None, *, plans_path=None):
    work = project_output(work)
    data = json.loads(
        Path(plans_path or OUTPUT_DIR / "research/structural_trade_ranking_2026-11-01.json").read_text()
    )
    cutoff = pd.Timestamp(data["sources"]["equity_price_asof"])
    selected = [p for p in data["plans"] if symbols is None or p["symbol"] in symbols]
    if symbols is not None and {p["symbol"] for p in selected} != set(symbols):
        raise ValueError("Some requested symbols have no saved trade plan")
    audit = []
    for plan in selected:
        raw = pd.read_parquet(plan["cache_audit"]["cache_file"]).sort_index().loc[:cutoff]
        bars = add_indicators(price_frame(raw), ReportConfig())
        if abs(float(bars.Close.iloc[-1]) - plan["close"]) > 1e-6:
            raise ValueError(f"{plan['symbol']}: plan close differs from saved prices")
        for n in (10, 20, 50, 150, 200):
            if abs(float(bars[f"SMA_{n}"].iloc[-1]) - plan["ma"][str(n)]) > 1e-6:
                raise ValueError(f"{plan['symbol']}: MA{n} differs from plan")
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
                right_axis_close=plan["close"],
                ma10_value=plan["ma"]["10"],
            )
        )
    work.mkdir(parents=True, exist_ok=True)
    atomic_json(work / "chart_audit.json", audit)
    (work / "theme_version.txt").write_text(THEME_VERSION)
    return audit
