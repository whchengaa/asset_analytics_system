"""Reusable trend-template, relative-strength, volatility and drawdown research.

These research features use prior-session volume averages, while the converted
volume checker deliberately retains its original average including today's bar.
"""
import numpy as np
import pandas as pd

from .prices import average_volume, true_range

from .config import ReportConfig
from .prices import add_indicators, price_frame


def technical_metrics(symbol, raw, benchmark_close):
    """Calculate all features used by the saved alpha screening/report recipes."""
    raw = raw.sort_index().loc[lambda frame: ~frame.index.duplicated(keep="last")]
    if raw.empty:
        raise ValueError(f"{symbol}: no prices to screen")
    frame = add_indicators(price_frame(raw), ReportConfig())
    close, high, low, volume = frame.Close, frame.High, frame.Low, frame.Volume
    count, price = len(frame), float(close.iloc[-1])
    window = frame.loc[frame.index >= frame.index[-1] - pd.Timedelta(weeks=52)]
    high52, low52 = float(window.High.max()), float(window.Low.min())
    averages = {n: frame[f"SMA_{n}"] for n in (10, 20, 50, 150, 200)}
    rules = [
        price > averages[150].iloc[-1],
        price > averages[200].iloc[-1],
        averages[150].iloc[-1] > averages[200].iloc[-1],
        averages[200].iloc[-1] > averages[200].iloc[-22] if count >= 222 else False,
        averages[50].iloc[-1] > max(averages[150].iloc[-1], averages[200].iloc[-1]),
        price > averages[50].iloc[-1],
        price >= 1.3 * low52,
        price >= 0.75 * high52,
    ]
    relative = close / benchmark_close.reindex(close.index).ffill()
    tr = true_range(frame, require_previous=False)
    drawdown = low / high.cummax() - 1
    trough = drawdown.idxmin()
    peak = high.loc[:trough].idxmax()
    previous_volume = average_volume(volume, 50, include_current=False, min_periods=1).iloc[-1]

    def change(period):
        return float((price / close.iloc[-period - 1] - 1) * 100) if count > period else np.nan

    row = dict(
        symbol=symbol,
        date=str(frame.index[-1].date()),
        price=price,
        raw_close=float(raw.Close.iloc[-1]),
        bars=count,
        high52=high52,
        high52date=str(window.High.idxmax().date()),
        low52=low52,
        from_high=(price / high52 - 1) * 100,
        from_low=(price / low52 - 1) * 100,
        dd_max=float(drawdown.min() * 100),
        dd_peak_date=str(peak.date()),
        dd_trough_date=str(trough.date()),
        ma200_up=bool(rules[3]),
        template_count=sum(bool(rule) for rule in rules),
        rs6w=float((relative.iloc[-1] / relative.iloc[-31] - 1) * 100) if count > 30 else np.nan,
        ret63=change(63),
        atr14=float(tr.tail(14).mean()),
        vol_ratio=float(volume.iloc[-1] / previous_volume) if previous_volume > 0 else np.nan,
        adv20=float((volume * close).tail(20).mean()),
        high20=float(high.tail(20).max()),
        low20=float(low.tail(20).min()),
        high5=float(high.tail(5).max()),
        low5=float(low.tail(5).min()),
        day_ret=change(1),
        high_prevday=float(high.iloc[-2]) if count > 1 else np.nan,
        low_prevday=float(low.iloc[-2]) if count > 1 else np.nan,
        rules=list(map(bool, rules)),
    )
    row.update({f"ma{n}": float(series.iloc[-1]) for n, series in averages.items()})
    row["trend7"] = sum(bool(rule) for rule in rules[2:]) + int(bool(rules[0]) and bool(rules[1]))
    return row, frame


def filter_summary(summary, *, markets=(), categories=(), sort_column=None, ascending=False):
    """Filter/sort numeric screening rows without limiting the report export."""
    result = summary.copy()
    if markets:
        result = result.loc[result["Market"].isin(markets)]
    if categories:
        result = result.loc[result["Category"].isin(categories)]
    if sort_column:
        if sort_column not in result:
            raise ValueError(f"Unknown sort column: {sort_column}")
        result = result.sort_values(sort_column, ascending=ascending, na_position="last")
    return result.reset_index(drop=True)


def preview_figures(report, summary, *, timeframe=None, page=1, page_size=5):
    """Yield the requested chart-preview page in the shared category order.

    Callers own the returned figures and should close them after displaying or saving.
    """
    if page < 1 or page_size < 1:
        raise ValueError("Page and page size must be positive")
    matches = set(summary["Symbol"])
    symbols = [item.symbol for item in report.instruments if item.symbol in matches]
    start = (page - 1) * page_size
    for symbol in symbols[start : start + page_size]:
        yield symbol, report.plot_stock(symbol, timeframe or report.config.timeframe)
