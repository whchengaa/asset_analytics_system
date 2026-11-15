"""Replay representative archived captures into a NEW validation directory."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from source_ingestion.config import load_sources
from source_ingestion.legacy_inputs import load_capture
from source_ingestion.manifests import build_manifest, read_manifest
from source_ingestion.markdown import render
from source_ingestion.paths import write_json
from source_ingestion.validation import validate


PAIRS = [
    (
        "tech_investment_2",
        "data/records_2026-11-07T02-55_2026-11-08T03-48.json",
        "data/image_manifest_2026-11-08T03-48.json",
    ),
    ("tech_investment_2", "data/records_2026-11-05_14-14.json", "data/image_manifest_2026-11-05_14-14.json"),
    ("tech_investment_2", "data/capture_2026-11-03T13-21.json", None),
    ("reddit_valueinvesting", "data/valueinvesting_capture.json", "data/image_manifest.json"),
    (
        "reddit_wallstreetbets",
        "data/wallstreetbets_six_month_capture.json",
        "data/wallstreetbets_image_manifest.json",
    ),
    ("reddit_stocks", "data/stocks_incremental_capture.json", None),
    (
        "reddit_securityanalysis",
        "data/securityanalysis_incremental_2026-11-07T02-27_2026-11-08T03-41.json",
        None,
    ),
    ("serenity", "data/browser_incremental_2026-07-11.json", None),
    ("tech_investment", "data/combined_records.json", None),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    home = Path(__file__).resolve().parents[2]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = args.output or home / "output/validation/source_ingestion" / ("replay_" + stamp)
    output.mkdir(parents=True, exist_ok=False)
    sources = load_sources(args.config)
    scans, replays = [], []
    for key in [
        "macro_investment",
        "tech_investment",
        "tech_investment_2",
        "serenity",
        "reddit_valueinvesting",
    ]:
        source = sources[key]
        for path in sorted((source.root / "data").glob("*manifest*")):
            if path.suffix not in {".json", ".tsv"}:
                continue
            try:
                result = {"path": str(path), "assets": len(read_manifest(path, source)), "ok": True}
            except Exception as exc:
                result = {"path": str(path), "ok": False, "error": str(exc)}
            scans.append(result)
    for index, (key, filename, manifest) in enumerate(PAIRS):
        source = sources[key]
        capture = load_capture(source.root / filename, source)
        entries = (
            read_manifest(source.root / manifest, source, capture)
            if manifest
            else build_manifest(capture, source)
        )
        target = output / f"{index}_{key}.md"
        text, stats = render(capture, source, entries, target)
        target.write_text(text, encoding="utf-8")
        checks = validate(capture, source, entries, markdown=target)
        present = all(
            r["text"] in text and (not r["quote"].get("text") or r["quote"]["text"] in text)
            for r in capture["records"]
        )
        replays.append(
            {
                "source": key,
                "input": str(source.root / filename),
                "output": str(target),
                "text_and_quotes_present": present,
                **stats,
                **checks,
            }
        )
    write_json(output / "audit.json", {"manifest_scans": scans, "replays": replays})
    print(output / "audit.json")
    return int(
        any(not row["ok"] for row in scans)
        or any(row["errors"] or not row["text_and_quotes_present"] for row in replays)
    )


if __name__ == "__main__":
    raise SystemExit(main())
