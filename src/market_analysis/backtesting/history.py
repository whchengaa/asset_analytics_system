"""Verified cached inputs, calendar alignment, and dated filter decisions."""
from dataclasses import asdict, dataclass, replace

import numpy as np
import pandas as pd

from ..cache import CacheStore
from ..calendars import MarketClock, utc_timestamp
from ..config import ReportConfig
from ..constants import MARKETS, YIELD_SYMBOLS
from ..ingestion import cached_instrument
from ..metrics import MetricSeries
from ..paths import PROJECT_DIR, project_output, run_root
from ..prices import price_frame, repair_split_prices, weekly_bars
from ..screen_rules import evaluate_rule, screen_results
from ..workflows import load_rows
from .config import symbol
from .membership import Membership, load_membership


def evaluate(rule, frame):
    key = next(iter(rule)) if len(rule) == 1 else None
    if key in {"cross_below", "cross_above"}:
        a, b = ("<", ">=") if key == "cross_below" else (">", "<=")
        clause = rule[key]
        return evaluate_rule({**clause, "op": a}, frame) & evaluate_rule(
            {**clause, "op": b}, frame
        ).shift()
    if key in {"all", "any"}:
        result = pd.Series(key == "all", index=frame.index, dtype="boolean")
        for child in rule[key]:
            value = evaluate(child, frame)
            result = result & value if key == "all" else result | value
        return result
    if key == "not":
        return ~evaluate(rule[key], frame)
    if key in {"lag", "consecutive", "recent"}:
        n = rule[key]["sessions"]
        value = evaluate(rule[key]["rule"], frame)
        if key == "lag":
            return value.shift(n)
        # Recent includes the current session. Use nullable logical reductions.
        numeric = value.astype(float)
        known = numeric.notna().rolling(n, min_periods=1).sum()
        passed = numeric.fillna(0).rolling(n, min_periods=1).sum()
        result = passed.gt(0) if key == "recent" else passed.eq(n)
        decisive = passed.gt(0) if key == "recent" else known.gt(passed)
        return result.astype("boolean").where(decisive | known.eq(n))
    return evaluate_rule(rule, frame)


def metric_frame(bars, index, definitions):
    out = pd.DataFrame(np.nan, index=index, columns=[m.name for m in definitions])
    if not definitions or bars.empty:
        return out
    consecutive = index.get_indexer(bars.index)
    groups = np.cumsum(np.r_[True, np.diff(consecutive) != 1])
    for _, segment in bars.groupby(groups, sort=False):
        series = MetricSeries(segment)
        for metric in definitions:
            values = series.series(metric)
            out.loc[values.index, metric.name] = values
    return out


@dataclass
class History:
    item: object
    schedule: pd.DataFrame
    bars: pd.DataFrame
    provider: pd.DataFrame
    features: pd.DataFrame
    metadata: dict


