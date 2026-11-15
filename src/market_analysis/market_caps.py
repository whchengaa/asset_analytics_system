"""Current cached market caps converted with completed Yahoo FX observations."""
import pandas as pd

from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .ingestion import cached_instrument
from .metrics import MARKET_CAP_USD
from .valuations import cap_currency, positive_number, read_valuation


# Both FX prices are units of the quote currency per USD.
USD_FX_SYMBOLS = {"HKD": "USDHKD=X", "CNY": "CNY=X"}


def _fx_quote(currency, cache, expected):
    symbol = USD_FX_SYMBOLS.get(currency)
    if symbol is None:
        return None, None, None
    try:
        item = cached_instrument(symbol, cache)
        if item is None or item.market != "FX" or item.currency != currency:
            return symbol, None, None
        frame, _ = cache.load(item)
        if frame is not None:
            frame = frame.loc[:expected]
            if not frame.empty:
                return symbol, str(frame.index[-1].date()), positive_number(frame["Close"].iloc[-1])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return symbol, None, None


def market_cap_frame(symbols, config, *, now=None, snapshots=None):
    """Independently track cap and FX freshness. No network requests."""
    now = utc_timestamp(now)
    ttl = pd.Timedelta(hours=config.valuation_refresh_hours)
    expected_fx = MarketClock(now, now.date(), config.close_delay_minutes).latest_completed("FX")
    cache = CacheStore(config)
    valuation_root = config.cache_dir / "yahoo" / "valuations"
    quotes, rows = {}, []
    for symbol in symbols:
        snapshot = (snapshots or {}).get(symbol)
        if snapshot is None:
            try:
                snapshot = read_valuation(valuation_root, symbol)
            except (OSError, ValueError, TypeError, KeyError):
                snapshot = {}
        currency = cap_currency(snapshot.get("market_cap_currency"))
        cap = positive_number(snapshot.get("market_cap"))
        row = {
            "fundamental.market_cap": cap,
            "fundamental.currency": currency,
            "fundamental.fetched_at": snapshot.get("fetched_at"),
            "fundamental.fx_symbol": None,
            "fundamental.fx_date": None,
            "fundamental.fx_rate": None,
            MARKET_CAP_USD: None,
            "fundamental.status": "missing",
            "fundamental.reason": "missing_market_cap",
        }
        rows.append(row)
        if snapshot.get("status") == "failed":
            row.update({"fundamental.status": "failed", "fundamental.reason": "valuation_fetch_failed"})
        if cap is None:
            continue
        if currency is None:
            row["fundamental.reason"] = "missing_cap_currency"
            continue
        try:
            age = now - utc_timestamp(snapshot["fetched_at"])
            if pd.isna(age) or age < pd.Timedelta(0):
                raise ValueError("Invalid snapshot time")
        except (ValueError, TypeError, KeyError):
            row["fundamental.reason"] = "invalid_snapshot_time"
            continue
        fx_stale = False
        rate = 1.0
        if currency != "USD":
            if currency not in quotes:
                quotes[currency] = _fx_quote(currency, cache, expected_fx)
            fx_symbol, fx_date, rate = quotes[currency]
            row.update({"fundamental.fx_symbol": fx_symbol, "fundamental.fx_date": fx_date,
                        "fundamental.fx_rate": rate})
            if rate is None:
                row["fundamental.reason"] = "missing_fx" if fx_symbol else "unsupported_cap_currency"
                continue
            fx_stale = fx_date != str(expected_fx.date())
        usd_cap = positive_number(cap / rate)
        if usd_cap is None:
            row["fundamental.reason"] = "invalid_usd_market_cap"
            continue
        cap_stale = age >= ttl or snapshot.get("status") == "stale"
        row.update({
            MARKET_CAP_USD: usd_cap,
            "fundamental.status": "stale" if cap_stale or fx_stale else "fresh",
            "fundamental.reason": "stale_market_cap" if cap_stale else "stale_fx" if fx_stale else "available",
        })
    return pd.DataFrame(rows, index=pd.Index(symbols, name="symbol"))
