"""Compare archived tenbagger scenarios against corrected candidate ranking and maturity rules."""
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from filelock import FileLock

from ..assets import sha256
from ..feature_cache import stable_hash
from ..paths import OUTPUT_DIR, run_root, workflow_root
from ..storage import atomic_csv, copy_artifact
from ..utils import atomic_json
from .native_replay import NATIVE, build_engine
from .ranking import tenbagger_candidates

PARENT = "2026-12-10_us-tenbagger-portfolio"
INTEGER_RULES = "slots cadence regime shutdown technical cooldown probation rank_skip breadth".split()
REAL_RULES = ("gross halt trim_gain trim second_gain second_trim arm trail breakeven full_target "
              "time_gain max_gap cost max_adv reduce volatility").split()
REAL_STATS = "nav drawdown mean_weight gain loss mean_win_r mean_loss_r worst_r turnover".split()
INTEGER_STATS = "trades wins stops gaps stale trimmed halted open names".split()


class Settings(ct.Structure):
    _fields_ = [(name, ct.c_int) for name in INTEGER_RULES] + [(name, ct.c_double) for name in REAL_RULES]


class Stats(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in REAL_STATS] + [(name, ct.c_int) for name in INTEGER_STATS]


def save_run(folder, mode, config, engine, roles):
    atomic_json(folder / "manifest.json", {
        "schema": 1, "workflow": f"tenbagger-{mode}", "workflow_version": 1, "run_id": folder.name,
        "status": "complete", "parent_runs": [PARENT], "config": config, "engine": engine,
        "artifacts": {path: sha256(folder / path) for path in sorted(set(roles.values()))},
        "artifact_roles": roles, "catalog": {"topic": "Multibaggers and momentum",
                                              "title": f"Tenbagger {mode} sensitivity"},
    })


def _freeze_panel(family):
    archived = OUTPUT_DIR / "work" / PARENT
    folder = run_root("backtests") / f"{PARENT}-replay-inputs"
    folder.mkdir(parents=True, exist_ok=True)
    with FileLock(str(folder / ".freeze.lock")):
        manifest = folder / "manifest.json"
        if manifest.exists():
            frozen = json.loads(manifest.read_bytes())["artifacts"]
        else:
            frozen = {}
            for name in ("candidate.npy", "rank.npy", "quotes.npy"):
                source = archived / name
                path = folder / name
                if not path.exists():
                    copy_artifact(source, path)
                frozen[name] = sha256(source)
        for name, digest in frozen.items():
            if sha256(folder / name) != digest:
                raise ValueError(f"Frozen tenbagger panel mismatch: {name}")
        if not manifest.exists():
            atomic_json(manifest, {"schema": 1, "workflow": f"tenbagger-{family}-inputs", "run_id": folder.name,
                                   "parent_runs": [PARENT], "artifacts": frozen})
    return folder, frozen