class Dataset:
    def __init__(self, settings):
        raw = settings.raw
        self.now = utc_timestamp(raw.get("as_of"))
        if raw.get("analytics_inputs"):
            from .models import load_models

            raw["analytics_evidence"] = load_models(raw, self.now)
        report = ReportConfig(data_mode="cache_only", cache_format=raw.get("cache_format", "parquet"),
                              price_basis=raw["price_basis"], close_delay_minutes=raw["close_delay_minutes"])
        self.cache_dir = report.cache_dir
        cache = CacheStore(report)
        self.clock = MarketClock(self.now, settings.start, report.close_delay_minutes)
        self.membership = None
        if "universe_history" in raw:
            rows = load_membership(project_output(PROJECT_DIR / raw["universe_history"]), self.now)
            raw["membership_records"] = rows
            self.membership = Membership(rows)
        self.symbols, self.categories = self.selection(raw, cache)
        self.coverage, self.frames = {}, {}
        outcome_end = pd.Timestamp(raw.get("outcome_end", settings.end))
        # Read a small display buffer beyond the outcome cutoff where available.
        buffer = max(14, raw["chart_after"] * 3, max(raw.get("horizons", [0])) * 3 + 7)
        end = outcome_end + pd.Timedelta(days=buffer)
        other = {route["symbol"] for route in raw.get("fx", {}).values()}
        other.update(raw.get("signal_sources", {}).values())
        if "benchmark" in raw:
            other.add(raw["benchmark"])
        self.fx = raw.get("fx", {}).copy()
        for ticker in sorted(set(self.symbols) | other):
            self._load(ticker, cache, settings, end, outcome_end)
        if settings.mode == "backtest":
            # Conventional Yahoo pairs are used only if the cached identity confirms
            # the FX quote currency. Explicit routes override discovery.
            base = raw["base_currency"]
            for currency in sorted({h.item.currency for h in self.frames.values()} - {base}):
                if currency in self.fx:
                    continue
                for name, quote, backwards in ((currency + base + "=X", base, False),
                                               (base + currency + "=X", currency, True)):
                    if name not in self.coverage:
                        self._load(name, cache, settings, end, outcome_end)
                    h = self.frames.get(name)
                    if h is not None and h.item.asset_type == "fx" and h.item.currency == quote:
                        self.fx[currency] = {"symbol": name, "invert": backwards}
                        break

    @staticmethod
    def selection(raw, cache):
        if "symbols" in raw:
            rows = [{"symbol": name} for name in raw["symbols"]]
        elif "membership_records" in raw:
            rows = raw["membership_records"]
        elif "watchlist" in raw:
            rows = load_rows(project_output(PROJECT_DIR / raw["watchlist"]))
        else:
            folder = cache.paths("placeholder")[0].parent
            rows = [{"symbol": path.stem} for path in folder.glob(f"*.{cache.config.cache_format}")]
        categories = {symbol(row["symbol"]): row.get("category") for row in rows
                      if row.get("enabled", True)}
        if not categories:
            raise ValueError("Selection has no tickers")
        return sorted(categories), categories

    def _load(self, ticker, cache, settings, end, outcome_end):
        try:
            item = cached_instrument(ticker, cache)
            if item is None:
                raise ValueError("No price cache and identity metadata")
            if item.symbol != ticker or item.market not in MARKETS:
                raise ValueError("Unsupported cached identity or market calendar")
            provider, metadata = cache.load(item)
            observed_at = metadata.get("observed_at") if metadata else None
            availability = ("unknown" if not observed_at else
                            "observed_by_cutoff" if utc_timestamp(observed_at) <= self.now else "observed_after_cutoff")
            if settings.raw.get("price_revision_policy") == "verified_by_cutoff" and availability != "observed_by_cutoff":
                raise ValueError(f"Exact price revision availability is {availability} at the run cutoff")
            if provider is None or provider.empty:
                raise ValueError("Empty price cache")
            latest = self.clock.latest_completed(item.market)
            if item.asset_type == "index" and ticker in YIELD_SYMBOLS:
                item = replace(item, asset_type="sovereign_yield")
            ratios = provider["Stock Splits"].where(provider["Stock Splits"].gt(0), 1)
            factors = ratios.iloc[::-1].cumprod().iloc[::-1] / ratios
            provider = provider.loc[:latest]
            if provider.empty:
                raise ValueError("No completed cached observations at the cutoff")
            provider, repairs = repair_split_prices(provider)
            provider["Split Factor"] = factors.reindex(provider.index)
            start = min(provider.index[0], settings.start)
            schedule = self.clock.schedule(item.market, start, end).loc[start:end].copy()
            schedule["available"] = schedule["close"] + pd.Timedelta(
                minutes=settings.raw["close_delay_minutes"]
            )
            open_col = "open" if "open" in schedule else "market_open"
            schedule["opening"] = (pd.to_datetime(schedule[open_col], utc=True) if open_col in schedule
                                   else schedule.index.tz_localize("UTC"))
            bars = price_frame(provider.loc[provider.index.intersection(schedule.index)], settings.raw["price_basis"])
            daily = tuple(m for m in settings.metrics if m.timeframe == "daily")
            weekly = tuple(m for m in settings.metrics if m.timeframe == "weekly")
            features = metric_frame(bars, schedule.index, daily)
            features["daily.status"] = np.where(schedule.index.isin(bars.index), "fresh", "missing")
            if weekly:
                rule = "W-SUN" if item.market == "CRYPTO" else "W-FRI"
                expected = self.clock.completed_weeks(item.market, rule, start)
                expected = expected.loc[expected.session.ge(start) & expected.session.le(schedule.index[-1])]
                week_bars = weekly_bars(bars, item, self.clock, require_coverage=True)
                week_bars = week_bars.loc[week_bars.index.intersection(expected.index)]
                values = metric_frame(week_bars, expected.index, weekly)
                values["weekly.status"] = np.where(expected.index.isin(week_bars.index), "fresh", "missing")
                values.index = pd.DatetimeIndex(expected.session)
                features = features.join(values.reindex(schedule.index, method="ffill"))
            self.frames[ticker] = History(item, schedule, bars, provider, features,
                                          {**metadata, "study_latest_completed": date_text(latest)})
            requested = schedule.loc[settings.start:min(outcome_end, latest)].index
            observed = bars.index.intersection(requested)
            warmup = bars.index[bars.index < settings.start]
            coverage = {
                **asdict(item), "category": self.categories.get(ticker) or item.category,
                "status": "usable" if len(observed) else "outside_requested_period",
                "source_sha256": metadata["sha256"], "source_metadata": metadata,
                "revision_availability": availability,
                "split_repairs": repairs, "first_cached": date_text(provider.index[0]),
                "last_cached": date_text(provider.index[-1]), "first_observation": date_text(observed.min()),
                "last_observation": date_text(observed.max()), "observations": len(observed),
                "warmup_start": date_text(warmup.min()), "warmup_end": date_text(warmup.max()),
                "missing_sessions": [date_text(d) for d in requested.difference(observed)
                                     if d >= bars.index.min()],
                "latest_completed_session": date_text(latest),
                "metric_coverage": {m.name: int(features.loc[settings.start:outcome_end, m.name].notna().sum())
                                    for m in settings.metrics},
            }
            if self.membership:
                coverage["historical_listing_ids"] = sorted(self.membership.ids[ticker])
            self.coverage[ticker] = coverage
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            self.frames.pop(ticker, None)
            self.coverage[ticker] = {"symbol": ticker, "status": "unavailable", "reason": str(exc)}


