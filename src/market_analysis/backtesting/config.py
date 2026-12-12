"""Saved experiment settings and historical condition validation."""
from dataclasses import dataclass
import math
from pathlib import Path
import re
import tomllib

import pandas as pd

from ..metrics import FUNDAMENTAL_METRICS, MARKET_CAP_USD, metric_definition
from ..paths import CONFIG_DIR, PROJECT_DIR, project_output
from ..screen_rules import load_screen, validate_rule

SYMBOL = re.compile(r"[A-Z0-9^][A-Z0-9.^=\-]*")


def symbol(value):
    if not isinstance(value, str) or not SYMBOL.fullmatch(value.upper()):
        raise ValueError(f"Invalid ticker: {value!r}")
    return value.upper()


def integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def number(value, name, minimum=0):
    if type(value) not in (int, float) or not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be a finite number >= {minimum}")
    return value


def day(value):
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tz is not None or stamp != stamp.normalize():
        raise ValueError(f"Expected a session date, got {value!r}")
    return stamp


def temporal_refs(rule, depth=0):
    if not isinstance(rule, dict) or depth > 24:
        raise ValueError("Invalid or excessively nested condition")
    key = next(iter(rule), None) if len(rule) == 1 else None
    if key in {"all", "any"}:
        if not isinstance(rule[key], list) or not rule[key]:
            raise ValueError(f"{key} needs a nonempty list of conditions")
        return set().union(*(temporal_refs(child, depth + 1) for child in rule[key]))
    if key in {"cross_below", "cross_above"}:
        clause = rule[key]
        if not isinstance(clause, dict) or set(clause) not in (
            {"metric", "value"}, {"metric", "other_metric"}
        ):
            raise ValueError(f"{key} needs metric and value or other_metric")
        return temporal_refs({**clause, "op": "<"}, depth + 1)
    if key == "not":
        return temporal_refs(rule[key], depth + 1)
    if key in {"lag", "consecutive", "recent"}:
        clause = rule[key]
        if not isinstance(clause, dict) or set(clause) != {"sessions", "rule"}:
            raise ValueError(f"{key} needs sessions and rule")
        integer(clause["sessions"], key, 1)
        return temporal_refs(clause["rule"], depth + 1)
    refs = set()
    validate_rule(rule, refs)
    return refs


@dataclass(frozen=True)
class Settings:
    mode: str
    path: Path
    raw: dict
    screen: object
    metrics: tuple
    start: pd.Timestamp
    end: pd.Timestamp


