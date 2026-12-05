"""Current Yahoo valuation snapshots, separate from historical chart prices."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import re
import time

import pandas as pd
from filelock import FileLock

from .provider import YahooProvider
from .network import DownloadPaused
from .utils import atomic_json
from .storage import asset_lock
from .calendars import utc_timestamp


RATIOS = {
    "Current P/E (TTM)": "trailing_pe",
    "Forward P/E": "forward_pe",
    "Current P/S (TTM)": "trailing_ps",
    "Forward P/S (next FY)": "forward_ps",
}
SCHEMA_VERSION = 1
SUBUNIT_CURRENCIES = {"GBp", "GBX", "ZAc", "ILA"}


def positive_number(value):
    """Missing, nonpositive, and nonfinite multiples are unavailable, never zero."""
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def cap_currency(value):
    if isinstance(value, str) and value not in SUBUNIT_CURRENCIES and re.fullmatch(r"[A-Z]{3}", value):
        return value
    return None


def yahoo_valuation(yf, symbol, session=None):
    kwargs = {"session": session} if session is not None else {}
    ticker = yf.Ticker(symbol, **kwargs)
    info = ticker.get_info() or {}
    if not info:
        raise ValueError("Yahoo returned no valuation quote data.")
    values = {
        "trailing_pe": positive_number(info.get("trailingPE")),
        "forward_pe": positive_number(info.get("forwardPE")),
        "trailing_ps": positive_number(info.get("priceToSalesTrailing12Months")),
        "forward_ps": None,
        "market_cap": None,
        "market_cap_currency": None,
        "notes": "",
    }
    # Funds, indices and crypto typically have no corporate revenue estimates.
    if info.get("quoteType") != "EQUITY":
        values[
            "notes"
        ] = "Next fiscal-year corporate revenue estimates are not available for this asset type."
        return values
    market_cap = positive_number(info.get("marketCap"))
    quote_unit = info.get("currency")
    quote_currency = cap_currency(quote_unit)
    values.update(market_cap=market_cap, market_cap_currency=quote_currency,
                  regular_market_time=positive_number(info.get("regularMarketTime")),
                  regular_market_price=positive_number(info.get("regularMarketPrice")))
    try:
        estimates = ticker.get_revenue_estimate()
        revenue = positive_number(estimates.loc["+1y", "avg"])
        revenue_currency = (
            estimates.loc["+1y", "currency"]
            if "currency" in estimates.columns
            else info.get("financialCurrency")
        )
        if pd.isna(revenue_currency) or not revenue_currency:
            revenue_currency = info.get("financialCurrency")
        if revenue is None or market_cap is None:
            raise ValueError(
                "Positive market capitalization and next fiscal-year revenue estimate are required."
            )
        if isinstance(quote_unit, str) and quote_unit in SUBUNIT_CURRENCIES:
            raise ValueError("Market-cap currency units are ambiguous; forward P/S is unavailable.")
        if not revenue_currency or not quote_currency:
            raise ValueError("Missing market-cap or revenue currency; forward P/S is unavailable.")
        revenue_currency = str(revenue_currency).upper()
        rate = 1.0
        if quote_currency != revenue_currency:
            fx_symbol = f"{quote_currency}{revenue_currency}=X"
            fx = yf.Ticker(fx_symbol, **kwargs).get_info() or {}
            rate = positive_number(fx.get("regularMarketPrice")) or positive_number(fx.get("currentPrice"))
            if rate is None:
                raise ValueError(
                    f"No {quote_currency}/{revenue_currency} FX quote; forward P/S is unavailable."
                )
        values.update(
            forward_ps=positive_number(market_cap * rate / revenue),
            next_fy_revenue=revenue,
            revenue_currency=revenue_currency,
            revenue_period="+1y",
            fx_rate=rate,
            notes="Forward P/S = market cap / next fiscal-year consensus revenue"
            + (f"; converted {quote_currency} to {revenue_currency}." if rate != 1 else "."),
        )
    except Exception as exc:
        # A missing forecast or FX quote must not discard the other three ratios.
        values["notes"] = f"Forward P/S unavailable: {exc}"
    return values


def load_valuations(instruments, config, provider=None, progress=print, now=None, *, require_market_cap=False):
    """Fetch each enabled symbol at most once per TTL; retain good data on failures.

    Timestamps use the actual retrieval time, independent of a chart's as_of.
    Offline runs read caches without creating directories, locks, or providers.
    """
    now = utc_timestamp(now)
    root = config.cache_dir / "yahoo" / "valuations"
    if config.data_mode == "cache_only":
        return _load_valuations(instruments, config, root, now, provider, progress, require_market_cap)
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / ".update.lock"), timeout=1):
        return _load_valuations(instruments, config, root, now, provider, progress, require_market_cap)


def read_valuation(root, symbol):
    payload = json.loads((root / f"{symbol}.json").read_text(encoding="utf-8"))
    if payload["symbol"] != symbol or payload["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Valuation cache identity or version mismatch.")
    if not all(key in payload for key in RATIOS.values()):
        raise ValueError("Incomplete valuation cache.")
    return payload


def _load_valuations(instruments, config, root, now, provider, progress, require_market_cap):
    resolved, cached, pending = {}, {}, []
    for item in instruments:
        payload = None
        try:
            payload = read_valuation(root, item.symbol)
            age = now - utc_timestamp(payload["fetched_at"])
            fresh = pd.Timedelta(0) <= age < pd.Timedelta(hours=config.valuation_refresh_hours)
        except (OSError, ValueError, KeyError, TypeError):
            payload, fresh = None, False
        if payload is not None:
            cached[item.symbol] = payload
        if payload is not None and (
            config.data_mode == "cache_only"
            or (
                fresh and config.data_mode != "full_refresh"
                and (not require_market_cap or {"market_cap", "market_cap_currency"} <= payload.keys())
            )
        ):
            resolved[item.symbol] = dict(payload)
            if not fresh:
                resolved[item.symbol].update(
                    status="stale",
                    notes="Cached snapshot is outside the refresh interval. " + payload.get("notes", ""),
                )
        elif config.data_mode != "cache_only":
            pending.append(item.symbol)
        else:
            resolved[item.symbol] = {
                "status": "unavailable",
                "notes": "No cached valuation; run update once.",
            }
    if not pending:
        return resolved
    if progress:
        progress(f"Fetching current valuation snapshots for {len(pending)} symbol(s).")
    provider = provider if callable(getattr(provider, "valuation", None)) else YahooProvider(config)

    def fetch(symbol):
        for attempt in range(config.max_attempts):
            try:
                values = dict(provider.valuation(symbol))
                for key in RATIOS.values():
                    values[key] = positive_number(values.get(key))
                count = sum(values[key] is not None for key in RATIOS.values())
                if require_market_cap:
                    values["market_cap"] = positive_number(values.get("market_cap"))
                    values["market_cap_currency"] = cap_currency(values.get("market_cap_currency"))
                return {
                    **values,
                    "symbol": symbol,
                    "schema_version": SCHEMA_VERSION,
                    "fetched_at": now.isoformat(),
                    "status": "fresh" if count == 4 else ("partial" if count else "unavailable"),
                }
            except DownloadPaused:
                raise
            except Exception:
                if attempt + 1 == config.max_attempts:
                    raise
                time.sleep(config.retry_delay * 2**attempt)

    captures = []
    by_symbol = {item.symbol: item for item in instruments}
    archive_quotes = isinstance(provider, YahooProvider)
    with ThreadPoolExecutor(max_workers=config.download_threads) as executor:
        jobs = {executor.submit(fetch, symbol): symbol for symbol in pending}
        for future in as_completed(jobs):
            symbol = jobs[future]
            try:
                payload = future.result()
                if archive_quotes and by_symbol[symbol].market in {"US", "HK", "TW", "KR", "JP"}:
                    from .fundamentals.research import listing_for, quote_capture

                    captures.append(quote_capture(listing_for(by_symbol[symbol]), payload, utc_timestamp()))
                with asset_lock(config.cache_dir):
                    atomic_json(root / f"{symbol}.json", payload)
                resolved[symbol] = payload
            except Exception as exc:
                if symbol in cached:
                    resolved[symbol] = {
                        **cached[symbol],
                        "status": "stale",
                        "notes": f"Refresh failed; retained cached snapshot: {exc}",
                    }
                else:
                    resolved[symbol] = {"status": "failed", "notes": str(exc)}
    if captures:
        from .fundamentals.store import Store

        store = Store(config.cache_dir)
        for offset in range(0, len(captures), 256):
            store.publish("current-valuation-refresh", captures[offset:offset + 256])
    return resolved


def valuation_table(instruments, snapshots=None):
    rows = []
    for item in instruments:
        values = (snapshots or {}).get(item.symbol, {})
        rows.append(
            {
                "Symbol": item.symbol,
                "Name": item.name,
                "Market": item.market,
                **{label: positive_number(values.get(key)) for label, key in RATIOS.items()},
                "Market Cap": positive_number(values.get("market_cap")),
                "Market Cap Currency": cap_currency(values.get("market_cap_currency")),
                "Snapshot (UTC)": values.get("fetched_at"),
                "Status": values.get("status", "not loaded"),
                "Notes": values.get("notes", "Run the valuation update cell to load current ratios."),
            }
        )
    table = pd.DataFrame(rows)
    for column in (*RATIOS, "Market Cap"):
        table[column] = pd.to_numeric(table[column], errors="coerce")
    return table


def style_valuations(table):
    return (
        table.style.format(
            {**{column: "{:,.2f}x" for column in RATIOS}, "Market Cap": "{:,.0f}"},
            na_rep="N/A", escape="html",
        )
        .set_properties(**{"white-space": "nowrap", "font-size": "12px"})
        .set_table_styles(
            [{"selector": "th", "props": [("background-color", "#eaf0f6"), ("text-align", "left")]}]
        )
    )
