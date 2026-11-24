"""Offline metric and screening commands and the weekday/weekend profiles."""
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import re
import tomllib

import pandas as pd

from .calendars import utc_timestamp
from .constants import MARKETS
from .feature_cache import FeatureCache, Target
from .ingestion import cached_instrument
from .level_screen import load_level_watchlist, run_level_screen
from .market_caps import market_cap_frame
from .metrics import BASE_METRICS, MARKET_CAP_USD, METRIC_VERSION, metric_definition
from .paths import CONFIG_DIR, PROJECT_DIR, project_output
from .screen_rules import load_screen, screen_results
from .storage import atomic_csv
from .utils import atomic_json
from .workflows import load_config, load_rows

SCREEN_DIR = CONFIG_DIR / "screens"


def add_commands(commands):
    for name, actions in (
        ("metrics", ("list", "build", "refresh", "status", "audit")),
        ("screen", ("validate", "run", "explain", "chart")),
    ):
        parser = commands.add_parser(name)
        parser.add_argument("action", choices=actions)
        parser.add_argument("--profile", default="weekend" if name == "metrics" else None,
                            help="Profile name from --profiles (default: weekday for levels, otherwise weekend)")
        parser.add_argument("--profiles", type=Path, default=CONFIG_DIR / "research_profiles.toml")
        parser.add_argument("--as-of", help="Timezone-aware session cutoff")
        if name == "metrics":
            parser.add_argument("--metric", action="append", default=[])
        else:
            parser.add_argument("--name", help="Name under config/screens, or a TOML path")
            parser.add_argument("--symbol")
            parser.add_argument("--allow-stale", action="store_true")
            selection = parser.add_mutually_exclusive_group()
            selection.add_argument("--symbols", nargs="+", help="Tickers to screen with a [levels] screen")
            selection.add_argument("--watchlist", type=Path, help="JSON or CSV ticker list for a [levels] screen")
            parser.add_argument("--charts", type=int, default=0, help="Chart the first N [levels] matches")
            parser.add_argument("--run-dir", type=Path, help="Saved [levels] screen run for screen chart")
            parser.add_argument("--output", type=Path, help="Landscape PDF path for screen chart")
    parser = commands.add_parser("research", help="Run a weekday report or weekend price and screening workflow")
    parser.add_argument("profile", help="Profile name from --profiles")
    parser.add_argument("--profiles", type=Path, default=CONFIG_DIR / "research_profiles.toml")
    parser.add_argument("--download", action="store_true", help="Run the corresponding price update explicitly")
    parser.add_argument("--as-of", help="Timezone-aware cutoff for cached data")
    parser.add_argument("--screen", action="append", default=[], help="Run a saved screen after building metrics")


def _project_path(value):
    return project_output(PROJECT_DIR / value)


def _profile(args):
    with args.profiles.open("rb") as stream:
        data = tomllib.load(stream)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.profile) or args.profile not in data:
        raise ValueError(f"Unknown research profile {args.profile!r}; choose from {', '.join(data)}")
    profile = data[args.profile]
    unknown = set(profile) - {"watchlist", "registry", "report_config", "universe_config",
                              "metric_workers", "batch_size", "chart_workers", "active_screens", "metrics"}
    if unknown:
        raise ValueError(f"Unknown profile settings: {sorted(unknown)}")
    return profile


def _screen_path(name):
    if re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        return SCREEN_DIR / f"{name}.toml"
    return Path(name)


def _profile_selection(profile, loader=load_rows):
    if "watchlist" in profile:
        return loader(_project_path(profile["watchlist"]))
    path = _project_path(profile["registry"])
    if not path.exists():
        raise ValueError(f"No saved universe at {path}; run the configured universe update first")
    records = json.loads(path.read_text())["records"]
    return [dict(row, symbol=symbol) for symbol, row in records.items() if row.get("selected")]


def _targets(profile, cache):
    targets = []
    for row in _profile_selection(profile):
        symbol = row["symbol"]
        if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^=\-]*", symbol):
            raise ValueError(f"Invalid symbol in saved universe: {symbol!r}")
        market, asset_type = row.get("market"), row.get("asset_type")
        if not market or not asset_type:
            try:
                item = cached_instrument(symbol, cache)
            except (ValueError, OSError, KeyError, TypeError):
                item = None
            if item:
                market = market or item.market
                asset_type = asset_type or item.asset_type
        if market not in MARKETS:
            market = "unresolved"
        category = row.get("category") or ", ".join(row.get("groups", []))
        kind = asset_type or "unresolved"
        targets.append(Target(symbol, market, "stock" if kind == "equity" else kind, category))
    return targets


