"""Offline metric, screening, and research commands."""
from collections import Counter
from dataclasses import asdict, replace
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
from .metrics import BASE_METRICS, FUNDAMENTAL_METRICS, MARKET_CAP_USD, METRIC_VERSION, metric_definition
from .paths import CONFIG_DIR, PROJECT_DIR, output_reference, project_output, run_root, run_workflow, workflow_job
from .screen_rules import load_screen, screen_results
from .storage import atomic_csv
from .utils import atomic_json
from .workflows import load_config, load_rows

SCREEN_DIR = CONFIG_DIR / "screens"
WATCHLIST_PROFILE = "futu_ai_watchlist"
UNIVERSE_PROFILE = "us_hk"


def add_commands(commands):
    for name, actions in (
        ("metrics", ("list", "build", "refresh", "status", "audit")),
        ("screen", ("validate", "run", "explain", "chart")),
    ):
        parser = commands.add_parser(name)
        parser.add_argument("action", choices=actions)
        if name == "metrics":
            profile_default, profile_help = UNIVERSE_PROFILE, f"default: {UNIVERSE_PROFILE}"
        else:
            profile_default = None
            profile_help = f"default: {WATCHLIST_PROFILE} for levels and charting, otherwise {UNIVERSE_PROFILE}"
        parser.add_argument("--profile", default=profile_default,
                            help=f"Profile name from --profiles ({profile_help})")
        parser.add_argument("--profiles", type=Path, default=CONFIG_DIR / "research_profiles.toml")
        parser.add_argument("--as-of", help="Timezone-aware session cutoff")
        if name == "metrics":
            parser.add_argument("--metric", action="append", default=[])
        else:
            parser.add_argument("--name", help="Name under config/screens, or a TOML path")
            parser.add_argument("--symbol")
            parser.add_argument("--allow-stale", action="store_true")
            selection = parser.add_mutually_exclusive_group()
            selection.add_argument("--symbols", nargs="+", help="Tickers for a price-history screen")
            selection.add_argument("--watchlist", type=Path, help="Ticker list for a price-history screen")
            parser.add_argument("--setup-sessions", type=int, help="Override the [candle_reversal] setup window")
            parser.add_argument("--charts", type=int, default=0, help="Chart the first N [levels] matches")
            parser.add_argument("--run-dir", type=Path, help="Saved screen run or trader batch")
            parser.add_argument("--output", type=Path, help="Landscape PDF path for screen chart")
            parser.add_argument("--universe-snapshot", type=Path, help="Dated listing selection for a trader or Stage 2 screen")
            parser.add_argument("--supplemental-quotes", type=Path, help="Dated TradingView supplement for Luk or Stage 2")
            parser.add_argument("--price-revision-policy", choices=("verified_by_cutoff", "reconstruct"),
                                help="Historical trader runs default to verified_by_cutoff")
            parser.add_argument("--trader-method", choices=("brandt", "oneil", "ryan"),
                                help="Method to chart from a saved trader batch")
            parser.add_argument("--rs-ratings", type=Path,
                                help="Official IBD ratings CSV with symbol, session and rs_rating for a [stage2] screen")
    parser = commands.add_parser("research", help="Run a watchlist report or a universe screening workflow")
    parser.add_argument("profile", help="Profile name from --profiles")
    parser.add_argument("--profiles", type=Path, default=CONFIG_DIR / "research_profiles.toml")
    parser.add_argument("--download", action="store_true", help="Run the corresponding price update explicitly")
    parser.add_argument("--as-of", help="Timezone-aware cutoff for cached data")
    parser.add_argument("--screen", action="append", default=[], help="Run a saved screen after building metrics")
    parser.add_argument("--universe-snapshot", type=Path, help="Dated listing selection for trader screens")
    parser.add_argument("--price-revision-policy", choices=("verified_by_cutoff", "reconstruct"))


def _project_path(value):
    return project_output(PROJECT_DIR / value)


