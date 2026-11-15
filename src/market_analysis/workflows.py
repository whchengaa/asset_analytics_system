"""Shared input/config loading and report construction for scripts and CLI."""
from dataclasses import fields, replace
import json
from pathlib import Path
import tomllib

from .config import ReportConfig
from .engine import MarketReport
from .instruments import load_watchlist, resolve_watchlist, watchlist_rows
from .plans import EntryPlanReport, read_chart_inputs
from .paths import CONFIG_DIR, PROJECT_DIR, project_output


def load_config(path=None, **overrides):
    values = {}
    if path:
        with Path(path).open("rb") as stream:
            values = tomllib.load(stream).get("report", {})
    allowed = {f.name for f in fields(ReportConfig)}
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"Unknown report settings: {sorted(unknown)}")
    values.update({k: v for k, v in overrides.items() if v is not None})
    for key in ("cache_dir", "output_dir"):
        if key in values:
            target = Path(values[key]).expanduser()
            values[key] = project_output(target if target.is_absolute() else PROJECT_DIR / target)
    return ReportConfig(**values)


def load_rows(path=CONFIG_DIR / "watchlist.json"):
    path = Path(path)
    if path.suffix.lower() == ".json":
        return watchlist_rows(json.loads(path.read_text(encoding="utf-8")))
    return read_chart_inputs(source="csv", mode="standard", csv_path=path).watchlist


def create_report(config, *, watchlist=None, chart_mode="standard", provider=None, progress=print):
    path = Path(watchlist or CONFIG_DIR / "watchlist.json")
    if chart_mode == "entry_plan":
        rows = json.loads(path.read_text()) if path.suffix.lower() == ".json" else None
        inputs = read_chart_inputs(
            source="inline" if rows is not None else "csv", mode=chart_mode, inline_rows=rows, csv_path=path
        )
        config = replace(config, price_basis=inputs.price_basis, as_of=inputs.as_of or config.as_of)
        instruments = resolve_watchlist(inputs.watchlist, config, provider=provider, progress=progress)
        return EntryPlanReport(config, instruments, inputs.plans, provider=provider, progress=progress)
    # Full-metadata legacy CSVs still work and require no metadata request.
    if path.suffix.lower() == ".csv":
        import csv

        with path.open(newline="") as stream:
            columns = set(next(csv.reader(stream)))
        if {"name", "market", "currency", "asset_type"} <= columns:
            instruments = load_watchlist(path)
            return MarketReport(config, instruments, provider=provider, progress=progress)
    rows = load_rows(path)
    instruments = resolve_watchlist(rows, config, provider=provider, progress=progress)
    return MarketReport(config, instruments, provider=provider, progress=progress)
