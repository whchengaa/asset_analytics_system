"""Study outcomes anchored to scheduled observations and saved signal records."""
import math

import numpy as np
import pandas as pd

from ..metrics import metric_definition
from .config import temporal_refs
from .history import evaluate, qualification, screens


def result_unit(raw, item):
    kind = raw["outcome"]
    if kind == "auto":
        if item.asset_type != "sovereign_yield":
            return "return"
        return "basis_points" if "yield_multiplier" in raw else "change"
    return kind


def measurement(start, end, unit, raw):
    if not np.isfinite(start) or not np.isfinite(end):
        return np.nan
    if unit == "return":
        return end / start - 1 if start > 0 and end > 0 else np.nan
    return (end - start) * (raw["yield_multiplier"] if unit == "basis_points" else 1)


def describe(values):
    values = pd.Series(values, dtype=float).dropna()
    return {
        "count": len(values), "mean": values.mean(), "median": values.median(),
        "positive_fraction": values.gt(0).mean(), "p10": values.quantile(.1),
        "p90": values.quantile(.9), "worst": values.min(), "best": values.max(),
    }


def open_reference(schedule, stamps):
    return pd.DatetimeIndex(schedule.opening).searchsorted(stamps, side="right")


def endpoint_positions(index, anchors, horizon, raw):
    if raw["horizon_unit"] in {"sessions", "bars"}:
        return anchors + horizon, None
    target = index[np.minimum(anchors, len(index) - 1)] + pd.Timedelta(days=horizon)
    policy = raw["endpoint_policy"]
    positions = index.searchsorted(target, side="right") - 1 if policy == "previous_session" else index.searchsorted(target)
    return positions, target


def outcomes(history, settings, anchor_pos, horizon):
    raw = settings.raw
    index = history.schedule.index
    cutoff = min(pd.Timestamp(raw["outcome_end"]), pd.Timestamp(history.metadata["study_latest_completed"]))
    limit = index.searchsorted(cutoff, side="right")
    reference_field = "Close" if raw["reference"] == "signal_close" else "Open"
    observed = history.bars.reindex(index)
    # Expected endpoints use the full calendar, including dates after the data cutoff.
    end_pos, targets = endpoint_positions(index, anchor_pos, horizon, raw)
    safe_a = np.clip(anchor_pos, 0, len(index) - 1)
    safe_b = np.clip(end_pos, 0, len(index) - 1)
    starts = observed[reference_field].to_numpy()[safe_a]
    ends = observed[raw.get("endpoint", "close").title()].to_numpy()[safe_b]
    missing = np.r_[0, np.cumsum(~index.isin(history.bars.index))]
    anchors = anchor_pos
    statuses = np.full(len(anchor_pos), "complete", dtype=object)
    statuses[missing[safe_b + 1] - missing[safe_a] > 0] = "missing_session"
    statuses[~np.isfinite(starts) | ~np.isfinite(ends)] = "missing_price"
    statuses[end_pos <= anchors] = "no_calendar_endpoint"
    if targets is not None and raw["endpoint_policy"] == "exact":
        statuses[(end_pos < len(index)) & (index[safe_b] != targets)] = "no_calendar_endpoint"
    future = (end_pos >= limit) | (anchors >= limit)
    if targets is not None:
        future |= targets > pd.Timestamp(raw["outcome_end"])
    outside_cache = (safe_b > index.searchsorted(history.bars.index[-1], side="right") - 1)
    statuses[outside_cache & (statuses != "no_calendar_endpoint")] = "beyond_cache"
    statuses[future] = "unfinished"
    unit = result_unit(raw, history.item)
    if unit == "return":
        valid = (starts > 0) & (ends > 0)
        values = np.divide(ends, starts, out=np.full(len(starts), np.nan), where=valid) - 1
    else:
        values = ends - starts
        if unit == "basis_points":
            values *= raw["yield_multiplier"]
    statuses[(statuses == "complete") & ~np.isfinite(values)] = "invalid_price"
    values[statuses != "complete"] = np.nan
    return end_pos, targets, starts, ends, statuses, values


def scalar_thresholds(rule):
    for key in ("all", "any"):
        if key in rule:
            for child in rule[key]:
                yield from scalar_thresholds(child)
            return
    for key in ("cross_above", "cross_below", "not"):
        if key in rule:
            yield from scalar_thresholds(rule[key])
            return
    metric = rule.get("metric")
    if isinstance(metric, str) and "value" in rule:
        yield metric, rule["value"]


