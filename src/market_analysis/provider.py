"""The only Yahoo network adapter; imported lazily by update workflows."""
from __future__ import annotations

import pandas as pd
from functools import wraps
from .constants import EXTENDED_BAR_INTERVAL, MARKETS


def network_job(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.guard.job():
            try:
                return method(self, *args, **kwargs)
            finally:
                self.guard.check()  # yfinance can swallow transport errors
    return wrapped


class YahooProvider:
    def __init__(self, config, guard=None, *, internal_cache_dir=None):
        self.config = config
        self._prefetched_history = {}
        self._force_fresh_history = set()
        self.listing_timezones = {}
        import yfinance as yf

        self.yf = yf
        from .network import NetworkGuard, guarded_session
        from .universe_config import load_universe_config
        from .paths import CONFIG_DIR
        policy_path = CONFIG_DIR / "universe.toml"
        policy = load_universe_config(policy_path).rate_limit if policy_path.exists() else None
        self.guard = guard or NetworkGuard(policy)
        self.session = guarded_session(self.guard)
        location = internal_cache_dir or config.cache_dir / "yfinance_internal"
        location.mkdir(parents=True, exist_ok=True)
        yf.set_tz_cache_location(str(location))

    @network_job
    def describe(self, symbol):
        if getattr(getattr(self, "config", None), "metadata_source", "info") == "history":
            return self.history_metadata(symbol)
        ticker = self.yf.Ticker(symbol, session=self.session)
        info = dict(ticker.get_info() or {})
        if any(not info.get(key) for key in ("currency", "exchangeTimezoneName", "exchange", "quoteType")):
            history = ticker.get_history_metadata() or {}
            for key in (
                "currency",
                "exchangeTimezoneName",
                "exchangeName",
                "instrumentType",
                "longName",
                "shortName",
            ):
                if history.get(key) and not info.get(key):
                    info[key] = history[key]
            for source, target in [("exchangeName", "exchange"), ("instrumentType", "quoteType")]:
                if not info.get(target) and history.get(source):
                    info[target] = history[source]
        return info

    @network_job
    def valuation(self, symbol):
        from .valuations import yahoo_valuation

        return yahoo_valuation(self.yf, symbol, session=self.session)

    def fundamentals(self, listing, datasets, settings, last_success):
        from .fundamentals.yahoo import fetch_parts

        with self.guard.job():
            ticker = self.yf.Ticker(listing["symbol"], session=self.session)
            return fetch_parts(ticker, listing, datasets, settings, last_success, self.guard.check)

    @network_job
    def lookup_crypto(self, query, count=25):
        """Resolve Yahoo's own crypto identifiers, including numeric suffixes."""
        return self.yf.Lookup(query, session=self.session, timeout=self.config.timeout).get_cryptocurrency(count=count)

    @network_job
    def history_metadata(self, symbol):
        """Lightweight identity metadata without fetching corporate fundamentals."""
        expected_tz = getattr(self, "listing_timezones", {}).get(symbol)
        cache, seeded = None, False
        if expected_tz:
            cache = self.yf.cache.get_tz_cache()
            if cache.lookup(symbol) is None:
                # An official listing supplies a timezone hint.
                # The chart response below must verify it; no price/identity
                # field is inferred from this cache entry.
                cache.store(symbol, expected_tz)
                seeded = True
        try:
            history = self._history_metadata(symbol)
            if expected_tz:
                actual = history.get("exchangeTimezoneName")
                aliases = {"America/New_York": {"America/New_York", "US/Eastern"},
                           "Asia/Hong_Kong": {"Asia/Hong_Kong", "Hongkong"}}
                if actual not in aliases.get(expected_tz, {expected_tz}):
                    raise ValueError(f"Yahoo timezone {actual!r} conflicts with official listing timezone {expected_tz}")
            return history
        except BaseException:
            self._prefetched_history.pop(symbol, None)
            if seeded and cache.lookup(symbol) == expected_tz:
                cache.store(symbol, None)
            raise

    def configure_listing_timezones(self, rows):
        """Use only matching official listing records, never explicit guesses."""
        from .listing_sources import MAINLAND_ETF_SOURCES, SOURCES

        self.listing_timezones = {
            row["symbol"]: MARKETS[row["market"]][1]
            for row in rows
            if row["market"] in SOURCES
            and any(record.get("symbol") == row["symbol"]
                    and record.get("market") == row["market"]
                    and (record.get("source") in SOURCES[row["market"]]
                         or (row.get("asset_type") == "etf" and record.get("kind") == "etf"
                             and record.get("source")
                             and record["source"] == MAINLAND_ETF_SOURCES.get(row["market"])))
                    for record in row.get("source_records", []))
        }

    def _history_metadata(self, symbol):
        ticker = self.yf.Ticker(symbol, session=self.session)
        if self.config.prefetch_history_for_metadata and self.config.fetch_start:
            from .calendars import utc_timestamp

            start = pd.Timestamp(self.config.fetch_start).normalize()
            end = utc_timestamp(self.config.as_of).tz_localize(None).normalize() + pd.Timedelta(days=1)
            frame = ticker.history(
                start=str(start.date()), end=str(end.date()), interval="1d",
                actions=True, auto_adjust=False, back_adjust=False, repair=False,
                keepna=False, rounding=False, timeout=self.config.timeout,
            )
            self.guard.check()
            if frame is not None and not frame.empty:
                self._prefetched_history[symbol] = (start, end, frame)
        metadata = ticker.get_history_metadata() or {}
        # yfinance's metadata is lazy: converting the entire mapping to dict
        # also fetches trading-period details that identity checks do not need.
        fields = ("symbol", "longName", "shortName", "currency", "instrumentType",
                  "exchangeName", "exchangeTimezoneName", "timezone")
        history = {key: metadata.get(key) for key in fields if metadata.get(key) is not None}
        for source, target in (("exchangeName", "exchange"), ("instrumentType", "quoteType")):
            if history.get(source) and not history.get(target):
                history[target] = history[source]
        return history

    def fetch(self, symbols, start, end):
        self.guard.check()
        result, pending = {}, []
        for symbol in symbols:
            captured = self._prefetched_history.get(symbol)
            if captured is not None and captured[0] <= start and end <= captured[1]:
                # MarketReport applies the requested window, completion cutoff,
                # price validation and quarantine to this unmodified response.
                result[symbol] = captured[2].copy()
            else:
                pending.append(symbol)
        if pending:
            download_end = end
            if any(symbol in getattr(self, "_force_fresh_history", set()) for symbol in pending):
                from .calendars import utc_timestamp

                # yfinance caches historical-end responses internally. A future
                # exclusive end makes a real HTTP send; MarketReport still
                # filters to the original request/as_of window before use.
                download_end = max(
                    end, utc_timestamp().tz_localize(None).normalize() + pd.Timedelta(days=1)
                )
            result.update(self._download(
                pending, start=str(start.date()), end=str(download_end.date()),
                interval="1d", actions=True, ignore_tz=True,
            ))
        return result

    def discard_prefetched_history(self, symbol):
        """An invalid sample must not turn every retry into the same cache read."""
        self._prefetched_history.pop(symbol, None)
        if not hasattr(self, "_force_fresh_history"):
            self._force_fresh_history = set()
        self._force_fresh_history.add(symbol)

    def fetch_extended(self, symbols):
        return self._download(
            symbols,
            period="5d",
            interval=EXTENDED_BAR_INTERVAL,
            prepost=True,
            actions=False,
            ignore_tz=False,
        )

    def fetch_max_daily(self, symbols):
        """Request the complete daily history published by Yahoo."""
        return self._download(symbols, period="max", interval="1d", actions=True, ignore_tz=True)

    @network_job
    def _download(self, symbols, **kwargs):
        data = self.yf.download(
            tickers=list(symbols),
            auto_adjust=False,
            group_by="ticker",
            threads=self.config.download_threads,
            progress=False,
            timeout=self.config.timeout,
            session=self.session,
            multi_level_index=True,
            **kwargs,
        )
        result = {}
        if data is None or data.empty:
            return result
        for symbol in symbols:
            if isinstance(data.columns, pd.MultiIndex):
                if symbol in data.columns.get_level_values(0):
                    frame = data[symbol]
                    if "Close" in frame:
                        has_action = (frame["Capital Gains"].fillna(0).ne(0)
                                      if "Capital Gains" in frame else False)
                        result[symbol] = frame.loc[frame["Close"].notna() | has_action]
            elif len(symbols) == 1 and "Close" in data:
                result[symbol] = data
        return result
