"""Chronological local cap-band studies with purging and family-wise inference."""
from collections import defaultdict
from itertools import permutations
import math

import numpy as np
import pandas as pd

from ..backtesting.events import endpoint_positions
from ..utils import atomic_json
from .inputs import date, fingerprint, read_json, timestamp
from .report import _section, render_html
from .run import load_bundle, rule_clock, stage, write_manifest
from .settings import RULE_VERSION


def compound(series, window):
    return np.expm1(np.log1p(series.where(series.gt(-1))).rolling(window).sum())


def design(leader, follower, market, industry, lookback, outcome, event_z):
    factors = pd.DataFrame({"leader": compound(leader, lookback), "own": compound(follower, lookback),
                            "market": compound(market, lookback), "industry": compound(industry, lookback),
                            "own_21": compound(follower, 21)})
    past = factors["leader"].shift()
    prior_mean, prior_std = past.rolling(60).mean(), past.rolling(60).std()
    standardized = (factors["leader"] - prior_mean) / prior_std.where(prior_std.gt(0))
    leader_prior = compound(leader, 21).shift()
    event = pd.Series(None, index=leader.index, dtype=object)
    event.loc[standardized.ge(event_z) & leader_prior.gt(0)] = "continuation"
    event.loc[standardized.ge(event_z) & leader_prior.le(0)] = "recovery"
    event.loc[standardized.le(-event_z) & leader_prior.ge(0)] = "deterioration"
    factors["event"] = event
    anchors = np.arange(len(follower), dtype=int)
    # Use the same session-index endpoint rules as registered event studies.
    ends, _ = endpoint_positions(follower.index, anchors, outcome, {"horizon_unit": "bars"})
    forward = compound(follower, outcome)
    factors["outcome"] = forward.reindex(follower.index.take(np.minimum(ends, len(anchors) - 1))).to_numpy()
    factors.loc[ends >= len(anchors), "outcome"] = np.nan
    factors["anchor"] = anchors
    factors["end"] = ends
    return factors.replace([np.inf, -np.inf], np.nan).dropna()


def nonoverlap(frame):
    use, endpoint = [], -1
    for row in frame.itertuples():
        if row.anchor > endpoint:
            use.append(row.Index)
            endpoint = row.end
    return frame.loc[use]


def fit(train, test, columns, ridge):
    x = train[columns].to_numpy()
    means, scales = x.mean(axis=0), x.std(axis=0)
    scales[scales == 0] = 1
    scaled = (x - means) / scales
    y = train["outcome"].to_numpy()
    coefficients = np.linalg.solve(scaled.T @ scaled + np.eye(scaled.shape[1]) * ridge,
                                   scaled.T @ (y - y.mean()))
    result = y.mean() + ((test[columns].to_numpy() - means) / scales) @ coefficients
    return result, float(coefficients[-1])


def bootstrap(values, draws, seed):
    values = np.asarray(values)
    average = values.mean()
    length = max(2, math.ceil(len(values) ** (1 / 3)))
    rng = np.random.default_rng(seed)
    beginnings = rng.integers(0, len(values), size=(draws, math.ceil(len(values) / length), 1))
    indices = ((beginnings + np.arange(length)) % len(values)).reshape(draws, -1)[:, :len(values)]
    means = values[indices].mean(axis=1)
    p = (1 + (means - average >= average).sum()) / (draws + 1)
    return float(p), [float(x) for x in np.quantile(means, [.025, .975])]


def evaluate(frame, event, settings, *, seed=0):
    eligible = frame.loc[frame["event"].eq(event)]
    if len(eligible) < 12:
        return {"status": "insufficient_history", "events": 0, "available_events": len(eligible), "folds": []}
    # Generate non-overlapping relevant anchors before splitting the sample.
    matching = nonoverlap(eligible)
    k = settings["study_folds"]
    divisions = np.array_split(np.arange(len(matching)), k + 1)
    details, errors = [], []
    columns = ["own", "market", "industry", "own_21"]
    for indexes in divisions[1:]:
        if len(indexes) < 2:
            continue
        test = matching.iloc[indexes]
        train = nonoverlap(eligible.loc[eligible["end"] < test["anchor"].iloc[0]])
        if len(train) < 8:
            continue
        baseline, _ = fit(train, test, columns, settings["study_ridge"])
        augmented, direction = fit(train, test, [*columns, "leader"], settings["study_ridge"])
        outcome = test["outcome"].to_numpy()
        baseline_error, augmented_error = (outcome - baseline) ** 2, (outcome - augmented) ** 2
        advantage = baseline_error - augmented_error
        errors.extend(advantage.tolist())
        details.append({"train": len(train), "test": len(test), "train_through": date(train.index[-1]),
                        "train_last_outcome_position": int(train["end"].iloc[-1]),
                        "test_start_position": int(test["anchor"].iloc[0]),
                        "test_start": date(test.index[0]), "test_end": date(test.index[-1]),
                        "baseline_mse": float(baseline_error.mean()), "augmented_mse": float(augmented_error.mean()),
                        "incremental_mse": float(advantage.mean()), "leader_coefficient": direction,
                        "anchors": [date(d) for d in test.index]})
    if not errors:
        return {"status": "insufficient_history", "events": 0, "available_events": len(eligible), "folds": []}
    consistent = all(f["incremental_mse"] > 0 for f in details) and len({
        np.sign(f["leader_coefficient"]) for f in details if f["leader_coefficient"] != 0
    }) == 1 and all(f["leader_coefficient"] != 0 for f in details)
    p, interval = bootstrap(errors, settings["study_bootstrap"], seed)
    return {"status": "candidate_relationship" if np.mean(errors) > 0 else "exploratory",
            "events": len(errors), "available_events": len(eligible), "folds": details,
            "incremental_mse": float(np.mean(errors)), "p_value": p, "interval_95": interval,
            "consistent_direction": consistent}


