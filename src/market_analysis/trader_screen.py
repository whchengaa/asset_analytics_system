"""Run three cache-only US stock breakout profiles on the same session."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
import pandas as pd

from .assets import sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .discovery.inputs import classifications
from .discovery.settings import load_settings
from .paths import run_root
from .patterns import pattern_asset_type
from .screen_history import SYMBOL, verified_us_history
from .relative_strength import RS_METHOD
from .rs_history import load_ratings, rating_receipt
from .storage import atomic_csv
from .trader_fundamentals import growth_fields, statement_inputs
from .trader_patterns import brandt_signals, growth_signals
from .utils import atomic_json


@dataclass(frozen=True)
class TraderSettings:
    method: str
    min_price: float = 0.0
    max_base_depth: float = 0.15
    near_entry: float = 0.05
    max_extension: float = 0.05
    min_reward_risk: float = 2.0
    risk_fraction: float = 0.007
    min_volume_ratio: float = 1.4
    min_rs_rank: int = 85
    min_eps_rank: int = 81
    max_industry_rank: int = 20
    min_growth: float = 0.25
    min_roe: float = 0.17
    max_tightness: float = 0.03
    max_dry_volume: float = 0.80
    initial_stop_fraction: float = 0.07

    @classmethod
    def from_config(cls, values):
        if (not isinstance(values, dict) or not isinstance(values.get("method"), str)
                or values["method"] not in TRADER_FIELDS):
            raise ValueError("Use a known trader method (brandt, oneil, ryan) and supported settings")
        names = TRADER_FIELDS[values["method"]]
        if extra := values.keys() - names - {"method"}:
            raise ValueError(f"Unsupported trader settings for {values['method']}: {', '.join(sorted(extra))}")
        settings = cls(**values)
        ranks = {"min_rs_rank", "min_eps_rank", "max_industry_rank"}
        positive = {"min_price", "min_reward_risk", "min_volume_ratio"}
        for name in sorted(names):
            value = getattr(settings, name)
            if name in ranks:
                valid = type(value) is int and 1 <= value <= 99
            elif name in positive:
                valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
            else:
                valid = type(value) in (int, float) and 0 < value < 1
            if not valid or (name in {"min_reward_risk", "min_volume_ratio"} and value <= 0):
                raise ValueError(f"Invalid trader.{name}")
        return settings


GROWTH_FIELDS = {"min_price", "near_entry", "max_extension", "min_volume_ratio", "min_rs_rank",
                 "max_industry_rank", "initial_stop_fraction"}
TRADER_FIELDS = {
    "brandt": {"max_base_depth", "near_entry", "min_reward_risk", "risk_fraction"},
    "oneil": GROWTH_FIELDS | {"min_growth", "min_roe"},
    "ryan": GROWTH_FIELDS | {"min_eps_rank", "max_tightness", "max_dry_volume"},
}
GROWTH_MIN_BARS = {"oneil": 168, "ryan": 254}
PREFERENCE = {"confirmed_breakout": 5, "trigger_touched": 5, "price_only": 4,
              "intraday_only": 3, "setup": 2, "extended": 1}
OUTCOME_ORDER = {"passed": 2, "review": 1, "failed": 0}
MARKET_PROXIES = ("SPY", "QQQ")


def _percentile(values):
    return values.rank(method="average", pct=True).mul(100).apply(np.ceil).clip(1, 99)


def _market_evidence(store, sessions, revision_cutoff=None):
    quotes = {}
    for symbol in MARKET_PROXIES:
        saved, history = verified_us_history({"symbol": symbol, "asset_type": "etf"}, store, sessions, {},
                                            revision_cutoff=revision_cutoff)
        evidence = {key: saved.get(key) for key in ("session", "source_sha256", "source_observed_at", "reason")}
        if history is not None and len(history[1]) >= 70:
            close = history[1].Close
            average = close.rolling(50).mean()
            evidence.update(close=float(close.iloc[-1]), sma50=float(average.iloc[-1]),
                            sma50_20_sessions_ago=float(average.iloc[-21]),
                            uptrend=bool(close.iloc[-1] > average.iloc[-1] > average.iloc[-21]))
        quotes[symbol] = evidence
    votes = [v["uptrend"] for v in quotes.values() if "uptrend" in v]
    return (all(votes) if len(votes) == len(MARKET_PROXIES) else None), quotes


def _evaluate_growth(hit, row, settings, market):
    gates = {"rs_rating": (row.get("rs_rating"), settings.min_rs_rank),
             "industry_proxy": (-(row.get("industry_proxy", math.nan)), -settings.max_industry_rank)}
    if settings.method == "oneil":
        gates.update({field: (row.get(field), settings.min_growth) for field in
                      ("eps_yoy", "sales_yoy", "annual_eps_yoy_1", "annual_eps_yoy_2", "annual_eps_yoy_3")})
        gates["roe_proxy"] = (row.get("roe_proxy"), settings.min_roe)
        if hit["stage"] == "confirmed_breakout":
            gates["market_proxy"] = (market, 1)
    else:
        gates["eps_proxy"] = (row.get("eps_proxy"), settings.min_eps_rank)
    failed, missing = [], []
    for name, (value, threshold) in gates.items():
        if value is None or not math.isfinite(value):
            missing.append(name)
        elif value < threshold and not math.isclose(value, threshold, abs_tol=1e-12):
            failed.append(name)
    if hit["stage"] not in {"confirmed_breakout", "setup"}:
        failed.append(hit["stage"])
    status = "failed" if failed else "review" if missing else "passed"
    return {**hit, "result": status, "reason": ",".join(failed or missing) or hit["stage"],
            "failed_gates": ",".join(failed), "missing_gates": ",".join(missing)}


def _rankings(records, facts):
    price = pd.DataFrame(records.values()).set_index("symbol")
    if "return_126" not in price:
        return
    leaders = price.dropna(subset=["return_126"]).loc[lambda f: f["industry"].ne("unknown")]
    groups = (leaders.groupby(["industry", "issuer"])["return_126"].median()
              .groupby(level="industry").agg(["size", "median"]))
    ranks = groups.loc[groups["size"].ge(5), "median"].rank(ascending=False, method="min")
    price["industry_proxy"] = price["industry"].map(ranks)
    for symbol, value in price["industry_proxy"].dropna().items():
        records[symbol]["industry_proxy"] = float(value)
    for symbol, group in facts.groupby("symbol"):
        records[symbol].update(growth_fields(group))
    eps = pd.DataFrame({s: [r.get(c, math.nan) for c in ("eps_yoy", "prior_eps_yoy", "eps_cagr")]
                        for s, r in records.items() if "return_126" in r}).T.dropna()
    if not eps.empty:
        for symbol, value in _percentile(eps.rank(method="average", pct=True).mean(axis=1)).items():
            records[symbol]["eps_proxy"] = float(value)


def formation_order(hit):
    return (OUTCOME_ORDER[hit["result"]], PREFERENCE[hit["stage"]], hit.get("anchor_date", ""),
            hit.get("reward_risk", 0), hit.get("pattern", ""))


def run_trader_screens(screens, rows, config, *, workers=2, symbol=None, listing=None,
                       price_revision_policy="reconstruct"):
    config = replace(config, price_basis="provider_close", data_mode="cache_only")
    stock = {row["symbol"]: row for row in rows if row.get("market") == "US"
             and pattern_asset_type(row.get("asset_type")) == "stock"}
    if not stock or any(not SYMBOL.fullmatch(ticker) for ticker in stock):
        raise ValueError("The screen needs a valid saved US stock universe")
    if symbol is not None and symbol not in stock:
        raise ValueError(f"{symbol} is outside the saved US stock universe")
    clock = MarketClock(utc_timestamp(config.as_of), "2000-01-01", config.close_delay_minutes)
    if price_revision_policy not in {"reconstruct", "verified_by_cutoff"}:
        raise ValueError("Unknown price revision policy")
    revision_cutoff = clock.now if price_revision_policy == "verified_by_cutoff" else None
    if revision_cutoff is not None and listing is None:
        raise ValueError("Strict trader screening requires a dated listing snapshot")
    expected = clock.latest_completed("US")
    sessions = clock.sessions("US", expected-pd.Timedelta(weeks=105), expected)
    weeks = clock.completed_weeks("US", "W-FRI", sessions[0])
    weeks = weeks.loc[weeks["session"] >= sessions[0]]
    week_first = pd.Series(sessions, index=sessions).groupby(pd.Grouper(freq="W-FRI")).first()
    week_blocks = list(zip(week_first.reindex(weeks.index), weeks["session"], strict=True))
    store = CacheStore(config)
    need_growth = any(s.trader.method != "brandt" for s in screens)
    discovery = load_settings() if need_growth else None
    rs_receipt = rating_receipt("US") if need_growth else None
    rs_ratings = (load_ratings("US", dates=(expected,), receipt=rs_receipt).set_index("symbol").rating.to_dict()
                  if need_growth else {})

    def evaluate(row):
        context, history = verified_us_history(row, store, sessions, {}, identity_reason="unverified_stock_identity",
                                               revision_cutoff=revision_cutoff)
        signals = {}
        if history is None:
            return context, signals
        item, bars, _ = history
        bars = bars.tail(473)
        context["close"] = float(bars.Close.iloc[-1])
        if item.symbol in rs_ratings:
            context["rs_rating"] = int(rs_ratings[item.symbol])
        if need_growth and len(bars) >= 253:
            context["return_126"] = float(bars.Close.iloc[-1]/bars.Close.iloc[-127]-1)
            profile, _, _ = classifications(discovery, item, clock.now, archived_cap={})
            context.update({k: profile[k] for k in ("industry", "issuer", "classification_sha256")})
        for screen in screens:
            settings = screen.trader
            if settings.method == "brandt":
                if len(bars) >= 42:
                    signals[screen.name] = brandt_signals(bars, week_blocks, settings)
            elif len(bars) >= GROWTH_MIN_BARS[settings.method]:
                signals[screen.name] = list(growth_signals(bars, settings))
        return context, signals

    print(f"Reading {len(stock):,} cached US stocks through {expected.date()}", flush=True)
    records, found = {}, {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (row, signals) in enumerate(pool.map(evaluate, (stock[s] for s in sorted(stock))), 1):
            records[row["symbol"]], found[row["symbol"]] = row, signals
            if index % 1000 == 0:
                print(f"Read {index:,}/{len(stock):,} stocks", flush=True)

    market, proxies = (_market_evidence(store, sessions, revision_cutoff)
                       if any(s.trader.method == "oneil" for s in screens) else (None, {}))
    facts, commits = (statement_inputs(config.cache_dir, list(records), clock.now) if need_growth else (None, []))
    if need_growth:
        _rankings(records, facts)

    out = {}
    parent = run_root("screens")
    parent.mkdir(parents=True, exist_ok=True)
    for screen in screens:
        settings = screen.trader
        results, matches, formations = [], [], []
        for ticker in records if symbol is None else (symbol,):
            context = records[ticker]
            candidates = found[ticker].get(screen.name)
            if candidates is None:
                results.append({**context, "reason": context.get("reason") or "insufficient_consecutive_history"})
                continue
            if settings.method == "brandt":
                ranked = [{**hit, "result": "passed", "reason": hit["stage"]} for hit in candidates]
            else:
                ranked = [_evaluate_growth(hit, context, settings, market) for hit in candidates]
            ranked.sort(key=formation_order, reverse=True)
            # Keep the best setup per direction. The universe results use the best row overall.
            sides = {}
            for hit in ranked:
                formation = {**context, **hit, "representative": hit["side"] not in sides}
                formations.append(formation)
                sides.setdefault(hit["side"], formation)
            matches.extend(sides.values())
            results.append(next(iter(sides.values()), {**context, "result": "failed", "reason": "no_eligible_pattern"}))

        if symbol is not None:
            print(pd.DataFrame(results).to_json(orient="records", indent=2))
            continue
        folder = parent / f"{utc_timestamp():%Y%m%dT%H%M%S%fZ}_{screen.name}_{uuid4().hex[:8]}"
        stages = {state: dict(Counter(r["stage"] for r in matches if r["result"] == state))
                  for state in ("passed", "review", "failed")}
        summary = {
            "schema": 1, "screen": screen.raw, "as_of": clock.now.isoformat(), "expected_date": str(expected.date()),
            "price_basis": config.price_basis, "price_revision_policy": price_revision_policy,
            "listing_snapshot": listing, "universe_basis": "saved_listing_snapshot" if listing else "current_registry",
            "universe": len(stock),
            "price_revision_coverage": dict(Counter(
                "unknown" if not (observed := record.get("source_observed_at")) else
                "observed_by_cutoff" if utc_timestamp(observed) <= clock.now else "observed_after_cutoff"
                for record in records.values()
            )),
            "outcomes": dict(Counter(r["result"] for r in results)), "match_stages": stages,
            "reasons": dict(Counter(r["reason"] for r in results)),
            "rank_coverage": {n: sum(n in r for r in records.values())
                              for n in ("rs_rating", "eps_proxy", "industry_proxy")},
            "market_proxy_uptrend": market, "market_proxy_inputs": proxies if settings.method == "oneil" else {},
            "rs_method": RS_METHOD if need_growth else None, "rs_source": rs_receipt["ratings"] if rs_receipt else None,
            "sponsorship_used": False, "fundamental_commits": commits,
            "fundamental_coverage": {n: sum(pd.notna(r.get(n)) for r in records.values()) for n in
                                     ("eps_yoy", "sales_yoy", "annual_eps_yoy_3", "roe_proxy", "eps_cagr")},
        }
        with TemporaryDirectory(dir=parent, prefix=".traders-") as temporary:
            staging = Path(temporary) / "complete"
            staging.mkdir()
            paths = {
                "results.csv": pd.DataFrame(results),
                "matches.csv": pd.DataFrame(matches) if matches else pd.DataFrame(
                    columns=("symbol", "name", "session", "result", "reason", "stage", "side", "entry")
                ),
                "universe.csv": pd.DataFrame(stock.values()),
                "formations.csv": pd.DataFrame(formations) if formations else pd.DataFrame(
                    columns=("symbol", "session", "pattern", "stage", "side", "result", "representative")
                ),
            }
            for name, data in paths.items():
                atomic_csv(data, staging/name, index=False)
            summary["output_sha256"] = {name: sha256(staging/name) for name in paths}
            atomic_json(staging/"run.json", summary)
            staging.rename(folder)
        out[screen.name] = folder
        print(json.dumps({"output": str(folder), **summary["outcomes"], "match_stages": stages}), flush=True)
    return out
