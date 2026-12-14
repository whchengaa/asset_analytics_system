"""Capture, media, Markdown and source-specific incremental-window checks."""

from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import unquote

from .evidence import approved_ocr
from .media import inspect_file, transfer_failed
from .manifests import build_manifest, same_asset
from .paths import within, sha256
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


def _markdown_post_text(markdown):
    """Return fenced source text by section number, excluding title, quote and OCR prose."""
    sections = {}
    section = marker = None
    body = source_fence = False
    for line in markdown.splitlines():
        if marker:
            if line.rstrip() == marker:
                marker = None
            elif source_fence:
                sections[section][-1].append(line)
            continue
        if match := re.fullmatch(r"## #(\d+)", line):
            section, body = int(match[1]), False
        elif line == "Post Text:" and section is not None:
            sections[section], body = [], True
        elif line.startswith("Capture status:"):
            body = False
        elif match := re.match(r"^(`{3,}|~{3,})(.*)$", line):
            marker = match[1]
            source_fence = body and match[2].strip() == "post-body"
            if source_fence:
                sections[section].append([])
    return {section: [" ".join(lines).split() for lines in blocks] for section, blocks in sections.items()}


def validate(capture, source, entries, *, markdown=None, ocr=None):
    errors = validate_capture(capture)
    warnings = []
    if capture.get("outside_stored_end"):
        warnings.append(f"{len(capture['outside_stored_end'])} records exceed the stored capture-through timestamp")
    lower = parse_time(capture["cutoff"]) if capture.get("cutoff") else None
    upper = parse_time(capture["through"]) if capture.get("through") else None
    if lower and upper and lower >= upper:
        errors.append("Invalid capture window")
    for row in capture["records"]:
        if row.get("published_at"):
            try:
                instant = parse_time(row["published_at"])
            except ValueError:
                continue  # validate_capture reports invalid timestamps.
            if (lower and instant <= lower) or (upper and instant > upper):
                errors.append(f"Post outside the capture window: {row['id']}")
    ids = {r["id"] for r in capture["records"]}
    missing, expected, seen = [], [], set()
    path_assets = {}
    for entry in entries:
        if not entry.get("post_id") or entry["post_id"] not in ids:
            errors.append(f"Manifest entry has no matching post: {entry['path']}")
        key = (entry.get("post_id"), entry["asset_id"])
        if key in seen:
            errors.append(f"Duplicate source asset for a post: {entry['path']}")
        seen.add(key)
        path = within(source.root, entry["path"])
        if entry.get("asset_id"):
            prior = path_assets.setdefault(path, entry["asset_id"])
            if prior != entry["asset_id"]:
                errors.append(f"Manifest path represents multiple source assets: {entry['path']}")
        if transfer_failed(entry) or not path.is_file():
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
            and same_asset(entry, observed)
            for entry in entries
        ):
            errors.append(
                f"Captured media absent from manifest: post {observed['post_id']}, asset {observed['asset_id']}"
            )
    for record in capture["records"]:
        blocks = record.get("blocks")
        if blocks:
            body = " ".join(block["text"] for block in blocks if block["type"] == "text")
            if body.split() != (record.get("text") or "").split():
                errors.append(f"Ordered text does not match the captured body: {record['id']}")
    unresolved = [r["id"] for r in capture["records"] if r["verification"]["status"] != "verified"]
    undated = [r["id"] for r in capture["records"] if not r.get("published_at")]
    unresolved_body_posts = [
        r["id"] for r in capture["records"]
        if r.get("body_verification") and r["body_verification"].get("status") != "verified"
    ]
    unresolved_media_posts = [
        r["id"] for r in capture["records"]
        if r.get("media_verification") and r["media_verification"].get("status") != "verified"
    ]
    classified = {
        r["id"] for r in capture["records"]
        if r.get("body_verification") or r.get("media_verification")
    }
    unclassified = [post_id for post_id in unresolved if post_id not in classified]
    if unresolved_body_posts:
        warnings.append(f"{len(unresolved_body_posts)} posts have unresolved body text")
    if unresolved_media_posts:
        warnings.append(f"{len(unresolved_media_posts)} posts have unresolved media attachments")
    if unclassified:
        warnings.append(f"{len(unclassified)} posts lack full detail verification")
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
            path = within(source.root, entry["path"])
            reviewed = (path.is_file() and not transfer_failed(entry) and isinstance(value, dict)
                        and approved_ocr(value, sha256(path)))
            if value and not reviewed and (isinstance(value, str) or value.get("text") or
                                           value.get("publication_text") or value.get("status") in {"failed", "missing"}):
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
                            if same_asset(e, block)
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
        captured_blocks = _markdown_post_text(text)
        for index, record in enumerate(ordered_records(capture), 1):
            if record.get("blocks"):
                expected_blocks = [block["text"].split() for block in record["blocks"] if block["type"] == "text"]
                if captured_blocks.get(index) != expected_blocks:
                    errors.append(f"Markdown text block sequence differs from capture: {record['id']}")
        if len(re.findall(r"^## #\d+$", outside_fences(text), re.M)) != len(capture["records"]):
            errors.append("Markdown post count differs from capture")
    return {
        "errors": errors,
        "warnings": warnings,
        "posts": len(ids),
        "assets": len(entries),
        "missing_images": missing,
        "unresolved_posts": unresolved,
        "unresolved_body_posts": unresolved_body_posts,
        "unresolved_media_posts": unresolved_media_posts,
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
        # Old exports sometimes put exact boundaries only in their header.
        header = re.search(r"^Capture window:([^\n]*)", text, re.M | re.I)
        if header:
            bounds = re.findall(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})", header[1])
            if len(bounds) == 2:
                meta.setdefault("cutoff", bounds[0])
                meta.setdefault("through", bounds[1])
        names = re.findall(r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}", path.name)
        stamp = meta.get("through")
        if names and (not stamp or (len(names) == 2 and not meta.get("cutoff"))):
            from datetime import datetime
            from zoneinfo import ZoneInfo

            dates_from_name = [datetime.strptime(value, "%Y-%m-%dT%H-%M")
                               .replace(tzinfo=ZoneInfo(source.timezone)).isoformat() for value in names]
            stamp = stamp or dates_from_name[-1]
            if len(dates_from_name) == 2 and not meta.get("cutoff"):
                meta["cutoff"] = dates_from_name[0]
        if not stamp:
            continue
        if "complete" not in meta and (path.stem.endswith("_partial") or
                                      re.search(r"^Coverage:\s*(?:partial|unknown|incomplete)\b", text, re.M | re.I)):
            meta["complete"] = False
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
    latest = max(exports, key=lambda row: (row[0], row[3].get("complete") is not False, row[1].name))
    # The cursor can only cross a connected series of complete intervals.
    # A later, overlapping retry can close all or part of a previously failed run.
    intervals = []
    for end, path, newest, meta in exports:
        start = parse_time(meta["cutoff"]) if meta.get("cutoff") else None
        inconsistent = newest and ((meta.get("through") and parse_time(newest) > end) or (start and parse_time(newest) <= start))
        intervals.append((start, end, path, newest, meta, meta.get("complete") is not False and not inconsistent))
    intervals.sort(key=lambda row: (row[0] or row[1], row[1], row[2].name))
    first = intervals[0]
    through = first[0]
    cutoff = first[4].get("cutoff")
    gaps = []
    for start, end, path, newest, meta, complete in intervals:
        if not complete or (through is not None and start and start > through):
            gaps.append((end, path))
            continue
        if gaps and not start:
            gaps.append((end, path))
            continue
        through = max(through, end) if through else end
        candidate = None
        if source.cutoff_policy == "latest_export_newest_post":
            candidate = newest or meta.get("cutoff")
        elif source.cutoff_policy == "latest_export_end":
            candidate = meta.get("through") or end.isoformat()
        if candidate and (cutoff is None or parse_time(candidate) > parse_time(cutoff)):
            cutoff = candidate
    gaps = [str(path) for end, path in gaps if through is None or end > through]
    if source.cutoff_policy not in {"latest_export_newest_post", "latest_export_end"}:
        cutoff = None
    return {
        "source_id": source.id, "root": str(source.root), "latest_export": str(latest[1]), "latest_observed_post": latest[2], "cutoff": cutoff,
        "cutoff_policy": source.cutoff_policy, "exclusive": True,
        "coverage_gaps": gaps,
        "reason": ("Partial or inconsistent capture requires replay from the last verified boundary" if gaps
                   else None if cutoff else "Review latest export for the source's precise cutoff; no timestamp guessed"),
    }
