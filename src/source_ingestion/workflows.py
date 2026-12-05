"""Orchestrate explicit stages, keeping the original captures immutable."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .legacy_inputs import read_capture, select_window
from .manifests import build_manifest, read_manifest
from .markdown import render
from .media import download_manifest
from .ocr import run_ocr
from .paths import atomic_write, write_json
from .records import filename_time
from .validation import validate


def prepare(source, input_path, *, manifest=None, cutoff=None, through=None, saved_status_dir=None):
    if not source.supported:
        raise ValueError(
            f"{source.kind} capture/export remains the documented browser/editorial workflow; only shared media/OCR operations are implemented"
        )
    capture = read_capture(input_path, source)
    if saved_status_dir:
        if source.kind != "twitter":
            raise ValueError("Saved status HTML enrichment is only available for Twitter captures")
        from .legacy_html import enrich_saved_html

        capture = enrich_saved_html(capture, saved_status_dir)
    all_records = capture
    capture = select_window(capture, cutoff=cutoff, through=through)
    entries = read_manifest(manifest, source, all_records) if manifest else build_manifest(capture, source)
    if manifest and capture.get("filtered_records"):
        selected = {r["id"] for r in capture["records"]}
        filtered = {r["id"] for r in capture["filtered_records"]} - selected
        entries = [e for e in entries if e["post_id"] not in filtered]
    return capture, entries


def export_path(capture, source, explicit=None):
    if explicit:
        return Path(explicit).resolve()
    if not capture.get("cutoff") or not capture.get("through"):
        raise ValueError(
            "Legacy capture has no complete fetch window: supply --cutoff and --through, or --output for an explicitly named historical replay"
        )
    start = filename_time(capture["cutoff"], source.timezone)
    end = filename_time(capture["through"], source.timezone)
    return source.root / f"{source.prefix}_{start}_{end}.md"


def export(source, capture, entries, output, *, ocr=None):
    preflight = validate(capture, source, entries, ocr=ocr)
    if preflight["errors"]:
        raise ValueError("Export validation failed: " + "; ".join(preflight["errors"]))
    text, stats = render(capture, source, entries, output, ocr, validation=preflight)
    atomic_write(output, text)
    result = validate(capture, source, entries, markdown=output, ocr=ocr)
    return {"markdown": str(output), **stats, **result}


def process(
    source,
    input_path,
    *,
    output=None,
    work_dir=None,
    manifest=None,
    download=False,
    ocr=False,
    cutoff=None,
    through=None,
    saved_status_dir=None,
):
    capture, entries = prepare(
        source,
        input_path,
        manifest=manifest,
        cutoff=cutoff,
        through=through,
        saved_status_dir=saved_status_dir,
    )
    output = export_path(capture, source, output)
    if output.exists():
        raise FileExistsError(f"Export already exists: {output}; use a new --output")
    work = (
        Path(work_dir)
        if work_dir
        else source.root / "data" / ("process_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    )
    work.mkdir(parents=True, exist_ok=False)
    write_json(work / "capture.json", capture)
    write_json(work / "manifest.json", {"schema_version": 1, "assets": entries})
    if download:
        result = download_manifest(entries, source.root, output=work / "downloads.json", **source.download)
        entries = result["assets"]
    recognized = (
        run_ocr(entries, source.root, work / "ocr.json", languages=source.options.get("ocr_languages", []))
        if ocr
        else None
    )
    result = export(source, capture, entries, output, ocr=recognized)
    result["work_dir"] = str(work)
    write_json(work / "validation.json", result)
    return result