def adjust(rows, settings, mode):
    eligible = sorted([row for row in rows if row.get("p_value") is not None], key=lambda row: row["p_value"])
    maximum = 0
    for index, row in enumerate(eligible):
        maximum = max(maximum, min(1, row["p_value"] * (len(eligible) - index)))
        row["adjusted_p"] = maximum
        if mode == "exploratory":
            row["status"] = "exploratory"
        elif (len(row["folds"]) >= settings["study_folds"] and row["events"] >= settings["study_min_events"]
              and row["incremental_mse"] > 0 and row["consistent_direction"] and maximum <= settings["study_alpha"]):
            row["status"] = "supported_predictive_relationship"
        elif len(row["folds"]) < settings["study_folds"] or row["events"] < settings["study_min_events"]:
            row["status"] = "insufficient_history"


def current_cohort(path, metadata):
    return {market: pd.read_parquet(path / "series" / f"{market}.parquet")
            for market in sorted({row["market"] for row in metadata.values()})
            if (path / "series" / f"{market}.parquet").is_file()}


def prospective_panels(settings, path, manifest):
    """Use completed returns from actual dated daily scans and monthly frozen holdings."""
    history = []
    end = timestamp(manifest["as_of"])
    for candidate in settings.runs.glob("*/manifest.json"):
        saved = read_json(candidate)
        captured = timestamp(saved.get("archived_at", saved.get("created_at")))
        cutoff = timestamp(saved.get("as_of"))
        if (saved.get("kind") == "scan" and saved.get("scope", "full_cache") == manifest.get("scope", "full_cache")
                and captured is not None and cutoff is not None and captured <= end):
            history.append((captured, cutoff, candidate.parent, saved))
    history.sort()
    clock = rule_clock(settings, end)
    definitions, market_values, provenance, history_rows = {}, defaultdict(dict), [], []
    for captured, cutoff, folder, saved in history:
        load_bundle(folder)
        group_meta = read_json(folder / "group_definitions.json")
        observed = {o["symbol"]: o for o in read_json(folder / "observations.json")}
        calendars = read_json(folder / "inputs.json")["calendars"]
        history_rows.append((captured, folder, group_meta, observed, calendars))
        for key, meta in group_meta.items():
            definitions[key] = meta
        provenance.append({"run_id": saved["run_id"], "created_at": captured.isoformat(), "as_of": cutoff.isoformat(),
                           "inputs_sha256": saved["input_sha256"]})
    for market in sorted({record["market"] for record in definitions.values()}):
        schedule = clock.schedule(market)
        opening = schedule.get("open", pd.Series(schedule.index.tz_localize("UTC"), index=schedule.index))
        monthly, active, used_month = {}, None, None
        for session, close in schedule.loc[schedule["close"].le(clock.cutoff), "close"].items():
            day = date(session)
            month = day[:7]
            if month != used_month:
                eligible = [r for r in history_rows if r[0] < opening.at[session]]
                if eligible:
                    active = eligible[-1]
                    used_month = month
                    monthly[day] = active[1].name
            if active is None:
                continue
            # Use the earliest observation of the completed session, before the
            # next session closes, and keep the month-start constituent list.
            position = schedule.index.get_loc(session)
            if position + 1 == len(schedule):
                continue
            next_close = schedule["close"].iloc[position + 1]
            daily = next((r for r in history_rows if close <= r[0] < next_close and
                          r[4].get(market, {}).get("latest_session") == day), None)
            if daily is None:
                continue
            observed = daily[3]
            row = {}
            def value(symbol):
                obs = observed.get(symbol, {})
                return (obs["returns"].get("1") if obs.get("status") == "fresh" and obs.get("date") == day and
                        obs.get("as_known_price_revision") else None)

            for key, meta in active[2].items():
                if meta["market"] != market or len(meta["members"]) < settings["min_issuers"]:
                    continue
                values = [value(symbol) for symbol in meta["members"].values()]
                usable = [v for v in values if v is not None]
                if len(usable) / len(values) >= settings["coverage"]:
                    row[key] = float(np.mean(usable))
            benchmark = settings["benchmarks"].get(market)
            broad = value(benchmark)
            row["benchmark"] = broad if broad is not None else row.get(f"{market}|stock|market|||")
            market_values[market][session] = row
        if monthly:
            provenance.append({"market": market, "effective_membership_snapshots": monthly})
    panels = {market: pd.DataFrame.from_dict(rows, orient="index").astype(float).reindex(
        clock.schedule(market).loc[min(rows):max(rows)].index) for market, rows in market_values.items() if rows}
    return panels, definitions, provenance