def panel_metrics(references):
    return [name for name in sorted(references)
            if metric_definition(name).kind not in {"open", "high", "low", "close", "sma"}]


def run_study(dataset, settings):
    raw = settings.raw
    exit_at_open = raw.get("endpoint") == "open"
    selected, screen_log = screens(dataset, settings)
    events, windows, summary, charts = [], [], [], []
    refs = temporal_refs(raw["event"])
    for ticker in dataset.symbols:
        h = dataset.frames.get(ticker)
        if h is None:
            continue
        if h.bars.empty:
            continue
        index = h.schedule.index
        signal = evaluate(raw["event"], h.features)
        eligibility, qualified_at = qualification(dataset, settings, selected, ticker)
        scope = (index >= settings.start) & (index <= settings.end)
        possible = np.flatnonzero(scope & h.features["daily.status"].eq("fresh") & signal.notna())
        positions = np.flatnonzero(scope & h.features["daily.status"].eq("fresh")
                                   & signal.fillna(False) & eligibility.notna())
        kept = []
        for i in positions:
            if not kept or i - kept[-1] > raw["cooldown"]:
                kept.append(i)
        if raw["reference"] == "signal_close":
            refs_pos = np.arange(len(index))
        elif raw["reference"] == "next_session_open":
            # Research benchmark. In continuous markets the next bar's open
            # may share the closing boundary of the signal bar.
            refs_pos = np.arange(len(index)) + 1
        else:
            refs_pos = open_reference(h.schedule, h.schedule.available)
        unit = result_unit(raw, h.item)
        evidence = {i: [] for i in kept}
        for n in raw["horizons"]:
            ep, targets, starts, ends, statuses, values = outcomes(h, settings, refs_pos, n)
            previous_end = -1
            next_refs = [refs_pos[i] for i in kept[1:]] + [math.inf]
            good = []
            horizon_rows = []
            for i, next_ref in zip(kept, next_refs):
                a, b = refs_pos[i], ep[i]
                overlaps = bool(a <= previous_end or next_ref <= b)
                previous_end = max(previous_end, b)
                anchor_date = index[a] if a < len(index) else None
                valid_reference = anchor_date is not None and anchor_date <= pd.Timestamp(raw["outcome_end"])
                row = {
                    "id": f"{ticker}-{index[i]:%Y%m%d}", "symbol": ticker, "signal": index[i],
                    "horizon": n, "horizon_unit": raw["horizon_unit"], "unit": unit,
                    "reference_at": anchor_date if valid_reference else None,
                    "reference_field": "Close" if raw["reference"] == "signal_close" else "Open",
                    "reference": starts[i] if valid_reference else None,
                    "target_at": targets[i] if targets is not None else index[b] if b < len(index) else None,
                    "endpoint_at": index[b] if b < len(index) and statuses[i] != "no_calendar_endpoint" else None,
                    "endpoint_field": "Open" if exit_at_open else "Close",
                    "endpoint": ends[i] if statuses[i] == "complete" else None,
                    "value": values[i], "status": statuses[i], "overlap": overlaps,
                }
                if statuses[i] == "complete":
                    begin = a + (raw["reference"] == "signal_close")
                    # An open exit observes only the opening price of its final
                    # bar. The high and low of that session occur after the exit.
                    span = h.bars.reindex(index[begin:b + (not exit_at_open)])
                    high = span.High.max(skipna=False) if len(span) else ends[i]
                    low = span.Low.min(skipna=False) if len(span) else ends[i]
                    if exit_at_open:
                        high, low = max(high, ends[i]), min(low, ends[i])
                    hi = measurement(starts[i], high, unit, raw)
                    lo = measurement(starts[i], low, unit, raw)
                    row["favorable"] = max(0., hi) if np.isfinite(hi) else np.nan
                    row["adverse"] = min(0., lo) if np.isfinite(lo) else np.nan
                    good.append(row)
                windows.append(row)
                horizon_rows.append(row)
                evidence[i].append(row)
            baseline = possible[statuses[possible] == "complete"]
            counts = pd.Series([r["status"] for r in horizon_rows], dtype=str).value_counts()
            summary.append({
                "symbol": ticker, "horizon": n, "horizon_unit": raw["horizon_unit"], "unit": unit,
                "events": len(kept), "cooldown_excluded": len(positions) - len(kept),
                "first_eligible_observation": index[possible[0]] if len(possible) else None,
                "last_eligible_observation": index[possible[-1]] if len(possible) else None,
                "first_signal": good[0]["signal"] if good else None,
                "last_signal": good[-1]["signal"] if good else None,
                "first_reference": good[0]["reference_at"] if good else None,
                "last_endpoint": good[-1]["endpoint_at"] if good else None,
                "median_favorable": pd.Series([r["favorable"] for r in good], dtype=float).median(),
                "median_adverse": pd.Series([r["adverse"] for r in good], dtype=float).median(),
                **describe([r["value"] for r in good]),
                **{f"baseline_{key}": v for key, v in describe(values[baseline]).items()},
                "baseline_first": index[baseline[0]] if len(baseline) else None,
                "baseline_last": index[baseline[-1]] if len(baseline) else None,
                "incomplete": len(kept) - len(good),
                "exclusions": ", ".join(f"{k}={v}" for k, v in counts.items() if k != "complete"),
                "overlapping": sum(r["overlap"] for r in good),
            })
        for i in kept:
            date = index[i]
            key = f"{ticker}-{date:%Y%m%d}"
            signal_values = {name: h.features[name].iloc[i] for name in sorted(refs)}
            events.append({
                "id": key, "symbol": ticker, "signal": date, "available_at": h.schedule.available.iloc[i],
                "signal_close": h.bars.Close.loc[date], "screen_session": qualified_at.iloc[i],
                **{f"previous_{name}": h.features[name].iloc[i - 1] if i else None for name in sorted(refs)},
                **signal_values,
            })
            marker = {"date": date, "y": h.bars.Close.loc[date], "text": "Signal close",
                      "kind": "signal"}
            markers = [marker]
            rows = evidence[i]
            if raw["reference"] != "signal_close" and rows and pd.notna(rows[0]["reference"]):
                markers.append({"date": rows[0]["reference_at"], "y": rows[0]["reference"],
                                "text": "Entry open" if exit_at_open else "Open reference", "kind": "reference"})
            panels = panel_metrics(refs)
            thresholds = [{"metric": name, "y": value}
                          for name, value in dict.fromkeys(scalar_thresholds(raw["event"]))
                          if name in panels]
            for name in panels:
                value = signal_values[name]
                if pd.notna(value) and np.isfinite(value):
                    label = name.split(".", 1)[1].replace("_", " ").upper()
                    markers.append({"date": date, "y": value, "kind": "indicator",
                                    "metric": name, "text": f"{label} · {value:.4g}"})
            last = date
            for row in rows:
                if row["status"] == "complete":
                    last = max(last, row["endpoint_at"])
                    value = row["value"]
                    outcome = f"{value:+.2%}" if unit == "return" else f"{value:+.4g} {unit}"
                    label = f"{row['horizon']}{'d' if raw['horizon_unit'] == 'calendar_days' else ' bars' if raw['horizon_unit'] == 'bars' else ' sessions'}"
                    text = f"Day {row['horizon']} exit open / {outcome}" if exit_at_open else f"{label} endpoint / {outcome}"
                    markers.append({"date": row["endpoint_at"], "y": row["endpoint"],
                                    "text": text, "kind": "endpoint"})
            if len(markers) > 1 and markers[1]["kind"] == "reference":
                last = max(last, markers[1]["date"])
            notes = [f"{r['horizon']}: {r['status']}" for r in rows if r["status"] != "complete"]
            charts.append({
                "id": key, "symbol": ticker, "kind": "event", "start": date, "end": last,
                "measurement_start": rows[0]["reference_at"] if rows else date,
                "measurement_end": last if any(r["status"] == "complete" for r in rows) else None,
                "label": raw.get("event_label", raw["name"]), "markers": markers,
                "thresholds": thresholds, "panels": panels,
                "result": "; ".join(
                    f"{r['horizon']}: {r['value']:+.2%}" if r["unit"] == "return"
                    else f"{r['horizon']}: {r['value']:+.4g} {r['unit']}"
                    for r in rows if r["status"] == "complete"
                ),
                "note": "Endpoints are hypothetical exits. " + ("Unavailable: " + ", ".join(notes) if notes else ""),
            })
    return {"events": events, "outcomes": windows, "summary": summary, "screens": screen_log}, charts