def date_text(value):
    return value.strftime("%Y-%m-%d") if pd.notna(value) else None


def screens(dataset, settings):
    """Compute historical cross-sectional selection as of actual availability."""
    raw = settings.raw
    if not settings.screen and "screen_archive" not in raw:
        return {}, []
    histories = {ticker: dataset.frames[ticker] for ticker in dataset.symbols if ticker in dataset.frames}
    eligible, log = {}, []
    if "screen_archive" in raw:
        archive = project_output(PROJECT_DIR / raw["screen_archive"])
        legacy_backtests = PROJECT_DIR / "output/research/backtests"
        if not archive.is_file() and archive.is_relative_to(legacy_backtests):
            archive = project_output(run_root("backtests") / archive.relative_to(legacy_backtests))
        data = pd.read_csv(archive, dtype={"symbol": "string"})
        data["available_at"] = data["available_at"].map(utc_timestamp)
        # A blank symbol row is a complete, empty publication. Optional priority
        # is zero-based and belongs to the publishing screen.
        data["symbol"] = data["symbol"].map(lambda value: symbol(value) if pd.notna(value) and value.strip() else None)
        if data.duplicated(["available_at", "symbol"]).any():
            raise ValueError("Duplicate ticker in an archived filter snapshot")
        data = data.loc[data.available_at.le(dataset.now)]
        groups = {}
        saved = []
        for stamp, group in data.groupby("available_at", sort=True):
            if group.symbol.isna().any():
                if len(group) != 1 or ("priority" in group and group.priority.notna().any()):
                    raise ValueError("An empty screen snapshot cannot contain members or a priority")
                groups[stamp] = {}
                saved.append({"available_at": stamp.isoformat(), "symbol": None})
                continue
            if "priority" in group:
                ranks = pd.to_numeric(group.priority, errors="raise")
                if ranks.isna().any() or sorted(ranks.tolist()) != list(range(len(group))):
                    raise ValueError("Screen priorities must be unique and contiguous from zero")
                pairs = sorted(zip(group.symbol, map(int, ranks)), key=lambda pair: pair[1])
            else:
                pairs = list((ticker, rank) for rank, ticker in enumerate(sorted(group.symbol)))
            groups[stamp] = dict(pairs)
            for ticker, rank in pairs:
                row = {"available_at": stamp.isoformat(), "symbol": ticker}
                if "priority" in group:
                    row["priority"] = rank
                saved.append(row)
        raw["archived_screen_rows"] = saved
        times = pd.DatetimeIndex(groups)
        for ticker, h in histories.items():
            for date, stamp in h.schedule.loc[:settings.end, "available"].loc[lambda s: s <= dataset.now].items():
                pos = times.searchsorted(stamp, side="right") - 1 if len(times) else -1
                rank = groups[times[pos]].get(ticker) if pos >= 0 else None
                eligible[ticker, date] = rank
                log.append({"symbol": ticker, "session": date, "available_at": stamp,
                            "screen_at": times[pos] if pos >= 0 else None, "priority": rank,
                            "result": "passed" if rank is not None else "not_selected"})
        return eligible, log

    from ..fundamentals.research import ResearchFacts

    facts = ResearchFacts(dataset.cache_dir, settings.screen.metrics, dataset.now, histories,
                          pinned=raw.get("fundamentals_commits")) if getattr(dataset, "cache_dir", None) else None
    if facts is not None and facts.metrics:
        raw["fundamentals_commits"] = facts.pinned
    changed = {}
    lag = raw["screen_lag"] + raw["screen_valid_sessions"]
    for ticker, h in histories.items():
        active = h.schedule.loc[:settings.end, "available"].loc[lambda s: s <= dataset.now]
        first = max(0, active.index.searchsorted(settings.start) - lag)
        for i, stamp in enumerate(active):
            changed.setdefault(stamp, []).append((ticker, active.index[i], i >= first))
    latest = {}
    for stamp, updates in sorted(changed.items()):
        latest.update((ticker, date) for ticker, date, _ in updates)
        active = [(ticker, date) for ticker, date, needed in updates if needed]
        if not active:
            continue
        rows = []
        for ticker, date in sorted(latest.items()):
            h = histories[ticker]
            row = h.features.loc[date].to_dict()
            rows.append({**row, "symbol": ticker, "market": h.item.market, "asset_type": h.item.asset_type,
                         "category": dataset.coverage[ticker]["category"]})
        membership = getattr(dataset, "membership", None)
        if membership is not None:
            rows = [row for row in rows if membership.eligible(row["symbol"], latest[row["symbol"]], stamp)]
            if not rows:
                continue
        snapshot = pd.DataFrame(rows).set_index("symbol")
        if facts is not None and facts.metrics:
            snapshot = facts.join(snapshot, stamp)
        frame, matches, _ = screen_results(settings.screen, snapshot)
        priority = {ticker: i for i, ticker in enumerate(matches.index)}
        for ticker, date in active:
            eligible[ticker, date] = priority.get(ticker)
            decision = frame.loc[ticker].to_dict() if ticker in frame.index else {"result": "outside_screen"}
            log.append({**decision, "symbol": ticker, "session": date, "available_at": stamp,
                        "priority": priority.get(ticker)})
    return eligible, log


def qualification(dataset, settings, selected, ticker):
    index = dataset.frames[ticker].schedule.index
    if not settings.screen and "screen_archive" not in settings.raw:
        rank = pd.Series(0.0, index=index)
        date = pd.Series(pd.NaT, index=index, dtype="datetime64[ns]")
    else:
        rank = pd.Series([selected.get((ticker, date)) for date in index], index=index, dtype=float)
        date = pd.Series(index, index=index).where(rank.notna())
        lag = settings.raw["screen_lag"]
        limit = settings.raw["screen_valid_sessions"] - 1
        if limit and "screen_archive" not in settings.raw:
            rank, date = rank.ffill(limit=limit), date.ffill(limit=limit)
        rank, date = rank.shift(lag), date.shift(lag)
    membership = getattr(dataset, "membership", None)
    if membership is not None:
        eligible = [membership.eligible(ticker, session, stamp) is not None
                    for session, stamp in dataset.frames[ticker].schedule.available.items()]
        rank = rank.where(eligible)
    return rank, date
