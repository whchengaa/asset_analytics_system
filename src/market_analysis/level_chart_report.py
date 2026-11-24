"""Replay a saved level screen into annotated PNGs and a grouped landscape PDF."""
from collections import defaultdict
import csv
from dataclasses import replace
import hashlib
import io
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .assets import sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .charts import chart_page_plan, pack_chart_pages, plotting
from .level_screen import SYMBOL, render_level_chart
from .levels import LevelSettings
from .paths import project_output
from .storage import copy_artifact
from .utils import atomic_json

CHARTS_PER_PAGE = 4


def _verified_rows(run_dir, manifest, name):
    content = (run_dir / name).read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest["output_sha256"].get(name):
        raise ValueError(f"{name} does not match the saved screen checksum")
    return list(csv.DictReader(io.StringIO(content.decode("utf-8"), newline="")))


def _load_matches(run_dir, manifest):
    matches = _verified_rows(run_dir, manifest, "matches.csv")
    if not matches or len(matches) != manifest["returned"]:
        raise ValueError("The saved screen must contain at least one match and a consistent match count")
    symbols = {row["symbol"] for row in matches}
    if len(symbols) != len(matches) or any(not SYMBOL.fullmatch(symbol) for symbol in symbols):
        raise ValueError("The saved screen has duplicate or invalid ticker symbols")
    levels = defaultdict(list)
    evidence_file = manifest.get("evidence_file", "levels.csv")
    if evidence_file not in {"levels.csv", "zones.csv"}:
        raise ValueError("Unknown evidence file in the saved screen")
    zone_mode = evidence_file == "zones.csv"
    for level in _verified_rows(run_dir, manifest, evidence_file):
        symbol = level["symbol"]
        if level["matches"] != "True" or symbol not in symbols:
            continue
        numeric = ("price", "distance_pct", "lower", "upper") if zone_mode else ("price", "distance_pct")
        for field in numeric:
            level[field] = float(level[field])
            if not math.isfinite(level[field]):
                raise ValueError(f"Invalid level {field} for {symbol}")
        level["matches"] = True
        if zone_mode:
            level["touch_count"] = int(level["touch_count"])
            level["touches"] = json.loads(level["touches"])
            if not 0 < level["lower"] <= level["upper"] or len(level["touches"]) != level["touch_count"]:
                raise ValueError(f"Invalid zone bounds or touch count for {symbol}")
        levels[symbol].append(level)
    for row in matches:
        row["latest_close"] = float(row["latest_close"])
        if not levels[row["symbol"]] or len(levels[row["symbol"]]) != int(row["matching_levels"]):
            raise ValueError(f"The number of levels differs from matches.csv for {row['symbol']}")
    return matches, levels


def chart_saved_level_screen(run_dir, destination, config):
    """Use the saved prices, match list and level prices at the original cutoff."""
    run_dir = Path(run_dir).resolve()
    destination = project_output(destination)
    if destination.suffix.lower() != ".pdf":
        raise ValueError("The output must have a .pdf extension")
    charts_dir = project_output(run_dir / "chart_reports" / destination.stem)
    if destination.exists() or charts_dir.exists():
        raise FileExistsError("A report already exists at this output name; choose a new --output name")
    manifest_path = run_dir / "run.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    settings = LevelSettings.from_config(manifest["settings"])
    matches, levels = _load_matches(run_dir, manifest)
    config = replace(config, as_of=manifest["as_of"], price_basis=manifest["price_basis"],
                     close_delay_minutes=manifest["close_delay_minutes"],
                     cache_format=manifest.get("cache_format", config.cache_format), data_mode="cache_only")
    now = utc_timestamp(config.as_of)
    clock = MarketClock(now, "2000-01-01", config.close_delay_minutes)
    store = CacheStore(config)

    charts_dir.parent.mkdir(parents=True, exist_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    plotting()
    from matplotlib.backends.backend_pdf import PdfPages

    with TemporaryDirectory(dir=charts_dir.parent, prefix=".chart-report-") as temporary:
        working = Path(temporary)
        staging = working / "charts"
        pages, assembled = working / "vector-charts.pdf", working / "landscape.pdf"
        charts = []
        with PdfPages(pages, metadata={"Title": "Watchlist support and resistance"}) as pdf:
            for row in matches:
                instrument = render_level_chart(staging, store, clock, row, levels[row["symbol"]], settings, pdf=pdf)
                charts.append((instrument, "daily"))
        plan = chart_page_plan(charts, CHARTS_PER_PAGE, first_page=1)
        pack_chart_pages(pages, assembled, 0, charts, CHARTS_PER_PAGE, plan)
        report = {
            "saved_run_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "evidence_file": manifest.get("evidence_file", "levels.csv"),
            "levels_sha256": manifest["output_sha256"][manifest.get("evidence_file", "levels.csv")],
            "pdf": str(destination), "pdf_sha256": sha256(assembled), "as_of": now.isoformat(),
            "chart_count": len(charts), "matching_levels": sum(map(len, levels.values())),
            "images": {path.name: sha256(path) for path in sorted(staging.glob("*.png"))},
            "pages": [{"page": entry["page"], "category": entry["category"],
                       "charts": [item.symbol for item, _ in entry["charts"]]} for entry in plan],
        }
        atomic_json(staging / "manifest.json", report)
        os.rename(staging, charts_dir)
        copy_artifact(assembled, destination)
    return {"pdf": str(destination), "charts": str(charts_dir), "tickers": len(charts),
            "levels": report["matching_levels"], "pages": len(plan)}
