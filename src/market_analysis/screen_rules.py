"""Validate saved screens and evaluate them over the latest metrics table."""
from dataclasses import dataclass
import math
from operator import eq, ge, gt, le, lt, ne
from pathlib import Path
import tomllib

import numpy as np
import pandas as pd

from .metrics import FUNDAMENTAL_METRICS, metric_definition
from .candle_reversal import CandleReversalSettings
from .levels import LevelSettings
from .patterns import PATTERN_ASSET_LABELS, PatternSettings
from .stage2 import Stage2Settings
from .trader_screen import TraderSettings
from .martin_luk_screen import LUK_SECTIONS, validate_profile

OPERATORS = {">": gt, ">=": ge, "<": lt, "<=": le, "==": eq, "!=": ne}


def _constant(value, unit):
    if type(value) not in {float, int} or not math.isfinite(value):
        raise ValueError("A rule threshold must be a finite number")
    if unit in {"count", "bars"} and (int(value) != value or value < 0):
        raise ValueError(f"{unit} thresholds must be nonnegative whole numbers")
    if unit == "rsi" and not 0 <= value <= 100:
        raise ValueError("RSI thresholds must be between 0 and 100")
    return value


def _operand(raw, references):
    if isinstance(raw, str):
        definition = metric_definition(raw)
        references.add(raw)
        return definition.unit
    if isinstance(raw, dict) and set(raw) == {"divide"}:
        pair = raw["divide"]
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("divide requires two operands")
        left, right = (_operand(member, references) for member in pair)
        if left != right:
            raise ValueError("divide requires operands with the same units")
        return "ratio"
    if isinstance(raw, dict) and set(raw) == {"subtract"}:
        pair = raw["subtract"]
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("subtract requires two operands")
        left, right = (_operand(member, references) for member in pair)
        if left != right:
            raise ValueError("subtract requires operands with the same units")
        return left
    raise ValueError("An operand must be a metric name, subtract, or divide")


def validate_rule(rule, references, depth=0):
    if not isinstance(rule, dict) or depth > 30:
        raise ValueError("Expected a rule table with at most 30 levels")
    keys = set(rule)
    if keys in ({"all"}, {"any"}):
        rules = next(iter(rule.values()))
        if not isinstance(rules, list) or not rules:
            raise ValueError("all/any needs at least one child rule")
        for child in rules:
            validate_rule(child, references, depth + 1)
        return
    if keys == {"not"}:
        validate_rule(rule["not"], references, depth + 1)
        return
    if keys == {"metric", "between"}:
        unit = _operand(rule["metric"], references)
        bounds = rule["between"]
        if not isinstance(bounds, list) or len(bounds) != 2:
            raise ValueError("between needs lower and upper thresholds")
        lower, upper = (_constant(x, unit) for x in bounds)
        if lower > upper:
            raise ValueError("The lower threshold exceeds the upper threshold")
        return
    if keys not in ({"metric", "op", "value"}, {"metric", "op", "other_metric"}):
        raise ValueError(f"Invalid comparison fields: {sorted(keys)}")
    if rule["op"] not in OPERATORS:
        raise ValueError(f"Unsupported comparison: {rule['op']}")
    unit = _operand(rule["metric"], references)
    if "other_metric" in rule:
        if unit != _operand(rule["other_metric"], references):
            raise ValueError("Compared operands must use the same units")
    else:
        _constant(rule["value"], unit)


@dataclass(frozen=True)
class Screen:
    name: str
    rule: dict | None
    metrics: tuple[str, ...]
    markets: tuple[str, ...]
    asset_types: tuple[str, ...]
    rank: str | None
    descending: bool
    rank_by: str | None
    limit: int | None
    raw: dict
    levels: LevelSettings | None = None
    patterns: PatternSettings | None = None
    candle_reversal: CandleReversalSettings | None = None
    stage2: Stage2Settings | None = None
    trader: TraderSettings | None = None
    martin_luk: dict | None = None


