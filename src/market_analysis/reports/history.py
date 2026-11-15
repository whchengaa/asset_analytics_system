"""Validated lookup of saved research histories and shared-cache fallbacks."""
from pathlib import Path
import pandas as pd

from ..paths import CACHE_DIR, OUTPUT_DIR
from ..prices import add_indicators, price_frame
from ..config import ReportConfig


def _history_sources(folder, symbol):
    yield Path(folder) / (symbol.replace("^", "INDEX_") + "_ohlcv.csv")
    yield CACHE_DIR / "yahoo/daily/parquet" / f"{symbol}.parquet"
    safe = symbol.replace("^", "").replace("=", "_")
    for name in (
        f"{symbol}.parquet",
        f"{symbol}.csv",
        f"{symbol}_daily_source.csv",
        f"benchmark_{safe}.csv",
        f"{symbol}_adjusted.csv",
        f"{symbol}_fresh_adjusted.csv",
    ):
        yield from sorted(OUTPUT_DIR.rglob(name), reverse=True)


def research_history(folder, symbol, *, session, expected_close=None, min_bars=200):
    """Use an exact-date, exact-close captured history; never invent missing bars.

    Older adjustment bases may be present only in a historical report cache.
    Search those snapshots before rejecting a mismatched current cache.
    """
    seen, reasons = set(), []
    for path in _history_sources(folder, symbol):
        if not path.exists() or path.resolve() in seen:
            continue
        seen.add(path.resolve())
        try:
            raw = (
                pd.read_parquet(path)
                if path.suffix == ".parquet"
                else pd.read_csv(path, index_col=0, parse_dates=True)
            )
            raw = raw.sort_index().loc[:session]
            if raw.empty or str(raw.index[-1].date()) != str(session):
                continue
            if len(raw) < min_bars:
                # A short visible-chart export cannot replace indicator warm-up.
                reasons.append(f"{path}: fewer than {min_bars} warm-up bars")
                continue
            result = add_indicators(price_frame(raw), ReportConfig())
            if expected_close is not None and abs(float(result.Close.iloc[-1]) - expected_close) > 1e-6:
                reasons.append(f"{path}: historical close differs from saved research")
                continue
            for n in (10, 20, 50, 150, 200):
                result[f"MA{n}"] = result[f"SMA_{n}"]
            previous = result.Close.shift()
            tr = pd.concat(
                [result.High - result.Low, (result.High - previous).abs(), (result.Low - previous).abs()],
                axis=1,
            ).max(axis=1)
            result["ATR"] = tr.rolling(14).mean()
            result["V50"] = result.Volume.rolling(50).mean()
            result.attrs["source_snapshot"] = str(path)
            return result
        except (KeyError, ValueError, TypeError, OSError) as error:
            reasons.append(f"{path}: {error}")
    detail = reasons[0] if reasons else "no captured history for that session"
    raise ValueError(f"{symbol}: no complete snapshot matches {session} and the saved close; {detail}")