def _build(args, profile, cache, requested):
    metrics = set(requested) | set(profile.get("metrics", []))
    for name in profile.get("active_screens", []):
        metrics.update(load_screen(_screen_path(name)).metrics)
    # Refresh only pinned/active metrics unless an experimental column is requested again.
    return cache.build(
        _targets(profile, cache.prices), metrics - {MARKET_CAP_USD},
        workers=profile.get("metric_workers", 2), batch_size=profile.get("batch_size", 128),
        progress=lambda message: print(message, flush=True),
    )


def _export(screen, frame, manifest, allow_stale, config, *, symbol=None):
    if symbol is not None:
        if symbol not in frame.index:
            raise ValueError(f"{symbol} is outside the configured universe")
        frame = frame.loc[[symbol]]
    if MARKET_CAP_USD in screen.metrics:
        frame = frame.join(market_cap_frame(frame.index, config))
    frame, matches, conditions = screen_results(screen, frame, allow_stale=allow_stale)
    for name in screen.metrics:
        if name == MARKET_CAP_USD:
            reason = frame["fundamental.reason"].where(
                frame[name].isna() | (~frame["fundamental.status"].eq("fresh") & (not allow_stale)),
                "available",
            )
            frame[name + ".availability"] = reason
            matches[name + ".availability"] = reason.reindex(matches.index)
            continue
        definition = metric_definition(name)
        timeframe = definition.timeframe
        reason = pd.Series("available", index=frame.index, dtype="string")
        reason = reason.mask(frame[name].isna(), "missing_input")
        reason = reason.mask(frame[f"{timeframe}.usable_bars"].lt(definition.minimum_bars),
                             "insufficient_history")
        status = frame[f"{timeframe}.status"]
        reason = reason.mask(status.isin({"missing", "failed"}), status)
        if not allow_stale:
            reason = reason.mask(status.eq("stale"), "stale")
        frame[name + ".availability"] = reason
        matches[name + ".availability"] = reason.reindex(matches.index)
    if symbol is not None:
        if frame.empty:
            raise ValueError(f"{symbol} is outside this screen's market or asset-type selection")
        print(frame.loc[symbol].to_string())
        for rule, left, right, status in conditions:
            rhs = right.loc[symbol] if isinstance(right, pd.Series) else right
            print(f"{json.dumps(rule)} -> {status.loc[symbol]} (left={left.loc[symbol]}, right={rhs})")
        return
    folder = PROJECT_DIR / "output/research/screens" / (
        utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ") + "_" + re.sub(r"[^a-zA-Z0-9_-]", "_", screen.name)
    )
    atomic_csv(frame.reset_index(), folder / "results.csv", index=False)
    atomic_csv(matches.reset_index(), folder / "matches.csv", index=False)
    atomic_json(folder / "watchlist.json", [
        {"symbol": symbol, "category": row["category"], "enabled": True}
        for symbol, row in matches.iterrows()
    ])
    payload = {
        "screen": screen.raw, "snapshot": manifest, "allow_stale": allow_stale,
        "results": dict(Counter(frame.result)), "returned": len(matches),
        "rules": {f"rule_{i}": rule for i, (rule, _, _, _) in enumerate(conditions, 1)},
    }
    atomic_json(folder / "run.json", payload)
    print(json.dumps({"output": str(folder), **payload["results"], "returned": len(matches)}, indent=2))


