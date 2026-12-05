"""Optional dated benchmark attribution and covariance-model risk for saved daily ledgers."""

from collections import defaultdict
import json

import numpy as np
import pandas as pd

from ..calendars import utc_timestamp
from ..paths import PROJECT_DIR, project_output


def finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value):
        raise ValueError(f"Expected a finite number, got {value!r}")
    return float(value)


def load_models(raw, cutoff):
    inputs = {}
    for name, path in raw.get("analytics_inputs", {}).items():
        with project_output(PROJECT_DIR / path).open(encoding="utf-8") as stream:
            payload = json.load(stream)
        if (
            payload.get("schema") != 1
            or not isinstance(payload.get("source"), str)
            or not payload["source"].strip()
            or payload.get("base_currency") != raw["base_currency"]
        ):
            raise ValueError(f"{name} requires schema 1, a named source and matching base_currency")
        rows = payload.get("records")
        if not isinstance(rows, list):
            raise ValueError(f"{name} requires a records array")
        selected = []
        keys = set()
        if name == "benchmark_periods" and (
            payload.get("benchmark") != raw.get("benchmark")
            or payload.get("return_basis") != raw["benchmark_return_basis"]
            or not raw.get("benchmark")
        ):
            raise ValueError("Benchmark identifier and return basis must match the portfolio configuration")
        for source in rows:
            record = dict(source)
            if name == "benchmark_periods":
                dates = ("start", "end", "weights_available_at", "returns_available_at")
            else:
                dates = ("effective_at", "available_at", "valid_until")
            for field in dates:
                record[field] = utc_timestamp(record[field]).isoformat()
            # Never freeze revisions that did not yet exist at the run cutoff.
            if any(utc_timestamp(record[k]) > cutoff for k in dates if k != "valid_until"):
                continue
            if name == "benchmark_periods":
                if record["start"] >= record["end"]:
                    raise ValueError("Nonpositive benchmark interval")
                constituents = record["constituents"]
                symbols = [r["symbol"] for r in constituents]
                if any(not isinstance(s, str) or not s for s in symbols) or len(symbols) != len(set(symbols)):
                    raise ValueError("Benchmark constituents require distinct symbols")
                for item in constituents:
                    if finite(item["weight"]) < 0 or finite(item["return"]) < -1:
                        raise ValueError("Invalid long-only constituent weight or decimal return")
                # Rows arriving after the point of use are excluded even in a later run.
                if (
                    record["weights_available_at"] > record["start"]
                    or not record["start"] <= record["returns_available_at"] <= record["end"]
                ):
                    continue
                record["constituents"] = sorted(constituents, key=lambda r: r["symbol"])
                key = (
                    record["start"],
                    record["end"],
                    record["weights_available_at"],
                    record["returns_available_at"],
                )
            else:
                validate_factor_model(record)
                key = record["effective_at"], record["available_at"]
            if key in keys:
                raise ValueError(f"Ambiguous {name} snapshot with key {key}")
            keys.add(key)
            selected.append((key, record))
        inputs[name] = {**payload, "records": [r for _, r in sorted(selected)]}
    return inputs


def validate_factor_model(row):
    factors = row["factors"]
    if (
        not isinstance(row["model_id"], str)
        or not row["model_id"].strip()
        or not isinstance(factors, list)
        or not factors
        or not isinstance(row["securities"], dict)
        or not all(isinstance(f, str) and f.strip() for f in factors)
        or len(set(factors)) != len(factors)
        or row["valid_until"] < row["effective_at"]
    ):
        raise ValueError("Invalid dated factor model identity, factors or validity")
    matrix = np.asarray(row["annual_covariance"], dtype=float)
    if (
        matrix.shape != (len(factors), len(factors))
        or not np.isfinite(matrix).all()
        or not np.allclose(matrix, matrix.T, atol=1e-12, rtol=0)
        or np.any(np.diag(matrix) < 0)
        or np.linalg.eigvalsh(matrix).min() < -1e-12
    ):
        raise ValueError("Annual covariance must be finite, symmetric and positive semidefinite")
    for ticker, item in row["securities"].items():
        loadings = item["loadings"]
        if not ticker or len(loadings) != len(factors) or finite(item["annual_specific_variance"]) < 0:
            raise ValueError(f"Invalid exposure vector or specific variance for {ticker}")
        for value in loadings:
            finite(value)


