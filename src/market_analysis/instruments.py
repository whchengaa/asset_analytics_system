"""Watchlist validation, metadata resolution and legacy notebook import."""
from __future__ import annotations

import ast
import json
import re
import time
from pathlib import Path
from dataclasses import asdict, dataclass, replace
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
from .constants import MARKETS
from .cache import CacheStore
from .provider import YahooProvider
from .network import DownloadPaused
from .utils import atomic_json
from .storage import asset_lock
from .calendars import utc_timestamp


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    market: str
    currency: str
    asset_type: str = "stock"
    category: str = ""
    metadata_note: str = ""
    metadata_error: str = ""

    def frozen_identity(self):
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @property
    def timezone(self):
        return MARKETS.get(self.market, (None, "UTC"))[1]


def load_watchlist(path: str | Path) -> list[Instrument]:
    """Legacy full-metadata CSV loader; the notebook uses resolve_watchlist now."""
    table = pd.read_csv(path, dtype=str, keep_default_na=False)
    required = {"symbol", "name", "market", "currency", "asset_type", "category", "enabled"}
    if not required.issubset(table.columns):
        raise ValueError(f"Watchlist is missing: {sorted(required - set(table.columns))}")
    instruments, seen = [], set()
    for row in table.to_dict("records"):
        flag = row["enabled"].strip().lower()
        if flag not in {"true", "false", "1", "0", "yes", "no"}:
            raise ValueError(f"Invalid enabled value for {row['symbol']}: {flag}")
        if flag in {"false", "0", "no"}:
            continue
        symbol, market = row["symbol"].strip().upper(), row["market"].strip().upper()
        if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^=\-]*", symbol):
            raise ValueError(f"Invalid Yahoo symbol: {symbol!r}; use BTC-USD style for crypto.")
        if market not in MARKETS:
            raise ValueError(f"Invalid market for {symbol}: use {', '.join(MARKETS)}")
        suffix = {"HK": ".HK", "SH": ".SS", "SZ": ".SZ"}.get(market)
        if suffix and not symbol.endswith(suffix):
            raise ValueError(f"{symbol}: market {market} requires Yahoo suffix {suffix}.")
        if market == "TW" and not symbol.endswith((".TW", ".TWO")):
            raise ValueError(f"{symbol}: market TW requires Yahoo suffix .TW or .TWO.")
        if symbol in seen:
            raise ValueError(f"Duplicate symbol: {symbol}")
        if not row["currency"].strip():
            raise ValueError(f"{symbol}: currency is required.")
        seen.add(symbol)
        instruments.append(
            Instrument(
                symbol,
                row["name"].strip() or symbol,
                market,
                row["currency"].strip().upper(),
                row["asset_type"].strip().lower(),
                row["category"].strip(),
            )
        )
    if not instruments:
        raise ValueError("Enable at least one instrument in the watchlist.")
    return instruments


def watchlist_rows(rows):
    """Validate the three user-editable fields before any network calls."""
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"symbol", "category", "enabled"}:
            raise ValueError("Each watchlist row must contain only symbol, category and enabled.")
        if not isinstance(row["enabled"], bool):
            raise ValueError("enabled must be True or False.")
        symbol = str(row["symbol"]).strip().upper()
        if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^=\-]*", symbol):
            raise ValueError(f"Invalid Yahoo symbol: {symbol!r}.")
        if symbol in seen:
            raise ValueError(f"Duplicate symbol: {symbol}")
        seen.add(symbol)
        if row["enabled"]:
            result.append({"symbol": symbol, "category": str(row["category"]).strip(), "enabled": True})
    if not result:
        raise ValueError("Enable at least one symbol in WATCHLIST.")
    return result


