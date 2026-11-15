"""Capture, media, Markdown and source-specific incremental-window checks."""

from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import unquote

from .media import inspect_file
from .manifests import build_manifest
from .paths import within
from .records import parse_time, validate_capture


def image_targets(markdown):
    return [
        unquote(a or b)
        for a, b in re.findall(
            r"!\[[^\]]*\]\((?:<([^>]+)>|([^\s)]+))(?:\s+\"[^\"]*\")?\)", outside_fences(markdown)
        )
    ]


def outside_fences(markdown):
    """Ignore headings/links/timestamps quoted inside source text fences."""
    output, marker = [], None
    for line in markdown.splitlines():
        match = re.match(r"^(`{3,}|~{3,})", line)
        if marker:
            if re.fullmatch(re.escape(marker[0]) + "{" + str(len(marker)) + r",}\s*", line):
                marker = None
        elif match:
            marker = match.group(1)
        else:
            output.append(line)
    return "\n".join(output)


def validate(capture, source, entries, *, markdown=None, ocr=None):
    errors = validate_capture(capture)
    warnings = []
    ids = {r["id"] for r in capture["records"]}
    missing, expected, seen = [], [], set()
    for entry in entries:
        if not entry.get("post_id") or entry["post_id"] not in ids:
            errors.append(f"Manifest entry has no matching post: {entry['path']}")
        key = (entry.get("post_id"), entry["asset_id"])
        if key in seen:
            errors.append(f"Duplicate source asset for a post: {entry['path']}")
        seen.add(key)
        path = within(source.root, entry["path"])
        if not path.is_file():
            missing.append(entry["path"])
            continue
        try:
            info = inspect_file(path)
            if entry.get("sha256") and info["sha256"] != entry["sha256"]:
                errors.append(f"Image checksum mismatch: {entry['path']}")
            expected.append(path.resolve())
        except (OSError, ValueError) as exc:
            errors.append(f"Invalid media {entry['path']}: {exc}")
    # A valid-looking export must not silently lose media observed in its input.
    for observed in build_manifest(capture, source):
        if not any(
            entry["post_id"] == observed["post_id"]
            and (entry["asset_id"] == observed["asset_id"] or entry["path"] == observed["path"])
            for entry in entries
        ):
            errors.append(
                f"Captured media absent from manifest: post {observed['post_id']}, asset {observed['asset_id']}"
            )
    unresolved = [r["id"] for r in capture["records"] if r["verification"]["status"] != "verified"]
    undated = [r["id"] for r in capture["records"] if not r.get("published_at")]
    if unresolved:
        warnings.append(f"{len(unresolved)} posts lack full detail verification")
    unresolved_quotes = [
        r["id"]
        for r in capture["records"]
        if (r.get("quote", {}).get("text") or r.get("quote", {}).get("url"))
        and r.get("quote", {}).get("verification", {}).get("status") != "verified"
    ]
    if unresolved_quotes:
        warnings.append(f"{len(unresolved_quotes)} quoted/crossposted texts lack detail verification")
    if undated:
        warnings.append(f"{len(undated)} posts have unresolved publication timestamps")
    if missing:
        warnings.append(f"{len(missing)} media files remain unavailable")
    if capture.get("coverage") != "complete":
        warnings.append("Complete capture-window coverage is not established")
    if ocr:
        pending_ocr = []
        for entry in entries:
            value = ocr.get("images", ocr).get(entry["path"], {})
            if isinstance(value, str) or (
                value
                and (
                    value.get("status") in {"failed", "missing"}
                    or (
                        value.get("text")
                        and not (value.get("reviewed") is True and value.get("publication_text"))
                    )
                )
            ):
                pending_ocr.append(entry["path"])
        if pending_ocr:
            warnings.append(f"{len(pending_ocr)} images have failed or unreviewed OCR")
    if markdown:
        path = Path(markdown)
        text = path.read_text(encoding="utf-8")
        actual = [(path.parent / p).resolve() for p in image_targets(text)]
        for target in actual:
            if not target.is_file():
                errors.append(f"Broken Markdown image link: {target}")
        # Match sequence in record order, respecting explicit inline block ordering.
        from .markdown import ordered_records

        sequence = []
        for record in ordered_records(capture):
            candidates = [e for e in entries if e["post_id"] == record["id"]]
            block_order = []
            for block in record.get("blocks", []):
                if block.get("type") == "image":
                    found = next(
                        (
                            e
                            for e in candidates
                            if e["asset_id"] == block.get("asset_id") or e["path"] == block.get("path")
                        ),
                        None,
                    )
                    if found and found not in block_order:
                        block_order.append(found)
            for entry in block_order + [e for e in candidates if e not in block_order]:
                target = within(source.root, entry["path"]).resolve()
                if target in expected:
                    sequence.append(target)
        if actual != sequence:
            errors.append("Markdown image sequence/count differs from manifest and content blocks")
        if len(re.findall(r"^## #\d+$", outside_fences(text), re.M)) != len(capture["records"]):
            errors.append("Markdown post count differs from capture")
    return {
        "errors": errors,
        "warnings": warnings,
        "posts": len(ids),
        "assets": len(entries),
        "missing_images": missing,
        "unresolved_posts": unresolved,
        "undated_posts": undated,
        "complete": not errors and not warnings,
    }


def inspect_source(source):
    """Use export timestamps, never filesystem mtime or another subreddit's file."""
    exports = []
    for path in source.root.glob(source.export_glob):
        if not path.is_file():
            continue
        text = outside_fences(path.read_text(encoding="utf-8"))
        marker = re.search(r"<!-- source-ingestion: (.*?) -->", text)
        meta = json.loads(marker.group(1)) if marker else {}
        if meta and meta.get("source_id") != source.id:
            continue
        # Legacy export naming supplies an ordering, not a fabricated precise cutoff.
        names = re.findall(r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}", path.name)
        stamp = meta.get("through") or (names[-1].replace("T", " ").rsplit("-", 1) if names else None)
        if isinstance(stamp, list):
            from datetime import datetime
            from zoneinfo import ZoneInfo

            stamp = (
                datetime.strptime(names[-1], "%Y-%m-%dT%H-%M")
                .replace(tzinfo=ZoneInfo(source.timezone))
                .isoformat()
            )
        if not stamp:
            continue
        dates = []
        for value in re.findall(r"^Datetime:\s*(\S+)", text, re.M):
            try:
                dates.append(parse_time(value))
            except ValueError:
                pass
        newest = meta.get("newest_post") or (max(dates).isoformat() if dates else None)
        exports.append((parse_time(stamp), path, newest, meta))
    if not exports:
        return {
            "source_id": source.id,
            "root": str(source.root),
            "latest_export": None,
            "cutoff": None,
            "reason": "No timestamped matching export; choose a cutoff after inspecting the archive",
        }
    end, path, newest, meta = max(exports, key=lambda row: (row[0], row[1].name))
    if source.cutoff_policy == "latest_export_newest_post":
        cutoff = newest
    elif source.cutoff_policy == "latest_export_end":
        cutoff = meta.get("through") or end.isoformat()
    else:
        cutoff = None
    return {
        "source_id": source.id,
        "root": str(source.root),
        "latest_export": str(path),
        "cutoff": cutoff,
        "cutoff_policy": source.cutoff_policy,
        "exclusive": True,
        "reason": None
        if cutoff
        else "Review latest export for the source's precise cutoff; no timestamp guessed",
    }