def _profile(args):
    with args.profiles.open("rb") as stream:
        data = tomllib.load(stream)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.profile) or args.profile not in data:
        raise ValueError(f"Unknown research profile {args.profile!r}; choose from {', '.join(data)}")
    profile = data[args.profile]
    unknown = set(profile) - {"watchlist", "registry", "report_config", "universe_config", "feature_cache_scope",
                              "metric_workers", "batch_size", "chart_workers", "active_screens", "metrics"}
    if unknown:
        raise ValueError(f"Unknown profile settings: {sorted(unknown)}")
    scope = profile.get("feature_cache_scope", args.profile)
    if not isinstance(scope, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", scope):
        raise ValueError(f"Invalid feature cache scope: {scope!r}")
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
        _targets(profile, cache.prices), metrics - {MARKET_CAP_USD, *FUNDAMENTAL_METRICS},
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
    if set(screen.metrics) & FUNDAMENTAL_METRICS.keys():
        from .fundamentals.research import ResearchFacts

        cutoff = utc_timestamp(config.as_of)
        facts = ResearchFacts(config.cache_dir, screen.metrics, cutoff, frame.index)
        frame = facts.join(frame.copy(), cutoff)
        manifest = {**manifest, "fundamentals_commits": facts.pinned, "fundamentals_as_of": cutoff.isoformat()}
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
        if name in FUNDAMENTAL_METRICS:
            reason = frame[name + ".status"].replace({"fresh": "available"})
            if allow_stale:
                reason = reason.replace({"stale": "available"})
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
    folder = run_root("screens", PROJECT_DIR) / (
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



def _render_book(args, manifest, destination, config):
    from .level_chart_report import chart_saved_level_screen

    saved = manifest.get("screen", {})
    if "trader" in saved or "screen_runs" in manifest:
        from .reports.trader_chart_book import chart_trader_book

        method = saved.get("trader", {}).get("method") or args.trader_method
        if not method:
            raise ValueError("--trader-method is required when charting a trader batch")
        result = chart_trader_book(args.run_dir, method, destination, config)
    elif isinstance(manifest.get("profile"), dict) and "long_pullback" in manifest["profile"]:
        from .reports.us_martin_luk_book import build

        build(args.run_dir, destination)
        result = {"charts": manifest.get("outcomes", {}).get("passed", 0)}
    elif "candle_reversal" in saved:
        from .candle_reversal_report import report_candle_reversals

        result = report_candle_reversals(args.run_dir, destination)
    elif "patterns" in manifest.get("screen", {}):
        from .pattern_chart_report import chart_saved_pattern_screen

        result = chart_saved_pattern_screen(args.run_dir, destination, config)
    elif "stage2" in manifest.get("screen", {}):
        from .reports.us_stage2_book import chart_stage2_screen

        result = chart_stage2_screen(args.run_dir, destination, config)
    elif "settings" in manifest:
        result = chart_saved_level_screen(args.run_dir, destination, config)
    else:
        raise ValueError("This screen run has no compatible chart renderer")
    return {"pdf": str(destination), **result}


def _trader_inputs(args, profile, config):
    from .screen_history import listing_snapshot

    policy = args.price_revision_policy or ("verified_by_cutoff" if args.as_of else "reconstruct")
    if args.universe_snapshot:
        cutoff = utc_timestamp(config.as_of) if policy == "verified_by_cutoff" else None
        rows, listing = listing_snapshot(args.universe_snapshot, cutoff=cutoff)
    else:
        if policy == "verified_by_cutoff":
            raise ValueError("Supply --universe-snapshot for strict screening, or select --price-revision-policy reconstruct")
        rows, listing = _profile_selection(profile), None
    return rows, listing, policy


def _managed_book(args, manifest, run_id, config):
    from filelock import FileLock
    from pypdf import PdfReader
    from uuid import uuid4
    from .assets import sha256
    from .publications import publish_file, slug

    run_path = output_reference(args.run_dir.resolve(), "runs", PROJECT_DIR)
    workflow = run_workflow(args.run_dir, "screen-charts", PROJECT_DIR)
    work = workflow_job("work", workflow, run_id, PROJECT_DIR) / "chart-book"
    work.mkdir(parents=True, exist_ok=True)
    with FileLock(str(work / ".render.lock")):
        receipt = work / "rendered.json"
        legacy = workflow_job("work", "screen-charts", run_id, PROJECT_DIR) / "rendered.json"
        source_hash = sha256(args.run_dir / "run.json")
        variant = getattr(args, "trader_method", None)
        previous = receipt if receipt.is_file() else legacy
        saved = json.loads(previous.read_bytes()) if previous.is_file() else {}
        if saved.get("source_sha256") == source_hash and saved.get("trader_method") == variant:
            for member, expected in manifest.get("output_sha256", {}).items():
                name = Path(member)
                if name.is_absolute() or ".." in name.parts or sha256(args.run_dir / name) != expected:
                    raise ValueError(f"Archived screen input changed: {member}")
            result = saved["result"]
            if sha256(result["pdf"]) != saved["pdf_sha256"]:
                raise ValueError("Saved chart book checksum mismatch")
        else:
            dest = work / (uuid4().hex + ".pdf")
            result = _render_book(args, manifest, dest, config)
            atomic_json(receipt, dict(result=result, source_sha256=source_hash, pdf_sha256=sha256(dest),
                                     trader_method=variant))
        session = manifest.get("expected_date") or manifest.get("session") or max(manifest.get("dates", []), default=None)
        date_rule = "declared exchange session"
        if not isinstance(session, str):
            matches = pd.read_csv(args.run_dir / "matches.csv")
            days = matches.get("expected_date", pd.Series(dtype=str)).dropna().unique()
            if len(days) == 1:
                session = str(days[0])
            else:
                if not manifest.get("as_of"):
                    raise ValueError("This run lacks a dated session or cutoff. Use --output for a standalone book.")
                session = utc_timestamp(manifest["as_of"]).tz_convert("Asia/Hong_Kong").date().isoformat()
                date_rule = "multi-market edition at the Hong Kong decision cutoff"
        method_profile = manifest.get("profile")
        profile_name = method_profile.get("name") if isinstance(method_profile, dict) else None
        name = manifest.get("screen", {}).get("name") or profile_name or run_id
        pdf_hash = sha256(result["pdf"])
        name_parts = ["chart-book", pdf_hash, source_hash]
        if variant:
            name_parts.append(slug(variant))
        check = workflow_job("checks", workflow, run_id, PROJECT_DIR) / ("_".join(name_parts) + ".json")
        check.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(check, dict(run_id=run_id, edition=session, trader_method=variant,
                                manifest_sha256=source_hash, pdf_sha256=pdf_hash,
                                pages=len(PdfReader(result["pdf"]).pages)))
        result["published_pdf"] = str(publish_file(result["pdf"], family="screens", title=name,
                            edition=session, run_id=run_id, view=variant or "", revise=True, root=PROJECT_DIR,
                            provenance={"date_rule": date_rule, "manifest_sha256": source_hash,
                                        "run_path": run_path,
                                        "checks_path": check.relative_to(PROJECT_DIR).as_posix()}))
        return result


def run(args):
    if args.command == "metrics" and args.action == "list":
        for name in BASE_METRICS:
            metric = metric_definition(name)
            print(f"{name:<30} {metric.unit:<8} {metric.minimum_bars} bars")
        print("Extra patterns: sma_N, rsi_N, bb_N_K_upper/middle/lower, sma_N_change_L,")
        print("sma_cross_FAST_above_SLOW, close_above_sma_N_COUNT, atr_N, prior_high_N,")
        print("return_N, up_days_N, green_candles_N, volume, volume_ratio_N (prefix daily. or weekly.)")
        print(f"{MARKET_CAP_USD} (current screens only)")
        for name in FUNDAMENTAL_METRICS:
            print(f"{name} (point-in-time dataset)")
        return 0
    if args.command == "screen":
        stage2_inputs = (args.universe_snapshot, args.supplemental_quotes, args.rs_ratings)
        if args.action == "chart":
            if args.run_dir is None:
                raise ValueError("--run-dir is required for screen chart")
            args.profile = args.profile or WATCHLIST_PROFILE
            profile = _profile(args)
            config = load_config(_project_path(profile["report_config"]), data_mode="cache_only")
            run_id = args.run_dir.resolve().name
            manifest = json.loads((args.run_dir / "run.json").read_text())
            if any(stage2_inputs):
                raise ValueError("Stage 2 inputs are taken from the saved screen run when charting")
            if args.setup_sessions is not None:
                raise ValueError("--setup-sessions applies when evaluating a candle reversal screen")
            result = (_render_book(args, manifest, args.output, config) if args.output is not None
                      else _managed_book(args, manifest, run_id, config))
            print(json.dumps(result, indent=2))
            return 0
        if not args.name:
            raise ValueError("--name is required for screen validate, run, and explain")
        if args.run_dir is not None or args.output is not None:
            raise ValueError("--run-dir and --output require screen chart")
        screen = load_screen(_screen_path(args.name))
        if (args.universe_snapshot and not (screen.stage2 or screen.trader or screen.martin_luk)
                or args.rs_ratings and screen.stage2 is None
                or args.supplemental_quotes and not (screen.stage2 or screen.martin_luk)
                or any(stage2_inputs) and args.action == "validate"):
            raise ValueError("The supplied input files are incompatible with this screen or action")
        if screen.martin_luk and args.action == "explain":
            raise ValueError("Run the Martin Luk screen and inspect its saved results.csv for a ticker")
        if args.setup_sessions is not None:
            if screen.candle_reversal is None:
                raise ValueError("--setup-sessions requires a [candle_reversal] screen")
            raw = {**screen.raw["candle_reversal"], "setup_sessions": args.setup_sessions}
            screen = replace(screen, candle_reversal=type(screen.candle_reversal).from_config(raw),
                             raw={**screen.raw, "candle_reversal": raw})
        if args.action == "validate":
            details = {"name": screen.name, "metrics": screen.metrics}
            if screen.levels is not None:
                details["levels"] = asdict(screen.levels)
            if screen.patterns is not None:
                details["patterns"] = asdict(screen.patterns)
            if screen.candle_reversal is not None:
                details["candle_reversal"] = asdict(screen.candle_reversal)
            if screen.stage2 is not None:
                details["stage2"] = asdict(screen.stage2)
            if screen.trader is not None:
                from .trader_screen import TRADER_FIELDS

                fields = TRADER_FIELDS[screen.trader.method] | {"method"}
                details["trader"] = {key: value for key, value in asdict(screen.trader).items() if key in fields}
            if screen.martin_luk is not None:
                details["martin_luk"] = screen.martin_luk
            print(json.dumps(details, indent=2))
            return 0
        if args.action == "explain" and not args.symbol:
            raise ValueError("--symbol is required for screen explain")
        if screen.levels is None and args.charts:
            raise ValueError("--charts requires a [levels] screen; use 'screen chart' for patterns")
        if screen.stage2 is not None and (args.symbols or args.watchlist):
            raise ValueError("The Stage 2 screen ranks relative strength across the full universe. Use 'screen explain' for a ticker.")
        if not any((screen.levels, screen.patterns, screen.candle_reversal)) and (args.symbols or args.watchlist):
            raise ValueError("--symbols and --watchlist require a price-history screen")
        if args.as_of and MARKET_CAP_USD in screen.metrics:
            raise ValueError("Historical screens require point-in-time market caps; this metric is current only.")
        args.profile = args.profile or (WATCHLIST_PROFILE if screen.levels is not None else UNIVERSE_PROFILE)
    profile = _profile(args)
    config = load_config(
        _project_path(profile["report_config"]), data_mode="cache_only", as_of=args.as_of,
    )
    if args.command == "screen" and screen.martin_luk is not None:
        from uuid import uuid4
        from .martin_luk_screen import run_screen

        if not args.universe_snapshot:
            raise ValueError("--universe-snapshot is required for the Martin Luk profile")
        folder = run_root("screens") / f"{utc_timestamp():%Y%m%dT%H%M%SZ}_{screen.name}_{uuid4().hex[:8]}"
        quotes = [args.supplemental_quotes] if args.supplemental_quotes else []
        run_screen(screen.martin_luk, args.universe_snapshot, quotes, args.as_of, folder,
                   profile.get("metric_workers", 2), price_revision_policy=args.price_revision_policy)
        print(folder)
        return 0
    if args.command == "screen" and screen.trader is not None:
        from .trader_screen import run_trader_screens

        if args.allow_stale:
            raise ValueError("Trader screens compare stocks as of one completed session")
        rows, listing, policy = _trader_inputs(args, profile, config)
        run_trader_screens([screen], rows, config, workers=profile.get("metric_workers", 2),
                           listing=listing, price_revision_policy=policy,
                           symbol=args.symbol.strip().upper() if args.action == "explain" else None)
        return 0
    if args.command == "screen" and screen.stage2 is not None:
        from .stage2_screen import listing_snapshot, run_stage2_screen

        if args.allow_stale:
            raise ValueError("Stage 2 requires the latest completed session at the specified cutoff")
        rows, snapshot = (listing_snapshot(args.universe_snapshot) if args.universe_snapshot
                          else (_profile_selection(profile), None))
        run_stage2_screen(screen, rows, config, workers=profile.get("metric_workers", 2), snapshot=snapshot,
                          quote_path=args.supplemental_quotes, rs_path=args.rs_ratings,
                          symbol=args.symbol.strip().upper() if args.action == "explain" else None)
        return 0
    if args.command == "screen" and (screen.patterns is not None or screen.candle_reversal is not None):
        if args.allow_stale:
            raise ValueError("Use fresh inputs for candle reversals or set patterns.max_lag_sessions for pattern screens")
        if args.symbols:
            rows = [{"symbol": ticker} for ticker in args.symbols]
        elif args.watchlist:
            rows = load_level_watchlist(args.watchlist)
        else:
            rows = _profile_selection(profile, load_level_watchlist)
        if screen.candle_reversal is not None:
            from .candle_reversal import run_candle_reversal_screen as run_price_screen
        else:
            from .pattern_screen import run_pattern_screen as run_price_screen
        run_price_screen(screen, rows, config,
                           symbol=args.symbol.strip().upper() if args.action == "explain" else None,
                           workers=profile.get("metric_workers", 2))
        return 0
    if args.command == "screen" and screen.levels is not None:
        symbol = args.symbol.strip().upper() if args.action == "explain" else None
        if args.symbols:
            rows = [{"symbol": ticker} for ticker in args.symbols]
        elif args.watchlist:
            rows = load_level_watchlist(args.watchlist)
        elif symbol is not None and args.profile == WATCHLIST_PROFILE:
            rows = [{"symbol": symbol}]
        else:
            rows = _profile_selection(profile, load_level_watchlist)
        run_level_screen(screen, rows, config, allow_stale=args.allow_stale, symbol=symbol, charts=args.charts,
                         workers=profile.get("metric_workers", 2))
        return 0
    scope = profile.get("feature_cache_scope", args.profile)
    cache = FeatureCache(config, PROJECT_DIR / "data/feature_cache", scope, as_of=config.as_of)
    if args.command == "metrics":
        if set(args.metric) & {MARKET_CAP_USD, *FUNDAMENTAL_METRICS}:
            raise ValueError("Fundamental metrics are joined during screen runs.")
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
    if args.profile == WATCHLIST_PROFILE:
        from .cli import main

        if args.screen:
            raise ValueError(f"Use 'screen run --profile {WATCHLIST_PROFILE}' for watchlist screens")
        command = ["report", "--config", str(_project_path(profile["report_config"])),
                   "--watchlist", str(_project_path(profile["watchlist"])),
                   "--mode", "update" if args.download else "cache_only",
                   "--chart-workers", str(profile.get("chart_workers", 2)), "--cached-valuations"]
        if args.as_of:
            command.extend(["--as-of", args.as_of])
        return main(command)
    screens = [load_screen(_screen_path(name))
               for name in (args.screen or profile.get("active_screens", []))]
    if any(screen.martin_luk for screen in screens):
        raise ValueError("Use 'screen run --name us_martin_luk --universe-snapshot ...' for the Martin Luk profile")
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
    numeric = [screen for screen in screens if screen.rule is not None]
    if numeric or not screens:
        frame, manifest = _build(args, profile, cache, (metric for screen in numeric for metric in screen.metrics))
        print(json.dumps({"metrics": manifest["coverage"], "generation": manifest["generation"]}, indent=2))
    trader_screens = [screen for screen in screens if screen.trader is not None]
    if trader_screens:
        from .trader_screen import run_trader_screens

        rows, listing, policy = _trader_inputs(args, profile, config)
        run_trader_screens(trader_screens, rows, config, workers=profile.get("metric_workers", 2),
                           listing=listing, price_revision_policy=policy)
    for screen in (screen for screen in screens if screen.trader is None):
        if screen.levels is not None:
            run_level_screen(screen, _profile_selection(profile, load_level_watchlist), config,
                             workers=profile.get("metric_workers", 2))
        elif screen.patterns is not None:
            from .pattern_screen import run_pattern_screen

            run_pattern_screen(screen, _profile_selection(profile, load_level_watchlist), config,
                               workers=profile.get("metric_workers", 2))
        elif screen.candle_reversal is not None:
            from .candle_reversal import run_candle_reversal_screen

            run_candle_reversal_screen(screen, _profile_selection(profile, load_level_watchlist), config,
                                       workers=profile.get("metric_workers", 2))
        elif screen.stage2 is not None:
            from .stage2_screen import run_stage2_screen

            run_stage2_screen(screen, _profile_selection(profile), config,
                              workers=profile.get("metric_workers", 2))
        else:
            _export(screen, frame, manifest, False, config)
    if download_result:
        return int(bool(
            download_result["stop_reason"] != "complete" or download_result["pending_backfills"]
            or download_result["remaining_jobs"] or download_result["retry_cooldown_symbols"]
            or download_result.get("asset_audit", {}).get("errors")
        ))
    return 0