def notebook_watchlist(path):
    """Read the literal WATCHLIST for the CLI without executing notebook code."""
    notebook = json.loads(Path(path).read_text(encoding="utf-8"))
    for cell in notebook["cells"]:
        if cell.get("cell_type") != "code":
            continue
        try:
            tree = ast.parse("".join(cell.get("source", [])))
        except SyntaxError:  # cells with IPython magic are not the watchlist cell
            continue
        for statement in tree.body:
            if isinstance(statement, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "WATCHLIST" for t in statement.targets
            ):
                return watchlist_rows(ast.literal_eval(statement.value))
    raise ValueError("Notebook must contain a literal WATCHLIST list of dictionaries.")


def instrument_from_yahoo(symbol, category, info):
    quote_type = str(info.get("quoteType", "")).upper()
    exchange = str(info.get("exchange", "")).upper()
    timezone = info.get("exchangeTimezoneName", info.get("timezone", ""))
    if quote_type == "CURRENCY" or exchange == "CCY":
        market = "FX"
    elif quote_type == "CRYPTOCURRENCY" or exchange == "CCC":
        market = "CRYPTO"
    elif exchange in {"HKG", "HKSE"} or (symbol.endswith(".HK") and timezone == "Asia/Hong_Kong"):
        market = "HK"
    elif exchange in {"SHH", "SSE"} or (symbol.endswith(".SS") and timezone == "Asia/Shanghai"):
        market = "SH"
    elif exchange in {"SHZ", "SZSE"} or (symbol.endswith(".SZ") and timezone == "Asia/Shanghai"):
        market = "SZ"
    elif exchange in {"TAI", "TWO"} or (symbol.endswith((".TW", ".TWO")) and timezone == "Asia/Taipei"):
        market = "TW"
    elif exchange in {"JPX", "TYO"} or (symbol.endswith(".T") and timezone == "Asia/Tokyo"):
        market = "JP"
    elif exchange in {"KSC", "KOE"} or (symbol.endswith((".KS", ".KQ")) and timezone == "Asia/Seoul"):
        market = "KR"
    elif exchange == "PAR" or (symbol.endswith(".PA") and timezone == "Europe/Paris"):
        market = "FR"
    elif quote_type == "FUTURE" and exchange in {"CME", "CMX", "NYM", "CBT"}:
        market = "US_FUTURES"
    elif quote_type == "INDEX" and exchange in {"CGI", "CXI"}:
        market = "CBOE"
    elif exchange in {
        "NMS",
        "NGM",
        "NCM",
        "NYQ",
        "ASE",
        "PCX",
        "BTS",
        "BATS",
        "NYS",
        "NAS",
        "NASDAQ",
    } or timezone in {"America/New_York", "US/Eastern"}:
        market = "US"
    else:
        raise ValueError(f"Unsupported or missing Yahoo exchange metadata: {exchange!r}, {timezone!r}.")
    currency = info.get("currency")
    metadata_note = ""
    if not currency and quote_type == "INDEX":
        currency = "POINTS"
        metadata_note = "Yahoo supplies no currency for this index; levels are shown in points."
    if not currency:
        raise ValueError("Yahoo did not return a quote currency.")
    asset_type = {"CRYPTOCURRENCY": "crypto", "ETF": "etf", "EQUITY": "stock", "INDEX": "index", "CURRENCY": "fx"}.get(
        quote_type, quote_type.lower() or "stock"
    )
    return Instrument(
        symbol,
        info.get("longName") or info.get("shortName") or symbol,
        market,
        str(currency).upper(),
        asset_type,
        category,
        metadata_note=metadata_note,
    )


