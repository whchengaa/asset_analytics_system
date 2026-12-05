"""Exercise a historical chart renderer with all mutable price aliases withheld."""
import argparse
import csv
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import matplotlib

matplotlib.use("Agg")

from market_analysis.assets import sha256
from market_analysis.config import ReportConfig
from market_analysis.level_chart_report import chart_saved_level_screen
from market_analysis.paths import PROJECT_DIR, find_run
from market_analysis.pattern_chart_report import chart_saved_pattern_screen
from market_analysis.utils import atomic_json


def audit(run_id):
    source = find_run("screens", run_id)
    manifest = json.loads((source / "run.json").read_text())
    pattern = "pattern_version" in manifest
    renderer = chart_saved_pattern_screen if pattern else chart_saved_level_screen
    members = ["run.json", "matches.csv", "results.csv"] if pattern else [
        "run.json", "matches.csv", manifest.get("evidence_file", "levels.csv")]
    work = PROJECT_DIR / "output/work/frozen-prices"
    work.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=work) as staging:
        workdir = Path(staging)
        # An empty cache root has neither current prices nor identity sidecars.
        (workdir / "objects").symlink_to(PROJECT_DIR / "data/objects", target_is_directory=True)
        config = ReportConfig(data_mode="cache_only", cache_dir=workdir / "market_cache")
        run = workdir / "run"
        run.mkdir()
        for name in members:
            shutil.copyfile(source / name, run / name)
        result = renderer(run, workdir / "render.pdf", config)
        with (run / "matches.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        source_prices = []
        for row in rows:
            source_prices.append({"symbol": row["symbol"], "sha256": row["source_sha256"],
                                  "session": row.get("session") or row["latest_date"],
                                  "close": float(row.get("close") or row["latest_close"])})
        assert result["tickers"] == len({row["symbol"] for row in rows})
        report = {"run_id": run_id, "renderer": renderer.__name__, "tickers": result["tickers"],
                  "pages": result["pages"], "price_basis": manifest["price_basis"],
                  "as_of": manifest["as_of"], "live_price_aliases": 0, "live_identity_sidecars": 0,
                  "run_inputs": {name: sha256(source / name) for name in members},
                  "price_objects": source_prices,
                  "command": f".venv/bin/python tests/replay_frozen_screens.py {run_id}"}
    output = PROJECT_DIR / "output/checks/frozen-prices" / run_id / "audit.json"
    atomic_json(output, report)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    print(audit(parser.parse_args().run_id))