def run(args):
    if args.command == "metrics" and args.action == "list":
        for name in BASE_METRICS:
            metric = metric_definition(name)
            print(f"{name:<30} {metric.unit:<8} {metric.minimum_bars} bars")
        print("Extra patterns: sma_N, rsi_N, bb_N_K_upper/middle/lower, sma_N_change_L,")
        print("sma_cross_FAST_above_SLOW, close_above_sma_N_COUNT, atr_N, prior_high_N,")
        print("return_N, up_days_N, green_candles_N, volume, volume_ratio_N (prefix daily. or weekly.)")
        print(f"{MARKET_CAP_USD} (current screens only)")
        return 0
    if args.command == "screen":
        if args.action == "chart":
            from .level_chart_report import chart_saved_level_screen

            if args.run_dir is None:
                raise ValueError("--run-dir is required for screen chart")
            args.profile = args.profile or "weekday"
            profile = _profile(args)
            config = load_config(_project_path(profile["report_config"]), data_mode="cache_only")
            destination = (args.output or PROJECT_DIR / "output/pdf" / f"{args.run_dir.resolve().name}_charts.pdf")
            print(json.dumps(chart_saved_level_screen(args.run_dir, destination, config), indent=2))
            return 0
        if not args.name:
            raise ValueError("--name is required for screen validate, run, and explain")
        if args.run_dir is not None or args.output is not None:
            raise ValueError("--run-dir and --output require screen chart")
        screen = load_screen(_screen_path(args.name))
        if args.action == "validate":
            details = {"name": screen.name, "metrics": screen.metrics}
            if screen.levels is not None:
                details["levels"] = asdict(screen.levels)
            print(json.dumps(details, indent=2))
            return 0
        if args.action == "explain" and not args.symbol:
            raise ValueError("--symbol is required for screen explain")
        if screen.levels is None and (args.symbols or args.watchlist or args.charts):
            raise ValueError("--symbols, --watchlist and --charts require a [levels] screen")
        if args.as_of and MARKET_CAP_USD in screen.metrics:
            raise ValueError("Historical screens require point-in-time market caps; this metric is current only.")
        args.profile = args.profile or ("weekday" if screen.levels is not None else "weekend")
    profile = _profile(args)
    config = load_config(
        _project_path(profile["report_config"]), data_mode="cache_only", as_of=args.as_of,
    )
    if args.command == "screen" and screen.levels is not None:
        symbol = args.symbol.strip().upper() if args.action == "explain" else None
        if args.symbols:
            rows = [{"symbol": ticker} for ticker in args.symbols]
        elif args.watchlist:
            rows = load_level_watchlist(args.watchlist)
        elif symbol is not None and args.profile == "weekday":
            rows = [{"symbol": symbol}]
        else:
            rows = _profile_selection(profile, load_level_watchlist)
        run_level_screen(screen, rows, config, allow_stale=args.allow_stale, symbol=symbol, charts=args.charts,
                         workers=profile.get("metric_workers", 2))
        return 0
    cache = FeatureCache(config, PROJECT_DIR / "data/feature_cache", args.profile, as_of=config.as_of)
    if args.command == "metrics":
        if MARKET_CAP_USD in args.metric:
            raise ValueError(f"{MARKET_CAP_USD} is joined during current screen runs.")
        if args.action in {"build", "refresh"}:
            _, manifest = _build(args, profile, cache, args.metric)
        else:
            _, manifest = cache.load()
        if manifest is None:
            print("No metrics snapshot for this profile")
            return 1
        print(json.dumps(manifest, indent=2))
        if args.action == "audit":
            return int(manifest["metric_version"] != METRIC_VERSION)
        return 0
    if args.command == "screen":
        frame, manifest = _build(args, profile, cache, screen.metrics)
        _export(screen, frame, manifest, args.allow_stale, config,
                symbol=args.symbol.upper() if args.action == "explain" else None)
        return 0
    if args.download and args.as_of:
        raise ValueError("--download requires a current run")
    if args.profile == "weekday":
        from .cli import main

        if args.screen:
            raise ValueError("Use 'screen run --profile weekday' for watchlist screens")
        command = ["report", "--config", str(_project_path(profile["report_config"])),
                   "--watchlist", str(_project_path(profile["watchlist"])),
                   "--mode", "update" if args.download else "cache_only",
                   "--chart-workers", str(profile.get("chart_workers", 2)), "--cached-valuations"]
        if args.as_of:
            command.extend(["--as-of", args.as_of])
        return main(command)
    screens = [load_screen(_screen_path(name))
               for name in (args.screen or profile.get("active_screens", []))]
    if args.as_of and any(MARKET_CAP_USD in screen.metrics for screen in screens):
        raise ValueError("Historical screens require point-in-time market caps; this metric is current only.")
    download_result = None
    if args.download:
        from .ingestion import run_ingestion
        from .universe_config import load_universe_config

        settings = load_universe_config(_project_path(profile["universe_config"]))
        download_result = run_ingestion(
            settings, "update", budget_per_batch=True, fill_missing_history=True,
        )
        print(json.dumps({k: download_result.get(k) for k in ("summary", "stop_reason", "stop_detail")}))
    frame, manifest = _build(args, profile, cache, (m for s in screens for m in s.metrics))
    for screen in screens:
        if screen.levels is not None:
            run_level_screen(screen, _profile_selection(profile, load_level_watchlist), config,
                             workers=profile.get("metric_workers", 2))
        else:
            _export(screen, frame, manifest, False, config)
    print(json.dumps({"metrics": manifest["coverage"], "generation": manifest["generation"]}, indent=2))
    if download_result:
        return int(bool(
            download_result["stop_reason"] != "complete" or download_result["pending_backfills"]
            or download_result["remaining_jobs"] or download_result["retry_cooldown_symbols"]
            or download_result.get("asset_audit", {}).get("errors")
        ))
    return 0