def study(settings, path, mode):
    path, parent = load_bundle(path)
    if parent.get("kind") != "scan":
        raise ValueError("A discovery study requires a scan bundle")
    settings = type(settings)(settings.root, read_json(path / "inputs.json")["config"], parent["config_sha256"])
    metadata = read_json(path / "group_definitions.json")
    if mode == "exploratory":
        panels, provenance = current_cohort(path, metadata), [{"run_id": parent["run_id"], "membership": "current_cohort"}]
    else:
        panels, metadata, provenance = prospective_panels(settings, path, parent)
    strata, output = defaultdict(list), []
    for key, group in metadata.items():
        if (group["level"] in {"industry_size", "sector_size"} and group["cap_band"] != "unclassified"
                and len(group["members"]) >= settings["min_issuers"]):
            strata[group["market"], group["level"], group["sector"], group["industry"]].append(key)
    for (market, level, sector, industry), groups in sorted(strata.items()):
        aggregate = f"{market}|stock|{'industry' if level == 'industry_size' else 'sector'}|{sector}|{industry}|"
        panel = panels.get(market, pd.DataFrame())
        if aggregate not in panel or "benchmark" not in panel:
            continue
        for leader, follower in permutations(sorted(set(groups) & set(panel)), 2):
            for lookback in settings["study_lookbacks"]:
                for outcome in settings["study_outcomes"]:
                    sample = design(panel[leader], panel[follower], panel["benchmark"], panel[aggregate],
                                    lookback, outcome, settings["study_event_z"])
                    for event in ("continuation", "recovery", "deterioration"):
                        specification = [leader, follower, lookback, outcome, event]
                        seed = int(fingerprint(specification)[:8], 16)
                        result = evaluate(sample, event, settings, seed=seed)
                        output.append({"market": market, "asset_type": "stock", "sector": sector,
                                       "industry": industry, "left": leader, "right": follower, "event": event,
                                       "lookback": lookback, "outcome": outcome, "mode": mode, "unit": "sessions",
                                       **result})
    adjust(output, settings, mode)
    digest = fingerprint([parent["run_id"], mode, provenance, RULE_VERSION])
    destination = path / "studies" / f"{mode}_{digest[:12]}"
    if destination.exists():
        load_bundle(destination)
        return destination
    with stage(destination) as folder:
        atomic_json(folder / "results.json", output, compact=True)
        atomic_json(folder / "provenance.json", provenance)
        notes = ("Current-cohort historical comparison. Contemporary cohort membership can bias these results."
                 if mode == "exploratory" else "Only actual archived daily observations and prior membership snapshots are eligible.")
        count = sum(row["status"] == "supported_predictive_relationship" for row in output)
        status = "No eligible cap-band study pairs." if not output else f"{len(output):,} specifications and {count} supported predictive relationships."
        (folder / "briefing.md").write_text(f"# Leadership research\n\n{notes}\n\n{status}\n\n"
                                           "Models use follower, local market, and sector or industry history. "
                                           "Forward returns are purged, evaluated in chronological folds, and tested "
                                           "with a block bootstrap and Holm correction.\n", encoding="utf-8")
        render_html(folder, "Leadership research", f"{notes} {status}", [
            _section("Study specifications", output, ("market", "sector", "industry", "left", "right", "event",
                                                      "lookback", "outcome", "events", "incremental_mse",
                                                      "adjusted_p", "status"), "results.json")],
                    (("Scan", "../../index.html"), ("Briefing", "briefing.md"), ("Provenance", "provenance.json")))
        write_manifest(folder, {"kind": "study", "parent": parent["run_id"], "mode": mode, "rules": RULE_VERSION,
                                "as_of": parent["as_of"], "study_sha256": digest, "specifications": len(output),
                                "supported": count, "status": "completed" if output else "insufficient_history"})
    return destination
