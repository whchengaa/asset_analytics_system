"""Verified listing identity, session-aligned prices and frozen screen replay."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import io
import json
import re

import numpy as np
import pandas as pd

from .assets import sha256
from .calendars import MarketClock, utc_timestamp
from .feature_cache import source_signature
from .ingestion import cached_instrument
from .instruments import Instrument
from .patterns import pattern_asset_type
from .prices import covered_price_bars, repair_split_prices
from .valuations import positive_number

SYMBOL = re.compile(r"[A-Z0-9^][A-Z0-9.^=\-]*")
OHLCV = ("Open", "High", "Low", "Close", "Volume")
TV_EXCHANGES = {"NASDAQ": "NASDAQ", "N": "NYSE", "A": "AMEX", "P": "AMEX", "Z": "CBOE", "F": "TXSE"}
TV_SECTORS = {
    "Communications": "Communication Services", "Consumer Durables": "Consumer Cyclical",
    "Consumer Non-Durables": "Consumer Defensive", "Electronic Technology": "Technology",
    "Energy Minerals": "Energy", "Finance": "Financial Services", "Health Services": "Healthcare",
    "Health Technology": "Healthcare", "Industrial Services": "Industrials", "Business Services": "Industrials",
    "Non-Energy Minerals": "Basic Materials", "Process Industries": "Basic Materials",
    "Producer Manufacturing": "Industrials", "Technology Services": "Technology", "Transportation": "Industrials",
    "Utilities": "Utilities", "Retail Trade": "Consumer Cyclical", "Consumer Services": "Consumer Cyclical",
}
UNKNOWN = "Unclassified"


def listing_snapshot(path, *, cutoff=None):
    payload = json.loads(path.read_bytes())
    rows = payload["selection"]
    symbols = {row["symbol"] for row in rows if row["market"] == "US" and pattern_asset_type(row["asset_type"]) == "stock"}
    excluded = Counter(row.get("directory_kind") for row in payload["unresolved_listings"] if row["symbol"] not in symbols)
    sources = payload["sources"]
    if cutoff is not None and (not sources or any(
        not source.get("captured_at") or utc_timestamp(source["captured_at"]) > cutoff for source in sources
    )):
        raise ValueError("Listing snapshot sources must be dated at or before the screen cutoff")
    return rows, {"file": str(path.resolve()), "sha256": sha256(path), "sources": sources,
                  "excluded_directory_records": dict(excluded)}


def load_us_scanner_rows(request_path, snapshot_path):
    """Read a saved TradingView quote snapshot keyed by verified US symbol."""
    fields = json.loads(request_path.read_bytes())["columns"]
    rows = {}
    for entry in json.loads(snapshot_path.read_bytes())["data"]:
        row = dict(zip(fields, entry["d"], strict=True))
        symbol = row["name"].replace(".", "-")
        if symbol != entry["s"].split(":", 1)[1].replace(".", "-") or symbol in rows or row["currency"] != "USD":
            raise ValueError(f"Invalid TradingView identity {entry['s']}")
        rows[symbol] = row
    return rows


def load_quotes(path, expected, now, *, clock=None):
    payload = json.loads(path.read_bytes())
    captured = utc_timestamp(payload["captured_at"])
    clock = clock or MarketClock(now, expected)
    session_close = clock.schedule("US").at[expected, "close"]
    delay = clock.now - clock.cutoff
    if captured > now or captured < session_close + delay:
        raise ValueError("The TradingView snapshot is outside the screening cutoff")
    market = payload["response"]
    if market["totalCount"] != len(market["data"]):
        raise ValueError("Incomplete TradingView snapshot")
    output = defaultdict(dict)
    for record in market["data"]:
        name, exchange, sector, cap, description, kind, _, *values = record["d"]
        if record["s"] != f"{exchange}:{name}" or len(values) % 6:
            raise ValueError(f"Unexpected TradingView record {record['s']}")
        dated = {}
        for offset in range(0, len(values), 6):
            stamp, opening, high, low, close, volume = values[offset:offset + 6]
            if stamp is None or not all(positive_number(x) is not None for x in (opening, high, low, close, volume)):
                continue
            day = pd.Timestamp(stamp, unit="s", tz="UTC").tz_convert("America/New_York").tz_localize(None).normalize()
            if day > expected or not 0 < low <= min(opening, close) <= max(opening, close) <= high:
                continue
            dated[day] = dict(zip(OHLCV, (opening, high, low, close, volume), strict=True))
        output[name.replace(".", "-")][exchange] = {
            "ticker": record["s"], "name": description, "kind": kind, "sector": sector,
            "cap": positive_number(cap), "bars": dated,
        }
    return output, {"file": str(path.resolve()), "sha256": sha256(path), "captured_at": captured.isoformat(),
                    "url": payload["url"]}


def _quote_for(row, quotes):
    options = quotes.get(row["symbol"], {})
    venues = {TV_EXCHANGES.get(item.get("exchange")) for item in row.get("source_records", [])}
    matches = [quote for venue, quote in options.items() if venue in venues]
    return matches[0] if len(matches) == 1 else {}


def _add_quote_bars(raw, dated, sessions):
    """Append only a contiguous tail with verified same-venue price overlap."""
    latest = raw.index[-1]
    additions = sessions[sessions > latest]
    if additions.empty or any(day not in dated for day in additions) or latest not in dated:
        return raw, []
    common = raw.index.intersection(list(dated))[-2:]
    price_fields = list(OHLCV[:4])
    for day in common:
        old = raw.loc[day, price_fields].to_numpy()
        new = [dated[day][field] for field in price_fields]
        if not np.allclose(old, new, rtol=0.0015, atol=0.001):
            return raw, []
    close_chain = np.array([raw.at[latest, "Close"], *[dated[day]["Close"] for day in additions]])
    if np.any(np.abs(np.diff(np.log(close_chain))) > np.log(1.5)):
        return raw, []
    records = [[day.date().isoformat(), dated[day]] for day in additions]
    return append_verified_bars(raw, records), records


def append_verified_bars(raw, records):
    if not records:
        return raw
    extra = pd.DataFrame([bar for _, bar in records], index=pd.DatetimeIndex([day for day, _ in records], name="Date"))
    if extra.index.min() <= raw.index[-1] or not extra.index.is_monotonic_increasing or not extra.index.is_unique:
        raise ValueError("Supplemental bars overlap or are out of order")
    # The screening and chart price basis is provider close, with no dividend adjustments.
    extra["Adj Close"] = extra["Close"]
    extra[["Dividends", "Stock Splits"]] = 0.0
    return pd.concat([raw, extra.reindex(columns=raw.columns)])


def saved_matches(folder, summary):
    """Verify the selected rows, identities and quote extensions before replay."""
    content = (folder / "matches.csv").read_bytes()
    digest = summary.get("output_sha256", {}).get("matches.csv")
    if digest and hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("Saved screen matches do not match their recorded checksum")
    return pd.read_csv(io.BytesIO(content), keep_default_na=False, na_values=[""], dtype={"symbol": str})


def sector_order(frame):
    return sorted(frame["sector"].value_counts().items(), key=lambda pair: (-pair[1], pair[0]))


def frozen_instrument(row, store, *, market=None, currency=None, asset_type=None, allow_unknown_currency=False):
    """New screens record the complete identity. Validate all surviving fields of older rows."""
    symbol = row["symbol"]
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
        raise ValueError(f"Invalid saved symbol: {symbol}")
    market = market or row.get("market")
    currency = currency or row.get("currency")
    asset_type = asset_type or row.get("asset_type")
    identity = row.get("source_identity")
    if isinstance(identity, str) and identity:
        item = Instrument(**json.loads(identity))
    elif market and currency and asset_type:
        item = Instrument(symbol, row.get("name") or symbol, market, currency, asset_type)
    else:
        # A surviving sidecar can prove the historical currency only if it
        # describes the same bytes. Old pattern runs did record market and kind.
        _, sidecar = store.paths(symbol)
        meta = json.loads(sidecar.read_text()) if sidecar.is_file() else {}
        if meta.get("sha256") == row.get("source_sha256") and meta:
            item = Instrument(**{key: meta[key] for key in Instrument.__dataclass_fields__ if key in meta})
        elif allow_unknown_currency and market and asset_type and not currency:
            item = Instrument(symbol, row.get("name") or symbol, market, "quote currency", asset_type)
        else:
            item = None
    if (item is None or item.symbol != symbol or item.metadata_error
            or (market and market != item.market) or (currency and currency != item.currency)
            or (asset_type and asset_type.replace("equity", "stock") != item.asset_type.replace("equity", "stock"))):
        raise ValueError(f"Saved instrument identity unavailable or inconsistent for {symbol}")
    return item


@dataclass(frozen=True)
class DailyHistory:
    bars: pd.DataFrame
    gaps: pd.DatetimeIndex
    digest: str | None
    observed_sessions: int
    observed_at: str | None


def daily_prices(store, clock, item, expected, *, contiguous=True, digest=None):
    observed_at = None
    if digest is None:
        signature = source_signature(store, item.symbol)
        raw, metadata = store.load(item)
        if source_signature(store, item.symbol) != signature:
            raise ValueError("Cached prices changed while being read; rerun the screen")
        if raw is None:
            return DailyHistory(pd.DataFrame(), pd.DatetimeIndex([]), None, 0, None)
        digest = metadata["sha256"]
        observed_at = metadata.get("observed_at")
    else:
        raw = store.load_revision(item, digest)
    raw = raw.loc[raw.index <= expected]
    if raw.empty:
        return DailyHistory(raw, pd.DatetimeIndex([]), digest, 0, observed_at)
    repaired, _ = repair_split_prices(raw)
    bars, gaps = covered_price_bars(repaired, item, clock, store.config.price_basis, "daily")
    selected = bars.loc[bars.index > gaps[-1]] if contiguous and len(gaps) else bars
    return DailyHistory(selected, gaps, digest, len(bars), observed_at)


def consecutive_us_history(raw, sessions):
    if raw.empty:
        return raw, "missing_prices"
    last_day = raw.index[-1]
    if last_day != sessions[-1]:
        return raw, "missing_cutoff_bar"
    bad_volume = raw.index[~np.isfinite(raw["Volume"]) | raw["Volume"].lt(0)]
    if last_day in bad_volume or raw.at[last_day, "Volume"] <= 0:
        return raw, "no_positive_cutoff_volume"
    interruptions = sessions[sessions >= raw.index[0]].difference(raw.index).union(bad_volume)
    if len(interruptions):
        raw = raw.loc[raw.index > interruptions[-1]]
    return raw, None


def frozen_us_history(row, store, sessions):
    # Both issuing US listing profiles explicitly require stock, USD and US.
    item = frozen_instrument(row, store, market="US", currency="USD", asset_type="stock")
    raw = store.load_revision(item, row["source_sha256"])
    raw, _ = repair_split_prices(raw.loc[raw.index.isin(sessions)])
    supplements = json.loads(row["supplemental_bars"])
    if any(pd.Timestamp(day) not in sessions for day, _ in supplements):
        raise ValueError(f"Supplemental bar outside saved sessions for {item.symbol}")
    raw = append_verified_bars(raw, supplements)
    raw, reason = consecutive_us_history(raw, sessions)
    if reason:
        raise ValueError(f"Saved price coverage differs for {item.symbol}: {reason}")
    if row.get("history_start") and pd.Timestamp(row["history_start"]) != raw.index[0]:
        raise ValueError(f"Saved history start differs for {item.symbol}")
    if row.get("sessions") is not None and int(row["sessions"]) != len(raw):
        raise ValueError(f"Saved history length differs for {item.symbol}")
    if not np.isclose(raw["Close"].iloc[-1], float(row["close"]), rtol=1e-9):
        raise ValueError(f"Saved close differs for {item.symbol}")
    return item, raw


def verified_us_history(listing, store, sessions, quotes, *, identity_reason="unverified_identity",
                        revision_cutoff=None):
    symbol = listing["symbol"]
    outcome = {"symbol": symbol, "name": listing.get("name") or symbol, "result": "unresolved"}
    try:
        item = cached_instrument(symbol, store)
        if item is None:
            return {**outcome, "reason": "missing_prices"}, None
        if item.symbol != symbol or (item.market, item.currency) != ("US", "USD") or item.metadata_error or (
            pattern_asset_type(item.asset_type) != pattern_asset_type(listing["asset_type"])
        ):
            return {**outcome, "reason": identity_reason}, None
        raw, metadata = store.load(item)
        observed = metadata.get("observed_at")
        if revision_cutoff is not None and (not observed or utc_timestamp(observed) > revision_cutoff):
            reason = "price_revision_after_cutoff" if observed else "price_revision_time_unknown"
            return {**outcome, "reason": reason, "source_observed_at": observed,
                    "source_sha256": metadata.get("sha256")}, None
        raw, _ = repair_split_prices(raw.loc[raw.index.isin(sessions)])
        if raw.empty:
            return {**outcome, "reason": "missing_prices"}, None
        quote = _quote_for(listing, quotes)
        raw, records = _add_quote_bars(raw, quote.get("bars", {}), sessions)
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        return {**outcome, "reason": "price_error", "detail": str(exc)}, None

    last_day = raw.index[-1]
    outcome.update(name=item.name, source_identity=item.frozen_identity(), source_observed_at=metadata.get("observed_at"),
                   tradingview_symbol=quote.get("ticker"), session=str(last_day.date()), source_sha256=metadata["sha256"],
                   price_source="Yahoo + TradingView" if records else "Yahoo",
                   supplemental_bars=json.dumps(records, separators=(",", ":")))
    raw, reason = consecutive_us_history(raw, sessions)
    if reason:
        return {**outcome, "reason": reason}, None
    outcome["sessions"] = len(raw)
    return outcome, (item, raw, quote)
