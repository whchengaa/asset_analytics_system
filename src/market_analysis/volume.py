"""Volume/open/close ranking converted from volume_price_checker.ipynb.

History is obtained through the shared provider, completed-session rules and cache.
The volume average includes the latest session, matching the original notebook.
"""
import numpy as np
import pandas as pd

from .workflows import create_report

FIELDS = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]


def get_field(data: pd.DataFrame, field: str, symbols: list[str]) -> pd.DataFrame:
    """Accept historical notebook/yfinance field-first or ticker-first frames."""
    if isinstance(data.columns, pd.MultiIndex):
        if field in data.columns.get_level_values(0):
            result = data[field].copy()
        elif field in data.columns.get_level_values(1):
            result = data.xs(field, axis=1, level=1).copy()
        else:
            return pd.DataFrame(index=data.index, columns=symbols, dtype=float)
    else:
        if field not in data.columns:
            return pd.DataFrame(index=data.index, columns=symbols, dtype=float)
        result = data[[field]].copy()
        result.columns = [symbols[0]]
    if isinstance(result, pd.Series):
        result = result.to_frame(name=symbols[0])
    return result.reindex(columns=symbols)


def daily_history(frames, categories, window=50):
    parts = []
    for symbol, raw in frames.items():
        frame = raw.reindex(columns=FIELDS).copy().sort_index()
        frame = frame.loc[~frame.index.duplicated(keep="last")].dropna(subset=["Close"])
        frame.columns = frame.columns.str.replace(" ", "_")
        frame["Volume_50D_MA"] = frame["Volume"].rolling(window, min_periods=window).mean()
        frame.insert(0, "Category", categories[symbol])
        frame.insert(0, "Ticker", symbol)
        frame.index.name = "Date"
        parts.append(frame.reset_index())
    if not parts:
        raise ValueError("No usable daily history. Inspect run status before ranking.")
    return pd.concat(parts, ignore_index=True).sort_values(["Date", "Ticker"]).reset_index(drop=True)


def rank_latest(history):
    rows = []

    def percent(a, b):
        return (a / b - 1) * 100 if pd.notna(b) and b != 0 else np.nan

    for symbol, frame in history.groupby("Ticker", sort=False):
        frame = frame.sort_values("Date")
        valid = frame.dropna(subset=["Open", "Close"])
        if valid.empty:
            continue
        latest = valid.iloc[-1]
        previous = frame.loc[frame["Date"].lt(latest["Date"])].dropna(subset=["Close"])
        if previous.empty:
            continue
        prior = previous.iloc[-1]
        average = latest["Volume_50D_MA"]
        rows.append(
            {
                "Ticker": symbol,
                "Category": latest["Category"],
                "Latest_Session": latest["Date"],
                "Previous_Close": prior["Close"],
                "Open": latest["Open"],
                "Market": latest["Close"],
                "Open_vs_Previous_Close_%": percent(latest["Open"], prior["Close"]),
                "Market_vs_Previous_Close_%": percent(latest["Close"], prior["Close"]),
                "Market_vs_Open_%": percent(latest["Close"], latest["Open"]),
                "Volume_Today": latest["Volume"],
                "Volume_50D_MA": average,
                "Volume_Today_vs_50D_MA_%": latest["Volume"] / average * 100
                if pd.notna(average) and average != 0
                else np.nan,
            }
        )
    if not rows:
        raise ValueError("No ticker has a valid open, close and previous session.")
    result = (
        pd.DataFrame(rows).sort_values("Open_vs_Previous_Close_%", ascending=False).reset_index(drop=True)
    )
    result.index = pd.RangeIndex(1, len(result) + 1, name="Rank")
    result["Latest_Session"] = pd.to_datetime(result["Latest_Session"]).dt.strftime("%Y-%m-%d")
    return result


def run_volume(config, watchlist, *, provider=None, progress=print):
    report = create_report(config, watchlist=watchlist, provider=provider, progress=progress)
    status = report.update()
    categories = {item.symbol: item.category for item in report.instruments}
    history = daily_history(report.frames, categories, config.volume_ma_window)
    return history, rank_latest(history), status
