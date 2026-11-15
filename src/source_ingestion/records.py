"""Versioned JSON records; explicit verification and lossless legacy metadata."""

from __future__ import annotations

from datetime import datetime
import re
from zoneinfo import ZoneInfo


SCHEMA_VERSION = 1


def parse_time(value):
    if not value:
        raise ValueError("Missing timestamp; supply a captured timestamp, never infer it from '2h'")
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError(f"Timestamp requires a timezone: {value}")
    return result


def filename_time(value, timezone="UTC"):
    return parse_time(value).astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%dT%H-%M")


def identity(url):
    match = re.search(r"/(?:status|comments)/([A-Za-z0-9_]+)", str(url))
    return match.group(1) if match else ""


def clean_text(value):
    # Numeric lines, whitespace inside tables/code, punctuation and tickers matter.
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def deduplicate(records):
    """Keep a verified variant, preserve every conflicting capture as provenance."""
    result = {}
    for record in records:
        key = record["id"]
        previous = result.get(key)
        if previous is None:
            result[key] = record
            continue
        score = lambda r: (r["verification"]["status"] == "verified", len(r["text"]))
        winner, other = (record, previous) if score(record) > score(previous) else (previous, record)
        winner = dict(winner)
        winner["variants"] = [*winner.get("variants", []), other]
        # Do not invent a combined ordering from contradictory detail-page captures.
        result[key] = winner
    return list(result.values())


def validate_capture(capture):
    errors = []
    if capture.get("schema_version") != SCHEMA_VERSION:
        errors.append("Unsupported capture schema_version")
    if not isinstance(capture.get("records"), list):
        return errors + ["Capture records must be a list"]
    ids = set()
    for row in capture["records"]:
        if not isinstance(row, dict):
            errors.append("Each capture record must be an object")
            continue
        if not isinstance(row.get("text"), str) or not isinstance(row.get("verification"), dict):
            errors.append(f"Record text/verification is invalid: {row.get('id')}")
            continue
        if not row.get("id") or row["id"] in ids:
            errors.append(f"Missing/duplicate post ID: {row.get('id')}")
        ids.add(row.get("id"))
        if not row.get("url"):
            errors.append(f"Missing post URL: {row.get('id')}")
        if row.get("published_at"):
            try:
                parse_time(row["published_at"])
            except ValueError as exc:
                errors.append(str(exc))
        if row.get("verification", {}).get("status") == "verified":
            evidence = row["verification"]
            if not evidence.get("basis"):
                errors.append(f"Verification evidence missing: {row['id']}")
    return errors
