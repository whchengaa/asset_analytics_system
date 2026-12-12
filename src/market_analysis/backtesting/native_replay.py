"""Rebuild native SPY trials from frozen inputs and named policy settings."""
import csv
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import tomllib

import pandas as pd

from ..assets import sha256
from ..feature_cache import stable_hash
from ..paths import CONFIG_DIR, PROJECT_DIR, run_root, workflow_root
from ..storage import atomic_csv, copy_artifact
from ..utils import atomic_json

NATIVE = Path(__file__).with_name("native")
COMPILER_FLAGS = ("-std=c++17", "-O3", "-Wall", "-Wextra", "-Wpedantic")
RULE_ORDER = ("risk", "gap", "pull_depth", "pull", "ema", "partial", "step", "trail", "arm", "breakeven", "max_days")
PROFIT_ORDER = ("mode", "arm", "trigger", "fraction", "keep", "rearm", "limit", "signal")
ROTATION_ORDER = ("asset", "gate", "source", "fraction", "cap", "reserve", "top")
ENTRY_POLICIES = {"opening_price_scenario": 0, "following_session_open": 1}
SUMMARY_FIELDS = (
    "window_id", "ending_nav", "max_drawdown", "long_trades", "short_trades", "closed_trades", "closed_wins",
    "closed_shorts", "short_wins", "long_pnl", "short_pnl", "borrow_usd", "worst_trade", "losses_over_three",
    "gap_stops", "ambiguous", "peak_slots", "stale_days", "final_stale_value", "qualifying",
    "average_win", "average_loss", "marked_wins", "profit_fills", "profit_proceeds", "profit_pnl",
)
CHECKPOINT_FIELDS = ("window_id", "mark_index", "ending_nav", "max_drawdown", "entries", "positions",
                     "profit_fills", "profit_pnl", "profit_proceeds", "stale_days", "etf_buys", "etf_sells",
                     "etf_bought", "etf_sold", "etf_value", "etf_pnl", "cash")
PARENT = "2026-12-10_us-spy-ema50-rolling-windows"
AUXILIARY = {"calendar_path": "calendar.dat", "candidate_path": "candidates.dat", "permission_path": "permissions.dat"}


def fields(values, names):
    if values.keys() != set(names):
        raise ValueError(f"Native parameter names must match {', '.join(names)}")
    return [values[name] for name in names]


def encode_trial(row, state, inputs, policy, *, profit=None, rotation=None, ledger="-", checkpoints="-"):
    rules = state["stock_rules"]
    values = ["spy-v1", row.window_id, row.mark_index, row.end_index,
              rules["short_slots"], rules["long_slots"], rules["cooldown"], rules["borrow"],
              *fields(rules["long"], RULE_ORDER), *fields(rules["short"], RULE_ORDER),
              inputs["candidate_path"], ledger, inputs["permission_path"], int(state["exit_disallowed"]),
              *fields(profit or dict.fromkeys(PROFIT_ORDER, 0), PROFIT_ORDER), checkpoints,
              *fields(rotation or dict.fromkeys(ROTATION_ORDER, 0), ROTATION_ORDER), ENTRY_POLICIES[policy]]
    tokens = list(map(str, values))
    if any(not token or any(c.isspace() for c in token) for token in tokens):
        raise ValueError("Native request fields must be nonempty and contain no whitespace")
    return " ".join(tokens)


def build_engine(source, binary, *, shared=False):
    flags = [*COMPILER_FLAGS]
    if shared:
        import sys

        flags.extend(["-dynamiclib"] if sys.platform == "darwin" else ["-shared", "-fPIC"])
    subprocess.run(["clang++", *flags, str(source), "-o", str(binary)], check=True)
    return {"source": source.name, "source_sha256": sha256(source),
            "compiler": subprocess.check_output(["clang++", "--version"], text=True).splitlines()[0],
            "flags": flags, "binary_sha256": sha256(binary), "protocol": "spy-v1" if not shared else "momentum-v1"}


def _verified(path, digest):
    if sha256(path) != digest:
        raise ValueError(f"Frozen input checksum mismatch: {path}")
    return path


def freeze_spy_inputs(parent=None):
    parent = parent or run_root("backtests") / PARENT
    source = parent / "replay-state.json"
    state = json.loads(source.read_bytes())
    inputs = parent / "inputs"
    _verified(inputs / "inputs.json", state["inputs_sha256"])
    _verified(parent / "window-plan.csv", state["window_plan_sha256"])
    frozen = run_root("backtests") / f"spy-ema50-replay-inputs-{sha256(source)[:12]}"
    from filelock import FileLock

    frozen.mkdir(exist_ok=True, parents=True)
    with FileLock(str(frozen / ".freeze.lock")):
        for field, name in AUXILIARY.items():
            expected = state["shared_files_sha256"][field]
            target = frozen / name
            if not target.is_file():
                copy_artifact(_verified(PROJECT_DIR / state[field], expected), target)
            _verified(target, expected)
        atomic_json(frozen / "manifest.json", {
            "schema": 1, "workflow": "spy-replay-inputs", "run_id": frozen.name, "parent_runs": [parent.name],
            "artifacts": {name: state["shared_files_sha256"][key] for key, name in AUXILIARY.items()},
            "source_state_sha256": sha256(source),
        })
    return state, frozen