def resolve_watchlist(rows, config, provider=None, progress=print):
    """Fetch/cache metadata once, preserving a row for each failed symbol.

    cache_only never constructs a network provider. Older OHLCV metadata can be
    used offline while upgrading from the original CSV-based notebook.
    """
    rows = watchlist_rows(rows)
    now, resolved, pending = utc_timestamp(config.as_of), {}, []
    cached_values = {}
    root = config.cache_dir / "yahoo" / "instrument_metadata"
    notify = progress or (lambda message: None)
    for row in rows:
        symbol = row["symbol"]
        path = root / f"{symbol}.json"
        cached = None
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("symbol") != symbol:
                    raise ValueError("Metadata symbol mismatch.")
                cached = instrument_from_yahoo(symbol, row["category"], payload["yahoo"])
                age = now - utc_timestamp(payload["fetched_at"])
                fresh = pd.Timedelta(0) <= age < pd.Timedelta(days=config.metadata_refresh_days)
                if age < pd.Timedelta(0):
                    cached = replace(cached, metadata_note="Instrument metadata was observed after the requested cutoff")
                    refresh_age = utc_timestamp() - utc_timestamp(payload["fetched_at"])
                    fresh = pd.Timedelta(0) <= refresh_age < pd.Timedelta(days=config.metadata_refresh_days)
            except (ValueError, KeyError, TypeError):
                cached, fresh = None, False
        else:
            fresh = False
        if cached is None:
            # Recover existing metadata without fetching prices or requiring CSV.
            _, old_path = CacheStore(config).paths(symbol)
            if old_path.exists():
                try:
                    old = json.loads(old_path.read_text(encoding="utf-8"))
                    cached = Instrument(
                        symbol,
                        old["name"],
                        old["market"],
                        old["currency"],
                        old.get("asset_type", "stock"),
                        row["category"],
                    )
                except (KeyError, ValueError, TypeError):
                    pass
        if cached is not None:
            cached_values[symbol] = cached
        if cached is not None and (
            (fresh and config.data_mode != "full_refresh") or config.data_mode == "cache_only"
        ):
            resolved[symbol] = cached
        elif config.data_mode != "cache_only":
            pending.append(row)
    if pending:
        notify(f"Fetching instrument metadata for {len(pending)} symbol(s); subsequent runs reuse it.")
        provider = provider or YahooProvider(config)

        def describe(row):
            error = None
            for attempt in range(config.max_attempts):
                try:
                    info = provider.describe(row["symbol"])
                    item = instrument_from_yahoo(row["symbol"], row["category"], info)
                    return item, info, utc_timestamp()
                except DownloadPaused:
                    raise
                except Exception as exc:
                    error = exc
                    if attempt + 1 < config.max_attempts:
                        time.sleep(config.retry_delay * 2**attempt)
            raise error

        with ThreadPoolExecutor(max_workers=config.download_threads) as executor:
            jobs = {executor.submit(describe, row): row for row in pending}
            for future in as_completed(jobs):
                row = jobs[future]
                symbol = row["symbol"]
                try:
                    item, info, observed = future.result()
                    # Store just the descriptive fields, not the large info payload.
                    fields = [
                        "longName",
                        "shortName",
                        "currency",
                        "quoteType",
                        "exchange",
                        "exchangeTimezoneName",
                        "timezone",
                    ]
                    with asset_lock(config.cache_dir):
                        atomic_json(root / f"{symbol}.json", {
                            "symbol": symbol, "fetched_at": observed.isoformat(),
                            "yahoo": {key: info[key] for key in fields if key in info},
                        })
                    resolved[symbol] = (replace(item, metadata_note="Instrument metadata was observed after the requested cutoff")
                                        if observed > now and config.as_of else item)
                except DownloadPaused:
                    raise
                except Exception as exc:
                    if symbol in cached_values:
                        resolved[symbol] = replace(
                            cached_values[symbol],
                            metadata_note=f"Metadata refresh failed; using cached fields: {exc}",
                        )
                    else:
                        resolved[symbol] = Instrument(
                            symbol, symbol, "UNKNOWN", "--", category=row["category"], metadata_error=str(exc)
                        )
    for row in rows:
        if row["symbol"] not in resolved:
            symbol = row["symbol"]
            resolved[symbol] = Instrument(
                symbol,
                symbol,
                "UNKNOWN",
                "--",
                category=row["category"],
                metadata_error="No cached instrument metadata; run update once to fetch Yahoo fields.",
            )
    return [resolved[row["symbol"]] for row in rows]
