"""Readers for original JSON/TSV formats and stable media identity."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from .paths import within
from .sources.reddit import choose_images


def extension(url):
    parsed = urlsplit(url)
    value = parse_qs(parsed.query).get("format", [""])[0]
    suffix = "." + value if value else Path(parsed.path).suffix.lower()
    return suffix if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".tiff", ".bmp", ".pdf"} else ".jpg"


def asset_identity(url):
    parsed = urlsplit(url)
    if parsed.netloc == "pbs.twimg.com":
        return parsed.path.rsplit(".", 1)[0]
    if parsed.netloc in {"i.redd.it", "preview.redd.it", "external-preview.redd.it"}:
        name = parsed.path.rsplit("/", 1)[-1]
        match = re.search(r"-v0-([^./?]+)", name)
        return match.group(1) if match else name.rsplit(".", 1)[0]
    # Unknown CDN query parameters may identify DIFFERENT assets. Keep them.
    return url


def same_asset(entry, observed):
    """Prefer source identity. Older captures may only have a local path."""
    if entry.get("asset_id") and observed.get("asset_id"):
        return entry["asset_id"] == observed["asset_id"]
    return bool(entry.get("path") and entry["path"] == observed.get("path"))


def _post_id(row, capture):
    value = row.get("post_id") or row.get("postId") or row.get("id")
    if value:
        return str(value).removeprefix("t3_")
    number = row.get("post") or row.get("number") or row.get("post_number")
    if number and capture:
        match = next((r for r in capture["records"] if str(r.get("legacy_index")) == str(number)), None)
        if match:
            return match["id"]
    filename = str(row.get("path") or row.get("file") or row.get("filename") or "")
    match = re.search(r"(?:^|_)(\d{15,22}|t3_[a-z0-9]+)_image", filename)
    return match.group(1).removeprefix("t3_") if match else ""


def _entry(row, source, capture=None, index=1):
    url = (
        row.get("url")
        or row.get("media_url")
        or row.get("src")
        or row.get("source_url")
        or row.get("source")
        or ""
    )
    path = (
        row.get("path")
        or row.get("file")
        or row.get("local_path")
        or row.get("local")
        or row.get("filename")
        or row.get("dest")
        or ""
    )
    if path and "/" not in path:
        path = f"{source.image_dir}/{path}"
    if not path:
        raise ValueError(f"Manifest row {index} has no destination")
    within(source.root, path)
    post_id = _post_id(row, capture)
    return {
        "post_id": post_id,
        "asset_id": str(row.get("asset_id") or row.get("source_asset_id") or asset_identity(url) or path),
        "url": url,
        "path": path,
        "order": int(row.get("order") or row.get("image_number") or row.get("image") or index),
        "sha256": row.get("sha256"),
        **{k: row[k] for k in ("status", "error") if k in row},
        "alt": row.get("alt", ""),
        "legacy": row,
    }


def read_manifest(path, source, capture=None, *, format="auto"):
    text = Path(path).read_text(encoding="utf-8-sig")
    if format == "json" or (format == "auto" and text.lstrip().startswith(("[", "{"))):
        rows = json.loads(text)
        if isinstance(rows, dict):
            rows = rows.get("assets", rows.get("entries", rows.get("images")))
        if not isinstance(rows, list):
            raise ValueError("JSON manifest must be a list or an assets/entries envelope")
    else:
        table = list(csv.reader(io.StringIO(text), delimiter="\t"))
        table = [r for r in table if r and any(r)]
        if not table:
            return []
        headers = {"url", "media_url", "filename", "path", "post_id", "postId", "source", "dest"}
        if format == "tsv-header" or (format == "auto" and headers.intersection(table[0])):
            rows = list(csv.DictReader(io.StringIO(text), delimiter="\t"))
        else:
            rows = []
            for values in table:
                if len(values) != 2:
                    raise ValueError("Headerless TSV needs exactly two columns; specify --format")
                urls = [v.startswith(("https://", "http://")) for v in values]
                order = format
                if order == "auto":
                    if sum(urls) != 1:
                        raise ValueError("Ambiguous TSV column order; specify tsv-url-path or tsv-path-url")
                    order = "tsv-url-path" if urls[0] else "tsv-path-url"
                url, destination = values if order == "tsv-url-path" else reversed(values)
                rows.append({"url": url, "path": destination})
    result = [_entry(row, source, capture, i) for i, row in enumerate(rows, 1)]
    check_destinations(result)
    return result


def check_destinations(entries):
    seen = {}
    for entry in entries:
        previous = seen.get(entry["path"])
        key = entry["asset_id"]
        if previous and previous != key:
            raise ValueError(f"Different assets target the same filename: {entry['path']}")
        seen[entry["path"]] = key


def build_manifest(capture, source):
    entries = []
    for record in capture["records"]:
        images = record.get("media", [])
        if source.kind == "reddit":
            images = choose_images(images)
        seen = set()
        for index, value in enumerate(images, 1):
            row = {"url": value} if isinstance(value, str) else dict(value)
            url = row.get("url") or row.get("src") or ""
            path = row.get("path") or row.get("file") or row.get("local_path") or row.get("local") or ""
            if url and not url.startswith(("https://", "http://")):
                path, url = url, ""
            key = row.get("asset_id") or asset_identity(url) or path
            if key in seen:
                continue
            seen.add(key)
            if not path:
                token = hashlib.sha256(str(key).encode()).hexdigest()[:12]
                path = f"{source.image_dir}/{record['id']}_{token}{extension(url)}"
            entries.append(
                _entry(
                    {
                        **row,
                        "post_id": record["id"],
                        "url": url,
                        "path": path,
                        "order": index,
                        "asset_id": key,
                    },
                    source,
                    capture,
                    index,
                )
            )
    check_destinations(entries)
    return entries
