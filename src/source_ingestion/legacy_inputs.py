"""Read historical JSON without rewriting it or contacting any source website."""

from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .records import SCHEMA_VERSION, deduplicate, parse_time, validate_capture
from .evidence import social_record


def load_capture(path, source, *, cutoff=None, through=None):
    return select_window(read_capture(path, source), cutoff=cutoff, through=through)


def read_capture(path, source):
    """Normalize before HTML enrichment, filtering and ordinal manifest resolution."""
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "schema_version" in raw:
        errors = validate_capture(raw)
        if errors:
            raise ValueError("; ".join(errors))
        if raw.get("source_id") != source.id:
            raise ValueError(f"Capture source {raw.get('source_id')} does not match {source.id}")
        capture = {**raw, "records": [social_record(r, source.kind, canonical=True) for r in raw["records"]]}
    else:
        if not source.supported:
            raise ValueError(
                f"{source.kind} article export is a documented browser/editorial workflow, not an implemented adapter"
            )
        metadata = {}
        if isinstance(raw, list):
            rows = raw
        elif isinstance(raw, dict):
            field = next((key for key in ("posts", "records", "new_posts") if key in raw), None)
            if field:
                rows = raw[field]
                metadata = {k: v for k, v in raw.items() if k != field}
            elif all(isinstance(v, dict) for v in raw.values()):
                rows = [{**value, "url": value.get("url", key)} for key, value in raw.items()]
            else:
                raise ValueError("Expected a capture list, URL-keyed map, or posts/records envelope")
        else:
            raise ValueError("Expected JSON list or object")
        if isinstance(rows, dict):
            rows = [{**value, "url": value.get("url", key)} for key, value in rows.items()]
        records = []
        excluded = {s.lower().lstrip("@") for s in source.options.get("exclude_authors", [])}
        exclusions = []
        for index, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                raise ValueError(f"Record {index} is not an object")
            record = social_record(row, source.kind)
            if not record["id"]:
                raise ValueError(f"Record {index} has no stable post ID")
            record["legacy_index"] = index
            if record["author"].lower().lstrip("@/") in excluded:
                exclusions.append(record)
            else:
                records.append(record)
        capture = {
            "schema_version": SCHEMA_VERSION,
            "source_id": source.id,
            "source_url": metadata.get("sourceUrl")
            or metadata.get("source_url")
            or metadata.get("source")
            or source.url,
            "cutoff": metadata.get("exclusiveCutoff")
            or metadata.get("cutoffExclusive")
            or metadata.get("cutoff")
            or metadata.get("cutoff_utc"),
            "through": metadata.get("captureThrough")
            or metadata.get("capture_through_utc")
            or metadata.get("through")
            or metadata.get("extractionDate"),
            "coverage": metadata.get("coverage", "unknown"),
            "coverage_note": metadata.get(
                "coverage_note", "No complete interval coverage evidence supplied."
            ),
            "records": deduplicate(records),
            "excluded_records": exclusions,
            "legacy_metadata": metadata,
            "input_path": str(path.resolve()),
        }
    if source.kind == "twitter":
        expected = re.search(r"/(?:i/)?lists/(\d+)(?:/|$)", urlsplit(source.url).path)
        captured = re.search(r"/(?:i/)?lists/(\d+)(?:/|$)", urlsplit(capture.get("source_url") or "").path)
        if expected and captured and expected[1] != captured[1]:
            raise ValueError("Capture belongs to a different Twitter list; select its own --source")
    if source.kind == "reddit" and source.options.get("subreddit"):

        match = re.search(r"/r/([^/]+)/", capture.get("source_url", ""), re.I)
        if match and match.group(1).lower() != source.options["subreddit"].lower():
            raise ValueError("Capture belongs to a different subreddit; select its own --source")
    return capture


def select_window(capture, *, cutoff=None, through=None):
    stored_start, stored_end = capture.get("cutoff"), capture.get("through")
    if cutoff and stored_start and parse_time(cutoff) < parse_time(stored_start):
        raise ValueError("Requested cutoff precedes the stored capture window")
    if through and stored_end and parse_time(through) > parse_time(stored_end):
        raise ValueError("Requested through exceeds the stored capture window")
    cutoff, through = cutoff or stored_start, through or stored_end
    if cutoff or through:
        lower, upper = parse_time(cutoff) if cutoff else None, parse_time(through) if through else None
        if lower and upper and lower >= upper:
            raise ValueError("Cutoff must be earlier than capture-through")
        kept, excluded = [], []
        for record in capture["records"]:
            # Unknown timestamps cannot be silently included in a bounded run.
            if not record.get("published_at"):
                raise ValueError(
                    f"Cannot filter undated post {record['id']}; enrich from saved HTML or browser first"
                )
            instant = parse_time(record["published_at"])
            (kept if (not lower or instant > lower) and (not upper or instant <= upper) else excluded).append(
                record
            )
        outside = [record["id"] for record in excluded if stored_end and parse_time(record["published_at"]) > parse_time(stored_end)]
        capture = {
            **capture,
            "outside_stored_end": sorted(set(capture.get("outside_stored_end", ())) | set(outside)),
            "records": kept,
            "filtered_records": [*capture.get("filtered_records", []), *excluded],
            "cutoff": cutoff or capture.get("cutoff"),
            "through": through or capture.get("through"),
        }
    return capture
