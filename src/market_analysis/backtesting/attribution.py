"""Daily performance of a simulated, self-financing cash portfolio."""
from collections import defaultdict
from itertools import groupby
import math

import numpy as np
import pandas as pd


COMPONENTS = ("local_price", "fx", "dividends", "commissions", "slippage")


def daily_analytics(equity, holdings, fills, cash_flows, raw):
    """Use each UTC day's last ledger valuation. The local leg includes price × FX interaction."""
    snapshots = defaultdict(dict)
    for row in holdings:
        snapshots[row["at"]][row["symbol"]] = row
    events = sorted([(row["at"], "fill", row) for row in fills] +
                    [(row["credited_at"], "dividend", row) for row in cash_flows if "credited_at" in row],
                    key=lambda event: event[0])
    cursor = 0
    prior = {}
    prior_nav = raw["capital"]
    contributions, reconciliations, exposures, shocks = [], [], [], []
    for _, observations in groupby(equity, key=lambda row: row["at"].date()):
        nav = list(observations)[-1]
        stamp = nav["at"]
        end = snapshots[stamp]
        state = {symbol: (row["provider_units"], row["multiplier"], row["provider_mark"], row["fx_rate"])
                 for symbol, row in prior.items()}
        pnl = defaultdict(lambda: dict.fromkeys(COMPONENTS, 0.0))
        missing_fx = set()

        def move(symbol, price, rate):
            if symbol not in state:
                return
            units, mult, before, old_rate = state[symbol]
            if pd.isna(rate) or pd.isna(old_rate):
                missing_fx.add(symbol)
                return
            pnl[symbol]["local_price"] += units * mult * (price - before) * rate
            pnl[symbol]["fx"] += units * mult * before * (rate - old_rate)

        while cursor < len(events) and events[cursor][0] <= stamp:
            _, kind, event = events[cursor]
            cursor += 1
            symbol = event["symbol"]
            if kind == "dividend":
                pnl[symbol]["dividends"] += event["base_amount"]
                continue
            rate, price = event["fx_rate"], event["reference_price"]
            move(symbol, price, rate)
            pnl[symbol]["commissions"] -= event["fee"]
            pnl[symbol]["slippage"] -= event["slippage_cost"]
            if event["side"] == "buy":
                state[symbol] = (event["provider_units"], event["multiplier"], price, rate)
            else:
                state.pop(symbol)
        for symbol, row in end.items():
            move(symbol, row["provider_mark"], row["fx_rate"])
        totals = []
        for symbol in sorted(set(pnl) | missing_fx):
            amounts = pnl[symbol]
            total = None if symbol in missing_fx else sum(amounts.values())
            totals.append(total)
            contributions.append({"at": stamp, "symbol": symbol, **amounts,
                                  "complete": total is not None, "net_pnl": total})
        value = nav["equity"]
        usable = pd.notna(value) and pd.notna(prior_nav) and not missing_fx
        delta = value - prior_nav if usable else None
        residual = delta - sum(totals) if usable else None
        cash_residual = (value - nav["cash"] - sum(row["market_value"] for row in end.values())
                         if pd.notna(value) else None)
        tolerance = max(.01, abs(value) * 1e-10) if pd.notna(value) else .01
        status = ("incomplete_fx" if not usable else
                  "reconciled" if max(abs(residual), abs(cash_residual)) <= tolerance else "residual")
        exposures_today, shocks_today = exposure_snapshot(stamp, nav, end, raw)
        exposures.extend(exposures_today)
        shocks.extend(shocks_today)
        reconciliations.append({"at": stamp, "base_currency": raw["base_currency"], "nav": value,
                                "cash": nav["cash"], "nav_change": delta, "pnl_residual": residual,
                                "balance_residual": cash_residual, "tolerance": tolerance, "status": status,
                                "stale_positions": nav["stale_positions"],
                                "largest_position_weight": max((r["weight"] for r in exposures_today
                                    if r["dimension"] == "security" and r["bucket"] != "Cash"
                                    and r["weight"] is not None), default=0. if value else None),
                                "shock_pnl": sum(r["shock_pnl"] for r in shocks_today) if pd.notna(value) else None})
        prior, prior_nav = end, value
    return {"daily_contributions": contributions, "daily_reconciliation": reconciliations,
            "exposures": exposures, "shock": shocks}


def exposure_snapshot(stamp, nav, positions, raw):
    """A parallel 10% fall in foreign currencies versus the base. Local prices stay constant."""
    base = raw["base_currency"]
    values = defaultdict(list)
    shocks = []
    for dim, bucket in (("issuer", "Cash"), ("sector", "Cash"), ("currency", base), ("security", "Cash")):
        values[dim, bucket].append(nav["cash"])
    shocks.append({"at": stamp, "symbol": "Cash", "currency": base, "market_value": nav["cash"],
                   "fx_shock": 0., "shock_pnl": 0.})
    for symbol, row in positions.items():
        classification = raw.get("classifications", {}).get(symbol, {})
        if classification and pd.Timestamp(classification["available_at"]) > stamp:
            classification = {}
        for dim, bucket in (("issuer", classification.get("issuer", "Unmapped")),
                            ("sector", classification.get("sector", "Unmapped")),
                            ("currency", row["currency"]), ("security", symbol)):
            values[dim, bucket].append(row["market_value"])
        shock = -.10 if row["currency"] != base else 0.
        shocks.append({"at": stamp, "symbol": symbol, "currency": row["currency"],
                       "market_value": row["market_value"], "fx_shock": shock,
                       "shock_pnl": shock * row["market_value"] if pd.notna(row["market_value"]) else None})
    exposures = []
    for (dim, bucket), amounts in sorted(values.items()):
        value = sum(amounts) if all(pd.notna(amount) for amount in amounts) else None
        exposures.append({"at": stamp, "dimension": dim, "bucket": bucket, "market_value": value,
                          "weight": value / nav["equity"] if value is not None and nav["equity"] else None})
    return exposures, sorted(shocks, key=lambda row: (row["shock_pnl"] is None, row["shock_pnl"] or 0., row["symbol"]))


def benchmark_risk(daily, raw):
    basis = raw.get("benchmark_return_basis", "cash_total_return")
    annualization = raw.get("risk_sessions_per_year", 252)
    aligned = pd.DataFrame()
    if len(daily):
        values = daily[["equity", "benchmark"]].copy()
        values.loc[daily.stale_positions.gt(0), "equity"] = np.nan
        values.loc[daily.benchmark_stale, "benchmark"] = np.nan
        aligned = values.pct_change(fill_method=None).dropna()
    active = aligned["equity"] - aligned["benchmark"] if len(aligned) else pd.Series(dtype=float)
    return {"benchmark_return_basis": basis, "benchmark_base_currency": raw["base_currency"],
            "benchmark_anchor": "first usable valuation, fractional holding",
            "valuation_calendar": "last portfolio valuation of each UTC day",
            "annualization_sessions": annualization, "matched_daily_returns": len(active),
            "tracking_start": active.index.min() if len(active) else None,
            "tracking_end": active.index.max() if len(active) else None,
            "tracking_error": active.std(ddof=1) * math.sqrt(annualization)
                              if basis == "cash_total_return" and len(active) >= 2 else None}
