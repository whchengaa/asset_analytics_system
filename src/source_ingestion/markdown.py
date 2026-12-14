"""Render saved captures without fetching, inventing verification, or editing prose."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import quote

from .media import transfer_failed
from .evidence import approved_ocr
from .manifests import same_asset
from .paths import sha256, within
from .records import parse_time


def fenced(text, language="text"):
    marker = "`" * max(3, 1 + max((len(s) for s in re.findall(r"`+", text)), default=0))
    return f"{marker}{language}\n{text}\n{marker}"


def ordered_records(capture):
    return sorted(
        capture["records"],
        key=lambda r: (
            r.get("published_at") is None,
            parse_time(r["published_at"]).timestamp() if r.get("published_at") else 0,
            r["id"],
        ),
    )


def ocr_publication(entry, root, ocr):
    value = ocr.get("images", ocr).get(entry["path"], {}) if ocr else {}
    if isinstance(value, str):
        return "OCR requires review: legacy text has no image checksum."
    if not value:
        return ""
    path = within(root, entry["path"])
    if not path.is_file() or value.get("sha256") != sha256(path):
        return "OCR requires review: stored text does not match this image's checksum."
    # OCR is a review artifact. Published text is explicitly reviewed and may be
    # an excerpt/summary rather than full third-party article transcription.
    approved = approved_ocr(value, value["sha256"])
    if approved:
        prefix = "Image text (manually reviewed)"
        if value.get("status") == "failed":
            prefix = f"Vision OCR failed ({value.get('error') or 'unknown error'}); manually reviewed visible text"
        return prefix + ":\n\n" + approved[1]
    if value.get("status") == "failed":
        return f"OCR failed ({value.get('error') or 'unknown error'}); image retained, no transcription published."
    if value.get("status") == "missing":
        return "OCR unavailable because the source image is missing; no transcription published."
    if value.get("text"):
        return "OCR available in the capture's OCR JSON; visible-text review is pending."
    return ""


def render(capture, source, entries, output, ocr=None, *, validation=None):
    if validation is None:
        from .validation import validate
        validation = validate(capture, source, entries, ocr=ocr)
    output = Path(output).resolve()
    records = ordered_records(capture)
    by_post = {}
    for entry in entries:
        by_post.setdefault(entry["post_id"], []).append(entry)
    missing, embedded = [], []
    lines = [
        f"# {source.prefix} source export",
        "",
        f"Source URL: {capture.get('source_url') or source.url}",
        f"Capture window: {capture.get('cutoff') or 'unknown'} (exclusive) through {capture.get('through') or 'unknown'} (inclusive).",
        f"Posts captured: {len(records)}. Ordered oldest first.",
        f"Coverage: {'complete' if validation['complete'] else 'partial'}. {capture.get('coverage_note', '')}",
        *[f"Coverage gap: {warning}" for warning in validation["warnings"]],
        "",
    ]

    def image_block(entry, number):
        path = within(source.root, entry["path"])
        if transfer_failed(entry):
            missing.append(entry)
            return [f"Unresolved image transfer ({entry['status']}): {entry['path']}", ""]
        if not path.is_file() or not path.stat().st_size:
            missing.append(entry)
            return [f"Unresolved image: {entry['url'] or entry['path']}", ""]
        if entry.get("sha256") and sha256(path) != entry["sha256"]:
            missing.append(entry)
            return [f"Unresolved image checksum mismatch: {entry['path']}", ""]
        rel = quote(os.path.relpath(path, output.parent).replace(os.sep, "/"), safe="/._-")
        embedded.append(entry)
        value = [f"![Post {number} image {entry['order']}](<{rel}>)", ""]
        text = ocr_publication(entry, source.root, ocr)
        if text:
            value.extend([text, ""])
        return value

    for number, record in enumerate(records, 1):
        lines += [
            f"## #{number}",
            "",
            f"Datetime: {record.get('published_at') or 'Unknown (unresolved)'}",
            f"URL: {record['url']}",
            f"Author: {record.get('author', '')}",
            "",
        ]
        if record.get("title"):
            lines += ["Post Title:", fenced(record["title"]), ""]
        post_entries = by_post.get(record["id"], [])
        emitted = set()
        if record.get("blocks"):
            lines += ["Post Text:", ""]
            for block in record["blocks"]:
                if block["type"] == "text":
                    lines += [fenced(block["text"], "post-body"), ""]
                elif block["type"] == "image":
                    found = next(
                        (
                            e
                            for e in post_entries
                            if same_asset(e, block)
                        ),
                        None,
                    )
                    if found is None:
                        raise ValueError(f"Inline image block has no manifest entry: {block}")
                    if found["path"] in emitted:
                        raise ValueError(f"Duplicate inline image block: {found['path']}")
                    lines += image_block(found, number)
                    emitted.add(found["path"])
                else:
                    raise ValueError(f"Unsupported content block type: {block['type']}")
        else:
            empty_text = (
                "[No post-body text was shown on the verified detail page.]"
                if record.get("verification", {}).get("status") == "verified"
                else "[No text captured; completeness is unresolved.]"
            )
            lines += [
                "Post Text:",
                fenced(record["text"] or empty_text),
                "",
            ]
        body_verification = record.get("body_verification")
        if body_verification:
            lines += [
                f"Body capture status: {body_verification['status']}. {body_verification.get('reason', '')}",
                "",
            ]
        variation = record.get("feed_preview_variation")
        if variation:
            variation_text = (
                f"Feed card: {variation.get('feed_excerpt', '')}\n"
                f"Detail page: {variation.get('detail_excerpt', '')}"
            )
            lines += ["Feed-preview variation (near end):", fenced(variation_text), ""]
        media_verification = record.get("media_verification")
        if media_verification:
            lines += [
                f"Media capture status: {media_verification['status']}. {media_verification.get('reason', '')}",
                "",
            ]
        verification = record["verification"]
        record_reason = (
            "See separate body and media statuses above."
            if body_verification or media_verification
            else verification.get("reason", "")
        )
        lines += [f"Capture status: {verification['status']}. {record_reason}", ""]
        if verification.get("basis"):
            lines += [f"Verification basis: {verification['basis']}", ""]
        quoted = record.get("quote", {})
        lines += ["Quoted / Crossposted Post:"]
        if quoted.get("text"):
            lines += [fenced(quoted["text"])]
        else:
            lines += [
                "None captured; presence/completeness is unresolved."
                if quoted.get("verification", {}).get("status") != "verified_none"
                else "None detected on the verified detail page."
            ]
        if quoted.get("url"):
            lines += [f"Quoted Post URL: {quoted['url']}"]
        lines += [f"Quote capture status: {quoted.get('verification', {}).get('status', 'unresolved')}", ""]
        for quote_record in record.get("nested_quotes", []):
            lines += [
                "Nested Quoted Post:",
                fenced(quote_record.get("text", "")),
                f"URL: {quote_record.get('url', '')}",
                "",
            ]
        for link in record.get("links", []):
            lines += [f"Linked URL: {link if isinstance(link, str) else link.get('url', '')}"]
        lines += [str(note) for note in record.get("notes", [])]
        lines.append("")
        for entry in post_entries:
            if entry["path"] not in emitted:
                lines += image_block(entry, number)
        if record.get("variants"):
            lines += [
                f"Additional captured variants: {len(record['variants'])}; preserved in the normalized JSON.",
                "",
            ]
    metadata = {
        "complete": validation["complete"],
        "warnings": validation["warnings"],
        "source_id": source.id,
        "cutoff": capture.get("cutoff"),
        "through": capture.get("through"),
        "newest_post": max(
            (r["published_at"] for r in records if r.get("published_at")), key=parse_time, default=None
        ),
    }
    lines += ["<!-- source-ingestion: " + json.dumps(metadata, ensure_ascii=False) + " -->", ""]
    return "\n".join(lines), {
        "posts": len(records),
        "embedded_images": len(embedded),
        "missing_images": len(missing),
    }