def replay_ranking():
    parent = run_root("backtests") / PARENT
    frozen, checksums = _freeze_panel("ranking")
    info = json.loads((parent / "panel.json").read_bytes())
    quotes = np.load(frozen / "quotes.npy", mmap_mode="r")
    ranks = np.load(frozen / "rank.npy", mmap_mode="r")
    old = np.load(frozen / "candidate.npy", mmap_mode="r")
    source = NATIVE / "tenbagger.cpp"
    config = {"frozen_inputs": frozen.name, "parent_inputs": checksums, "top": info["top"],
              "tie_break": "symbol", "source_sha256": sha256(source), "ranking_source_sha256":
              sha256(NATIVE.parent / "ranking.py")}
    dates = pd.DatetimeIndex(info["dates"])
    if info["symbols"] != sorted(info["symbols"]):
        raise ValueError("Frozen panel must be in symbol order")
    bench = np.ascontiguousarray(pd.read_csv(parent / "benchmarks.csv", index_col=0).values)
    development = pd.read_csv(parent / "development.csv")
    rules = {r.id: json.loads(r.config) for r in development.itertuples()}
    locked = json.loads((parent / "locked.json").read_bytes())
    rules[0] = locked["baseline"]
    folder = run_root("backtests") / f"tenbagger-ranking-{stable_hash(config)[:14]}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "inputs").mkdir(exist_ok=True)
    work = workflow_root("work", "tenbagger-ranking")
    work.mkdir(parents=True, exist_ok=True)

    with FileLock(str(folder / ".run.lock")), TemporaryDirectory(dir=work) as temp:
        tmp = Path(temp)
        corrected = tmp / "candidate.npy"
        tenbagger_candidates(quotes, ranks, info["top"], corrected)
        new = np.load(corrected, mmap_mode="r")
        changed = (new != old).any(axis=-1)
        gaps = ((new >= 0).sum(axis=-1) - (old >= 0).sum(axis=-1))
        counts = []
        for lane, feature in np.argwhere(changed.any(axis=-1)):
            for day in np.flatnonzero(changed[lane, feature]):
                counts.append((info["caps"][lane], info["features"][feature], dates[day], int(gaps[lane, feature, day])))
        library = tmp / "replay.dylib"
        engine = build_engine(source, library, shared=True)
        engine["protocol"] = "tenbagger-sweep-v1"
        replay = ct.CDLL(str(library)).replay
        replay.argtypes = ([ct.c_void_p] * 3 + [ct.c_int] * 4
                           + [ct.POINTER(Settings), ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_void_p])
        replay.restype = Stats

        def run(task):
            group, rule_id, date = task
            rule = rules[rule_id]
            lane, feature = rule["cap"], rule["feature"]
            start = pd.Timestamp(date)
            a, b = dates.searchsorted([start, start + pd.DateOffset(years=4)])
            if not changed[lane, feature, max(0, a - 1):b].any():
                return None
            settings = Settings(**{key: rule[key] for key in [*INTEGER_RULES, *REAL_RULES]})
            outcomes = [replay(quotes.ctypes.data, data[lane, feature].ctypes.data, bench.ctypes.data,
                               len(info["symbols"]), info["top"], int(a), int(b - 1), ct.byref(settings),
                               None, None, 0, None) for data in (old, new)]
            first, second = outcomes
            return (group, rule_id, date, first.nav / 1e6 - 1, second.nav / 1e6 - 1,
                    first.drawdown, second.drawdown, first.trades, second.trades)

        evaluations = [("development", rule_id, date) for rule_id in development.id for date in locked["periods"]]
        for name in ("locked-windows", "exploratory-quarters", "exploratory-months"):
            cases = pd.read_csv(parent / (name + ".csv"), usecols=["id", "requested"])
            evaluations.extend((name, i, date) for i, date in cases.itertuples(index=False, name=None))
        columns = ["sample", "rule", "start", "archived_return", "corrected_return", "archived_drawdown",
                   "corrected_drawdown", "archived_trades", "corrected_trades"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = pd.DataFrame((row for row in pool.map(run, evaluations) if row is not None), columns=columns)
        results["return_change_pp"] = 100 * (results.corrected_return - results.archived_return)
        results["drawdown_change_pp"] = 100 * (results.corrected_drawdown - results.archived_drawdown)
        copy_artifact(corrected, folder / "inputs/candidate.npy")
        atomic_csv(results, folder / "results/paired-results.csv", index=False)
        atomic_csv(pd.DataFrame(counts, columns=["universe", "feature", "session", "recovered_candidates"]),
                   folder / "results/candidate-changes.csv", index=False)
        save_run(folder, "ranking", config, engine, {
            "Variants": "results/paired-results.csv", "Candidate changes": "results/candidate-changes.csv",
            "Candidates": "inputs/candidate.npy",
        })
    return folder


def replay_momentum():
    from .momentum import DAYS, PREVIOUS, SHARES, data_sources, frame, select_candidates

    source = NATIVE / "momentum.cpp"
    config = {"start": "2022-12-01", "end": "2026-11-30", "slots": 4, "cooldown": 4,
              "fee_per_side": 0.0015, "capital": 1.0, "target_multiple": 3.0,
              "published_entry_cutoff_sessions": 5, "comparison_entry_cutoff_sessions": -1,
              "inputs": {str(p.name): sha256(p) for p in (PREVIOUS / "inputs/roster.csv",
                         PREVIOUS / "inputs/cmc.json", SHARES)}, "source_sha256": sha256(source),
              "signal_source_sha256": sha256(NATIVE.parent / "momentum.py")}
    folder = run_root("backtests") / f"tenbagger-momentum-{stable_hash(config)[:14]}"
    folder.mkdir(parents=True, exist_ok=True)
    work = workflow_root("work", "tenbagger-momentum")
    work.mkdir(parents=True, exist_ok=True)
    with FileLock(str(folder / ".run.lock")), TemporaryDirectory(dir=work) as temp:
        roster, caps, shares = data_sources()
        roster = roster[roster.symbol.isin(set(caps) | set(shares))].sort_values("symbol")
        jobs = [(row.symbol, row.price_object, row.source_sha256, caps.get(row.symbol, {}), shares.get(row.symbol))
                for row in roster.itertuples(index=False)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            prices, scores, market_caps = (np.ascontiguousarray(np.stack(parts, axis=-1))
                                          for parts in zip(*pool.map(frame, jobs), strict=True))
        picks = select_candidates(scores[0], market_caps[0])
        library = Path(temp) / "momentum.dylib"
        engine = build_engine(source, library, shared=True)
        trial = ct.CDLL(str(library)).momentum
        pointer_float = ct.POINTER(ct.c_float)
        trial.argtypes = ([pointer_float] * 4 + [ct.POINTER(ct.c_int)] + [ct.c_int] * 6 + [ct.c_double] * 7
                          + [ct.c_int, ct.c_bool, ct.POINTER(ct.c_double), ct.c_char_p])
        trial.restype = None
        a, b = DAYS.get_indexer([config["start"], config["end"]])
        outcomes = []
        roles = {}
        for variant, cutoff, liquidate in (("published", 5, True), ("continuous", -1, False)):
            stats = np.zeros(11, dtype="float64")
            target = Path(temp) / "ledger.csv"
            trial(*(bar.ctypes.data_as(pointer_float) for bar in prices),
                  picks.ctypes.data_as(ct.POINTER(ct.c_int)), len(roster), picks.shape[1], a, b,
                  config["slots"], config["cooldown"], 1., 1000., .80, config["target_multiple"], 1.,
                  config["fee_per_side"], 1., cutoff, liquidate, stats.ctypes.data_as(ct.POINTER(ct.c_double)),
                  str(target).encode())
            ledger = pd.read_csv(target)
            ledger["symbol"] = roster.symbol.to_numpy()[ledger.symbol_id.to_numpy(dtype=int)]
            for key in ("buy_day", "exit_day"):
                ledger[key] = DAYS[ledger[key].to_numpy(dtype=int)]
            path = f"ledgers/{variant}-trades.csv"
            atomic_csv(ledger, folder / path, index=False)
            roles[f"{variant.capitalize()} trades"] = path
            outcomes.append((variant, cutoff, liquidate, *stats[:5]))
        result = pd.DataFrame(outcomes, columns=["variant", "entry_cutoff_sessions", "liquidate_at_end",
                                                  "return", "drawdown", "entries", "wins", "closed_trades"])
        archived = pd.read_csv(run_root("backtests") / PARENT / "momentum_leader_trades.csv", parse_dates=["buy_day", "exit_day"])
        rebuilt = pd.read_csv(folder / "ledgers/published-trades.csv", parse_dates=["buy_day", "exit_day"])
        for key in ("symbol", "buy_day", "exit_day", "reason"):
            if rebuilt[key].tolist() != archived[key].tolist():
                raise ValueError(f"Published weekly momentum replay disagrees at {key}")
        if not np.allclose(rebuilt.total_return, archived.total_return):
            raise ValueError("Published weekly momentum returns changed")
        atomic_csv(result, folder / "results/summary.csv", index=False)
        roles["Summary"] = "results/summary.csv"
        save_run(folder, "maturity", config, engine, roles)
    return folder