def factor_risk(stamp, valuation, held, model):
    status = {"at": stamp, "model_id": model["model_id"] if model else None}
    if not model:
        return [], {**status, "status": "no_eligible_model"}
    if pd.isna(valuation["nav"]) or valuation["nav"] <= 0 or valuation["stale_positions"]:
        return [], {**status, "status": "missing_or_stale_valuation"}
    loadings = np.zeros(len(model["factors"]))
    specific = 0.0
    missing = []
    missing_weight = 0.0
    invested = 0.0
    for ticker, position in held.items():
        weight = position["market_value"] / valuation["nav"]
        invested += weight
        exposure = model["securities"].get(ticker)
        if exposure is None:
            missing.append(ticker)
            missing_weight += weight
        else:
            loadings += weight * np.asarray(exposure["loadings"])
            specific += weight**2 * exposure["annual_specific_variance"]
    matrix = np.array(model["annual_covariance"])
    components = loadings * (matrix @ loadings)
    variance = float(loadings @ matrix @ loadings + specific)
    volatility = np.sqrt(max(0.0, variance))
    rows = []
    for kind, name, loading, contribution in [
        *(("factor", f, x, c) for f, x, c in zip(model["factors"], loadings, components)),
        ("specific", "Specific risk", None, specific),
    ]:
        rows.append(
            {
                **status,
                "kind": kind,
                "factor": name,
                "exposure": loading,
                "variance_contribution": contribution,
                "volatility_contribution": contribution / volatility if volatility else 0.0,
                "scope": "mapped_holdings" if missing else "portfolio",
            }
        )
    residual = variance - sum(row["variance_contribution"] for row in rows)
    return rows, {
        **status,
        "status": "partial_coverage" if missing else "reconciled",
        "effective_at": model["effective_at"],
        "available_at": model["available_at"],
        "valid_until": model["valid_until"],
        "invested_weight_covered": 1.0 - missing_weight / invested if invested else 1.0,
        "unmapped_symbols": ",".join(sorted(missing)),
        "unmapped_nav_weight": missing_weight,
        "cash_weight": valuation["cash"] / valuation["nav"],
        "annual_portfolio_volatility": None if missing else volatility,
        "mapped_variance": variance,
        "variance_residual": residual,
    }