def replay_spy(*, variants=("opening-price", "following-open"), include_anchor=True):
    parent = run_root("backtests") / PARENT
    state, frozen = freeze_spy_inputs(parent)
    plan = pd.read_csv(parent / "window-plan.csv")
    if include_anchor:
        sessions = pd.read_csv(parent / "inputs/sessions.csv").set_index("session")["index"]
        tradebook = run_root("backtests") / "2026-12-10_us-spy-ema50-tradebook" / "inputs/frozen-replay.json"
        original = json.loads(tradebook.read_bytes())
        plan = pd.concat([plan, pd.DataFrame([{"window_id": 0, "mark_index": sessions[original["start"]] - 1,
                                               "end_index": sessions[original["end"]], "years": 10,
                                               "start_date": original["start"], "end_date": original["end"]}])],
                         ignore_index=True)
    paths = {key: frozen / name for key, name in AUXILIARY.items()}
    bars = parent / "inputs/bars.dat"
    bar_manifest = json.loads((bars.parent / "inputs.json").read_bytes())
    bars_hash = next(section["bars.dat"] for section in bar_manifest.values()
                     if isinstance(section, dict) and "bars.dat" in section)
    _verified(bars, bars_hash)
    options = tomllib.loads((CONFIG_DIR / "backtests/spy_ema50_replay.toml").read_text())["variants"]
    source = NATIVE / "spy_replay.cpp"
    requested = {name: options[name] for name in dict.fromkeys(variants)}
    etf = run_root("backtests") / "2026-12-10_us-spy-qqq-winner-rotation" / "inputs/etf.csv"
    config = {"variants": requested, "anchor": include_anchor, "frozen_inputs": frozen.name,
              "bars_sha256": bars_hash, "engine_source_sha256": sha256(source), "window_plan_sha256": sha256(parent / "window-plan.csv")}
    if any("rotation" in variant for variant in requested.values()):
        config["etf_sha256"] = sha256(etf)
    folder = run_root("backtests") / f"spy-ema50-replay-{stable_hash(config)[:14]}"
    from filelock import FileLock

    folder.mkdir(exist_ok=True, parents=True)
    work = workflow_root("work", "spy-replay")
    work.mkdir(exist_ok=True, parents=True)
    with FileLock(str(folder / ".run.lock")), TemporaryDirectory(dir=work) as temp:
        work = Path(temp)
        binary = work / "spy-replay"
        engine = build_engine(source, binary)
        results = []
        files = {}
        checkpoints = []
        for name, variant in requested.items():
            ledger = folder / "ledgers" / name
            ledger.parent.mkdir(parents=True, exist_ok=True)
            rotation = variant.get("rotation")
            etf_arg = etf if rotation else "-"
            temporary_ledger = work / name
            request = "\n".join(encode_trial(
                row, state, paths, variant["entry_policy"], profit=variant.get("profit"),
                rotation=rotation, ledger=temporary_ledger if row.window_id == 0 else "-",
                checkpoints=str(row.end_index) if rotation else "-",
            ) for row in plan.itertuples())
            command = [str(binary), str(bars), str(state["symbols"]), str(state["sessions"]),
                       str(paths["calendar_path"]), str(etf_arg)]
            proc = subprocess.run(command, input=request + "\n", text=True, capture_output=True)
            if proc.returncode:
                raise ValueError(proc.stderr.strip())
            output = pd.read_csv(StringIO(proc.stdout), names=CHECKPOINT_FIELDS if rotation else SUMMARY_FIELDS)
            if output.window_id.tolist() != plan.window_id.tolist():
                raise ValueError("Native replay returned a different window list")
            output = plan[["window_id", "years", "start_date", "end_date"]].merge(output, on="window_id", validate="one_to_one")
            output["return_fraction"] = output.ending_nav / 1_000_000 - 1
            output.insert(0, "variant", name)
            (checkpoints if rotation else results).append(output)
            for role in ("nav", "trades", "fills") if include_anchor else ():
                path = ledger.with_name(f"{name}-{role}.csv")
                copy_artifact(temporary_ledger.with_name(f"{name}-{role}.csv"), path)
                files[str(path.relative_to(folder))] = sha256(path)
        for frame_list, relative in (
            (results, "results/windows.csv"), (checkpoints, "results/rotation-windows.csv"),
        ):
            if frame_list:
                atomic_csv(pd.concat(frame_list, ignore_index=True), folder / relative, index=False)
                files[relative] = sha256(folder / relative)
        roles = {"Windows": "results/windows.csv"} if results else {}
        if checkpoints:
            roles["Rotation windows"] = "results/rotation-windows.csv"
        if include_anchor:
            first = next(iter(requested))
            roles.update({label: f"ledgers/{first}-{kind}.csv"
                          for label, kind in (("Daily NAV", "nav"), ("Trades", "trades"), ("Fills", "fills"))})
        atomic_json(folder / "manifest.json", {
            "schema": 1, "workflow": "spy-ema50-native-replay", "workflow_version": 1, "run_id": folder.name,
            "status": "complete", "parent_runs": [parent.name, frozen.name], "config": config,
            "engine": engine, "artifacts": files, "artifact_roles": roles,
            "catalog": {"topic": "Market regimes and SPY EMA50", "title": "SPY EMA50 entry timing"},
        })
    return folder