def load_settings(mode, name, overrides=None):
    folder = CONFIG_DIR / ("studies" if mode == "study" else "backtests")
    path = folder / f"{name}.toml" if re.fullmatch(r"[\w-]+", name) else Path(name)
    path = project_output(path)
    with path.open("rb") as stream:
        raw = tomllib.load(stream, parse_float=float)
    for key, value in (overrides or {}).items():
        parts = key.split(".")
        target = raw
        for part in parts[:-1]:
            if isinstance(target, list):
                target = target[int(part)]
            else:
                target = target[part]
        target[parts[-1]] = value
    common = {"name", "start", "end", "as_of", "symbols", "watchlist", "all_cached", "screen",
              "universe_history", "screen_archive", "screen_lag", "screen_valid_sessions", "price_basis",
              "close_delay_minutes", "chart_before", "chart_after", "chart_indicators", "category",
              "cache_format", "fundamentals_commits", "price_revision_policy", "catalog"}
    event = {"event", "event_label", "horizons", "horizon_unit", "endpoint_policy", "cooldown",
             "reference", "endpoint", "outcome", "yield_multiplier", "outcome_end"}
    portfolio = {"entry", "exit", "base_currency", "capital", "allocation", "allocation_mode",
                 "max_positions", "commission_bps", "slippage_bps", "fx", "fx_max_age_days",
                 "instrument_models", "benchmark", "signal_sources", "benchmark_return_basis",
                 "classifications", "risk_sessions_per_year", "liquidity_scenario", "analytics_inputs"}
    extra = raw.keys() - common - (event if mode == "study" else portfolio)
    if extra:
        raise ValueError(f"Unknown settings: {sorted(extra)}")
    if sum(key in raw for key in ("symbols", "watchlist", "all_cached", "universe_history")) != 1:
        raise ValueError("Select symbols, watchlist, all_cached or universe_history")
    if "symbols" in raw:
        if not isinstance(raw["symbols"], list) or not raw["symbols"]:
            raise ValueError("symbols must be a nonempty list")
        raw["symbols"] = sorted(set(map(symbol, raw["symbols"])))
    if "all_cached" in raw and raw["all_cached"] is not True:
        raise ValueError("all_cached must be true")
    if "fundamentals_commits" in raw:
        pins = raw["fundamentals_commits"]
        if not isinstance(pins, list) or any(not isinstance(pin, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", pin)
                                             for pin in pins):
            raise ValueError("fundamentals_commits must be an array of stored manifest IDs")
    if "screen" in raw and "screen_archive" in raw:
        raise ValueError("Select a recomputed screen or an archived screen")
    start, end = day(raw["start"]), day(raw["end"])
    if start > end:
        raise ValueError("start must precede or equal end")
    raw["start"], raw["end"] = str(start.date()), str(end.date())
    if raw.get("as_of") is not None:
        raw["as_of"] = str(raw["as_of"])
    for key, default in (("screen_lag", 1 if mode == "backtest" else 0),
                         ("screen_valid_sessions", 1), ("close_delay_minutes", 60),
                         ("chart_before", 25), ("chart_after", 5)):
        raw[key] = integer(raw.get(key, default), key, 1 if key == "screen_valid_sessions" else 0)
    if raw.get("price_basis", "adjusted") not in {"adjusted", "provider_close"}:
        raise ValueError("Unknown price_basis")
    if raw.get("cache_format", "parquet") not in {"parquet", "csv"}:
        raise ValueError("Unknown cache_format")
    raw.setdefault("price_revision_policy", "reconstruct")
    if raw["price_revision_policy"] not in {"reconstruct", "verified_by_cutoff"}:
        raise ValueError("price_revision_policy must be reconstruct or verified_by_cutoff")
    raw.setdefault("price_basis", "adjusted")
    raw.setdefault("name", path.stem)
    catalog = raw.get("catalog", {})
    if (not isinstance(catalog, dict) or catalog.keys() - {"title", "topic"}
            or any(not isinstance(value, str) or not value.strip() or "\n" in value for value in catalog.values())):
        raise ValueError("Catalog settings accept a one-line title and topic")
    screen = None
    indicators = raw.get("chart_indicators", [])
    if not isinstance(indicators, list) or any(not isinstance(value, str) for value in indicators):
        raise ValueError("chart_indicators must be a list of metric names")
    if not isinstance(raw["name"], str) or not raw["name"].strip():
        raise ValueError("name must be a nonempty string")
    technical_refs = set(indicators)
    for key in (("event",) if mode == "study" else ("entry", "exit")):
        technical_refs.update(temporal_refs(raw[key]))
    refs = set(technical_refs)
    if "screen" in raw:
        screen_path = raw["screen"]
        screen_path = (CONFIG_DIR / "screens" / f"{screen_path}.toml"
                       if re.fullmatch(r"[\w-]+", screen_path) else PROJECT_DIR / screen_path)
        screen = load_screen(project_output(screen_path))
        if screen.rule is None:
            raise ValueError("Use 'screen run --as-of' for [levels] screens; backtests require numeric screens")
        raw["screen_definition"] = screen.raw
        refs.update(screen.metrics)
    if mode == "study":
        horizons = raw.get("horizons", [5, 10, 20, 30, 60])
        if not isinstance(horizons, list) or not horizons:
            raise ValueError("horizons must be a nonempty list")
        raw["horizons"] = sorted(set(integer(h, "horizon", 1) for h in horizons))
        for key, default, values in (
            ("horizon_unit", "sessions", {"sessions", "calendar_days", "bars"}),
            ("endpoint_policy", "exact", {"exact", "next_session", "previous_session"}),
            ("reference", "signal_close", {"signal_close", "next_eligible_open", "next_session_open"}),
            ("endpoint", "close", {"open", "close"}),
            ("outcome", "auto", {"auto", "return", "change", "basis_points"}),
        ):
            raw[key] = raw.get(key, default)
            if raw[key] not in values:
                raise ValueError(f"Unknown {key}")
        raw["cooldown"] = integer(raw.get("cooldown", 0), "cooldown")
        raw["outcome_end"] = str(day(raw.get("outcome_end", end)).date())
        if day(raw["outcome_end"]) < end:
            raise ValueError("outcome_end must be >= end")
        if "yield_multiplier" in raw:
            number(raw["yield_multiplier"], "yield_multiplier", 1e-12)
        if raw["outcome"] == "basis_points" and "yield_multiplier" not in raw:
            raise ValueError("basis_points requires a verified yield_multiplier")
    else:
        analytics = raw.get("analytics_inputs", {})
        if (not isinstance(analytics, dict) or set(analytics) - {"factor_models", "benchmark_periods"}
                or any(not isinstance(path, str) or not path.strip() for path in analytics.values())):
            raise ValueError("analytics_inputs accepts paths for benchmark_periods and factor_models")
        raw.setdefault("benchmark_return_basis", "cash_total_return")
        if raw["benchmark_return_basis"] not in {"cash_total_return", "price"}:
            raise ValueError("benchmark_return_basis must be cash_total_return or price")
        raw["risk_sessions_per_year"] = integer(raw.get("risk_sessions_per_year", 252), "risk_sessions_per_year", 1)
        for ticker, entry in raw.get("classifications", {}).items():
            symbol(ticker)
            if set(entry) - {"issuer", "sector", "available_at"} or pd.Timestamp(entry.get("available_at")).tz is None:
                raise ValueError(f"{ticker}: classifications require timezone-aware available_at")
            entry["available_at"] = pd.Timestamp(entry["available_at"]).isoformat()
        if "liquidity_scenario" in raw:
            scenario = raw["liquidity_scenario"]
            if set(scenario) != {"impact_bps", "max_participation"}:
                raise ValueError("liquidity_scenario requires impact_bps and max_participation")
            number(scenario["impact_bps"], "impact_bps")
            if not 0 < number(scenario["max_participation"], "max_participation") <= 1:
                raise ValueError("max_participation must be in (0, 1]")
        raw["base_currency"] = raw.get("base_currency", "USD").upper()
        for key, default in (("capital", 100_000), ("allocation", 0.1), ("commission_bps", 0),
                             ("slippage_bps", 5)):
            raw[key] = number(raw.get(key, default), key, 1e-9 if key in {"capital", "allocation"} else 0)
        raw.setdefault("allocation_mode", "fraction")
        if raw["allocation_mode"] not in {"fraction", "fixed"}:
            raise ValueError("allocation_mode must be fraction or fixed")
        if raw["allocation_mode"] == "fraction" and raw["allocation"] > 1:
            raise ValueError("Fractional allocation cannot exceed 1")
        if max(raw["slippage_bps"], raw["commission_bps"]) >= 10_000:
            raise ValueError("Costs must be below 10,000 basis points per side")
        if raw.get("liquidity_scenario", {}).get("impact_bps", 0) + raw["slippage_bps"] >= 10_000:
            raise ValueError("Total per-side slippage must be less than 10,000 bps")
        raw["max_positions"] = integer(raw.get("max_positions", 10), "max_positions", 1)
        raw["fx_max_age_days"] = integer(raw.get("fx_max_age_days", 5), "fx_max_age_days", 1)
        for currency, route in raw.get("fx", {}).items():
            if set(route) - {"symbol", "invert"} or type(route.get("invert", False)) is not bool:
                raise ValueError(f"Invalid FX route for {currency}")
            route["symbol"] = symbol(route["symbol"])
        for ticker, model in raw.get("instrument_models", {}).items():
            symbol(ticker)
            if set(model) - {"kind", "quantity_step", "multiplier"} or model.get("kind") != "cash":
                raise ValueError(f"{ticker}: expected a cash model")
            for key in ("quantity_step", "multiplier"):
                if key in model:
                    number(model[key], key, 1e-12)
        if "signal_sources" in raw:
            raw["signal_sources"] = {symbol(target): symbol(source)
                                     for target, source in raw["signal_sources"].items()}
        if "benchmark" in raw:
            raw["benchmark"] = symbol(raw["benchmark"])
    if MARKET_CAP_USD in refs:
        raise ValueError("Current market caps are unavailable in historical studies and backtests. "
                         "Use a point-in-time screen_archive for historical eligibility.")
    if technical_refs & FUNDAMENTAL_METRICS.keys():
        raise ValueError("Use fundamental fields in the historical selection screen.")
    return Settings(mode, path, raw, screen, tuple(metric_definition(ref) for ref in sorted(refs)
                                                   if ref not in FUNDAMENTAL_METRICS), start, end)