def sector_effects(start, end, weights, pnl, record, config, actual):
    check = {"start": start["at"], "end": end["at"]}
    if not record:
        return [], {**check, "status": "no_eligible_benchmark_period"}
    if (
        start["status"] != "reconciled"
        or end["status"] != "reconciled"
        or start["stale_positions"]
        or end["stale_positions"]
        or start["nav"] <= 0
        or pd.isna(actual)
    ):
        return [], {**check, "status": "missing_or_stale_valuation"}
    market = defaultdict(float)
    bench_pnl = defaultdict(float)
    lookup = {}
    for item in record["constituents"]:
        sector = item.get("sector") or "Unmapped"
        lookup[item["symbol"]] = sector
        market[sector] += item["weight"]
        bench_pnl[sector] += item["weight"] * item["return"]
    if not np.isclose(sum(market.values()), 1.0, atol=1e-8, rtol=0):
        return [], {
            **check,
            "status": "incomplete_benchmark_weights",
            "benchmark_weight_sum": sum(market.values()),
        }
    modeled = sum(bench_pnl.values())
    portfolio, gains = defaultdict(float), defaultdict(float)
    portfolio["Cash"] = start["cash"] / start["nav"]
    for ticker in set(weights) | set(pnl):
        mapping = config.get("classifications", {}).get(ticker, {})
        sector = (
            mapping.get("sector")
            if mapping and utc_timestamp(mapping["available_at"]) <= start["at"]
            else None
        )
        benchmark_sector = lookup.get(ticker)
        if sector and benchmark_sector not in {None, "Unmapped", sector}:
            return [], {**check, "status": "conflicting_sector_classification", "symbol": ticker}
        sector = sector or benchmark_sector or "Unmapped"
        portfolio[sector] += weights.get(ticker, 0.0) / start["nav"]
        gains[sector] += pnl.get(ticker, 0.0) / start["nav"]
    rows = []
    for sector in sorted(set(market) | set(portfolio)):
        wp, wb = portfolio[sector], market[sector]
        rb = bench_pnl[sector] / wb if wb else (0.0 if sector == "Cash" else modeled)
        rp = gains[sector] / wp if wp else rb
        rows.append(
            {
                **check,
                "sector": sector,
                "portfolio_weight": wp,
                "benchmark_weight": wb,
                "portfolio_sector_return": rp if wp else None,
                "benchmark_sector_return": rb if wb else None,
                "allocation": (wp - wb) * (rb - modeled),
                "selection": wb * (rp - rb),
                "interaction": (wp - wb) * (rp - rb),
                "intraday_entry": gains[sector] if not wp else 0.0,
            }
        )
    sums = {
        key: sum(row[key] for row in rows)
        for key in ("allocation", "selection", "interaction", "intraday_entry")
    }
    active = end["nav"] / start["nav"] - 1.0 - actual
    gap = modeled - actual
    residual = active - sum(sums.values()) - gap
    unmapped = max(market.get("Unmapped", 0.0), portfolio.get("Unmapped", 0.0))
    status = (
        "benchmark_return_mismatch"
        if abs(gap) > 1e-8
        else "residual"
        if abs(residual) > 1e-8
        else "unmapped_sector"
        if unmapped or gains.get("Unmapped", 0.0)
        else "reconciled"
    )
    return rows, {
        **check,
        **sums,
        "status": status,
        "active_return": active,
        "modeled_benchmark_return": modeled,
        "recorded_benchmark_return": actual,
        "benchmark_return_gap": gap,
        "residual": residual,
        "portfolio_unmapped_weight": portfolio.get("Unmapped", 0.0),
        "benchmark_unmapped_weight": market.get("Unmapped", 0.0),
    }


def modeled_analytics(tables, config):
    data = config.get("analytics_evidence", {})
    if not data:
        return {}
    positions, contributions = defaultdict(dict), defaultdict(dict)
    for row in tables["holdings"]:
        positions[row["at"]][row["symbol"]] = row
    for row in tables["daily_contributions"]:
        contributions[row["at"]][row["symbol"]] = row["net_pnl"]
    marks = {r["at"]: r for r in tables["equity"]}
    daily = tables["daily_reconciliation"]
    result = {}
    if "benchmark_periods" in data:
        sectors, checks = [], []
        periods = {(r["start"], r["end"]): r for r in data["benchmark_periods"]["records"]}
        for start, end in zip(daily, daily[1:]):
            s, e = start["at"], end["at"]
            previous, current = marks[s], marks[e]
            actual = None
            if (
                not previous["benchmark_stale"]
                and not current["benchmark_stale"]
                and previous["benchmark"]
                and pd.notna(current["benchmark"])
            ):
                actual = current["benchmark"] / previous["benchmark"] - 1
            weights = {key: r["market_value"] for key, r in positions[s].items()}
            detail, status = sector_effects(
                start,
                end,
                weights,
                contributions[e],
                periods.get((s.isoformat(), e.isoformat())),
                config,
                actual,
            )
            sectors.extend(detail)
            checks.append(status)
        result.update(sector_attribution=sectors, sector_attribution_checks=checks)
    if "factor_models" in data:
        factors, checks = [], []
        models = data["factor_models"]["records"]
        for snapshot in daily:
            stamp = snapshot["at"]
            as_of = stamp.isoformat()
            model = next(
                (
                    m
                    for m in reversed(models)
                    if m["effective_at"] <= as_of <= m["valid_until"] and m["available_at"] <= as_of
                ),
                None,
            )
            detail, status = factor_risk(stamp, snapshot, positions[stamp], model)
            factors.extend(detail)
            checks.append(status)
        result.update(factor_risk=factors, factor_risk_checks=checks)
    return result
