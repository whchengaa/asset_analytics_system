"""Plot the canonical RS Rating in regional weekly-high chart books."""

from functools import partial

import numpy as np
import pandas as pd

from ..charts import _style_chart_axis
from ..relative_strength import RS_BENCHMARKS, RS_METHOD
from ..rs_history import load_ratings, rating_receipt
from ..storage import atomic_csv
from ..utils import atomic_json

RS_PURPLE = "#bd80ef"
RS_TITLE = "RS Rating"


def prepare_rs_ratings(run, config, summary, matches):
    first = config.chart_start(pd.Timestamp(config.as_of))
    evidence, provenance, result = [], {}, {}
    for market, rows in matches.groupby("market", sort=True):
        receipt = rating_receipt(market)
        benchmark = RS_BENCHMARKS[market][0]
        table = load_ratings(market, symbols=rows.symbol, receipt=receipt)
        table["session"] = pd.to_datetime(table.session)
        end = pd.Timestamp(summary["dates"][market]["end"])
        visible = table.loc[table.session.between(first, end)].assign(benchmark=benchmark)
        evidence.append(visible)
        grouped = {symbol: group.set_index("session").rating for symbol, group in visible.groupby("symbol")}
        for symbol in rows.symbol:
            result[symbol] = partial(draw_rs_rating, ratings=grouped.get(symbol, pd.Series(dtype=float)),
                                     benchmark=benchmark)
        if receipt is not None:
            provenance[market] = {"history": receipt["ratings"], "sha256": receipt["rating_sha256"]}
    if evidence:
        atomic_csv(pd.concat(evidence, ignore_index=True), run / "fred-rs-ratings.csv", index=False)
    atomic_json(run / "fred-rs-rating-method.json", {"method": RS_METHOD, "markets": provenance})
    return result


def draw_rs_rating(ax, x, selected, *, ratings, benchmark):
    _style_chart_axis(ax, y_grid=False)
    series = ratings.reindex(selected.index)
    ax.set_ylim(0, 99)
    ax.set_yticks([1, 50, 99])
    ax.plot(x, series.to_numpy(dtype=float, na_value=np.nan), color=RS_PURPLE, linewidth=1.4, zorder=3)
    latest = series.iloc[-1]
    value = str(int(latest)) if pd.notna(latest) else "N/A"
    ax.text(0, 1.04, f"{RS_TITLE} {value}   |   {benchmark}", transform=ax.transAxes,
            va="bottom", fontsize=8, color=RS_PURPLE)