def load_screen(path):
    with Path(path).open("rb") as stream:
        raw = tomllib.load(stream)
    if set(raw) - {"name", "filter", "markets", "asset_types", "rank", "limit", "levels", "patterns",
                   "candle_reversal", "stage2", "trader", *LUK_SECTIONS}:
        raise ValueError("Unknown screen settings")
    name = raw.get("name", Path(path).stem)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Screen name must be a nonempty string")
    selections = []
    for key in ("markets", "asset_types"):
        values = raw.get(key, [])
        if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
            raise ValueError(f"{key} must be an array of names")
        selections.append(tuple(values))
    rank = raw.get("rank", {})
    if not isinstance(rank, dict) or set(rank) - {"metric", "descending", "by"}:
        raise ValueError("Invalid rank configuration")
    if rank and "metric" not in rank:
        raise ValueError("rank needs a metric")
    descending = rank.get("descending", True)
    group = rank.get("by")
    if type(descending) is not bool or group not in {None, "market", "category", "asset_type"}:
        raise ValueError("Invalid descending flag or ranking group")
    limit = raw.get("limit")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer")
    metrics = set()
    rule = raw.get("filter")
    levels = None
    patterns = None
    candle_reversal = None
    stage2 = None
    trader = None
    martin_luk = None
    settings = ("filter", "levels", "patterns", "candle_reversal", "stage2", "trader")
    luk = bool(raw.keys() & LUK_SECTIONS.keys())
    if sum(key in raw for key in settings) + luk != 1:
        raise ValueError("Define exactly one screen type: " + ", ".join(f"[{key}]" for key in settings))
    if luk:
        if rank or limit is not None or selections != [("US",), ("stock",)]:
            raise ValueError("The Martin Luk profile requires US stocks without a rank or limit override")
        martin_luk = validate_profile(raw)
    elif "levels" in raw:
        if "rank" in raw:
            raise ValueError("A [levels] screen uses directional proximity for filtering and ranking")
        levels = LevelSettings.from_config(raw["levels"])
    elif "patterns" in raw:
        asset_types = selections[1]
        if ("rank" in raw or len(selections[0]) != 1 or not asset_types
                or len(set(asset_types)) != len(asset_types) or set(asset_types) - PATTERN_ASSET_LABELS.keys()):
            raise ValueError("A [patterns] screen requires one market and distinct stock or etf asset types")
        patterns = PatternSettings.from_config(raw["patterns"])
    elif "candle_reversal" in raw:
        markets, asset_types = selections
        if ("rank" in raw or limit is not None or asset_types != ("stock",)
                or not markets or len(set(markets)) != len(markets) or set(markets) - {"US", "HK"}):
            raise ValueError("A [candle_reversal] screen uses distinct US or HK markets and stocks")
        candle_reversal = CandleReversalSettings.from_config(raw["candle_reversal"])
    elif "stage2" in raw:
        if "rank" in raw or limit is not None or selections != [("US",), ("stock",)]:
            raise ValueError("A [stage2] screen uses the US stock universe without a rank or limit override")
        stage2 = Stage2Settings.from_config(raw["stage2"])
    elif "trader" in raw:
        if "rank" in raw or limit is not None or selections != [("US",), ("stock",)]:
            raise ValueError("A [trader] screen uses the US stock universe without a rank or limit override")
        trader = TraderSettings.from_config(raw["trader"])
    else:
        validate_rule(rule, metrics)
    if rank:
        metric_definition(rank["metric"])
        metrics.add(rank["metric"])
    return Screen(name, rule, tuple(sorted(metrics)), *selections, rank.get("metric"),
                  descending, group, limit, raw, levels, patterns, candle_reversal, stage2, trader, martin_luk)


def _values(operand, frame, allow_stale):
    if isinstance(operand, dict):
        operation, pair = next(iter(operand.items()))
        left, right = (_values(child, frame, allow_stale) for child in pair)
        if operation == "subtract":
            return left - right
        return (left / right.where(right.ne(0))).replace([np.inf, -np.inf], np.nan)
    timeframe = operand.split(".", 1)[0]
    statuses = frame[f"{operand if operand in FUNDAMENTAL_METRICS else timeframe}.status"]
    allowed = {"fresh", "stale"} if allow_stale else {"fresh"}
    return frame[operand].astype("float64").where(statuses.isin(allowed))


def _nullable_compare(left, right, compare):
    available = left.notna()
    if isinstance(right, pd.Series):
        available &= right.notna()
    return compare(left, right).astype("boolean").where(available)


def evaluate_rule(rule, frame, allow_stale=False, explanations=None):
    if "all" in rule or "any" in rule:
        operation, children = next(iter(rule.items()))
        result = pd.Series(operation == "all", index=frame.index, dtype="boolean")
        for child in children:
            status = evaluate_rule(child, frame, allow_stale, explanations)
            result = result & status if operation == "all" else result | status
        return result
    if "not" in rule:
        return ~evaluate_rule(rule["not"], frame, allow_stale, explanations)
    left = _values(rule["metric"], frame, allow_stale)
    if "between" in rule:
        low, high = rule["between"]
        result = _nullable_compare(left, low, ge) & _nullable_compare(left, high, le)
        right = None
    else:
        right = _values(rule["other_metric"], frame, allow_stale) if "other_metric" in rule else rule["value"]
        result = _nullable_compare(left, right, OPERATORS[rule["op"]])
    if explanations is not None:
        explanations.append((rule, left, right, result))
    return result


def screen_results(screen, frame, *, allow_stale=False):
    if screen.markets:
        frame = frame.loc[frame.market.isin(screen.markets)]
    if screen.asset_types:
        frame = frame.loc[frame.asset_type.isin(screen.asset_types)]
    frame = frame.copy()
    conditions = []
    result = evaluate_rule(screen.rule, frame, allow_stale, conditions)
    frame["result"] = result.map({True: "passed", False: "failed"}).fillna("unresolved")
    for idx, (_, _, _, status) in enumerate(conditions, 1):
        frame[f"rule_{idx}"] = status.map({True: "passed", False: "failed"}).fillna("unresolved")
    matches = frame.loc[result.fillna(False)].copy()
    if screen.rank:
        matches["rank_value"] = _values(screen.rank, matches, allow_stale)
        rankable = np.isfinite(matches["rank_value"])
        frame.loc[matches.index[~rankable], "result"] = "unresolved"
        matches = matches.loc[rankable].sort_values("rank_value", ascending=not screen.descending, kind="stable")
        values = matches["rank_value"]
        if screen.rank_by:
            values = matches.groupby(screen.rank_by, dropna=False)["rank_value"]
        matches["rank"] = values.rank(method="min", ascending=not screen.descending)
        if screen.limit and screen.rank_by:
            matches = matches.groupby(screen.rank_by, sort=False, dropna=False).head(screen.limit)
            return frame, matches, conditions
    return frame, matches.head(screen.limit) if screen.limit is not None else matches, conditions
