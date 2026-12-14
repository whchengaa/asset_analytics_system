"""Preserve Reddit detail evidence, previews, outbound links and media ordering."""

from __future__ import annotations

from urllib.parse import urlsplit
from ..records import clean_text, identity, parse_time


def normalize(row):
    original = row
    row = {**row.get("feed", {}), **row}
    url = row.get("url", "")
    post_id = identity(url) or str(row.get("id", "")).removeprefix("t3_")
    detail = row.get("detail") or {}
    detail_evidence = detail.get("verification") or {}
    body_evidence = row.get("body_verification") or detail.get("body_verification") or {}
    media_evidence = row.get("media_verification") or detail.get("media_verification") or {}
    try:
        timestamp_matches = parse_time(detail.get("datetime")) == parse_time(row.get("datetime"))
    except (TypeError, ValueError):
        timestamp_matches = False
    browser_verified = (
        detail.get("verified") is True
        and detail_evidence.get("status") == "verified"
        and detail_evidence.get("basis") == "built_in_browser_detail"
        and detail_evidence.get("id_matches") is True
        and detail_evidence.get("title_matches") is True
        and detail_evidence.get("timestamp_matches") is True
        and detail.get("id") == post_id
        and identity(detail.get("resolvedUrl", "")) == post_id
        and detail.get("title") == row.get("title")
        and timestamp_matches
    )
    feed_evidence = row.get("verification") or {}
    classic_verified = (
        row.get("verified") is True
        and feed_evidence.get("status") == "verified"
        and feed_evidence.get("basis") == "built_in_browser_classic_feed"
        and feed_evidence.get("id_matches") is True
        and feed_evidence.get("title_matches") is True
        and feed_evidence.get("timestamp_matches") is True
        and feed_evidence.get("expanded") is True
        and feed_evidence.get("media_complete") is True
        and identity(url) == post_id
    )
    verified = browser_verified or classic_verified or row.get("verified") is True
    body_verified = (
        body_evidence.get("status") == "verified"
        and body_evidence.get("id_matches") is True
        and body_evidence.get("title_matches") is True
        and body_evidence.get("timestamp_matches") is True
        and body_evidence.get("opening_matches") is True
        and body_evidence.get("complete_body") is True
    )
    text = detail.get("text") if (verified or body_verified) and detail.get("text") is not None else row.get("text", "")
    images = detail.get("images") if (verified or body_verified) and detail.get("images") is not None else row.get("images", [])
    return {
        "id": post_id,
        "url": url,
        "published_at": row.get("datetime"),
        "author": row.get("author", ""),
        "title": row.get("title", ""),
        "text": clean_text(text),
        "text_origin": (
            "browser_verified_detail"
            if browser_verified
            else "browser_verified_detail_body"
            if body_verified
            else "browser_verified_expanded_feed"
            if classic_verified
            else "legacy_verified_detail"
            if verified
            else "legacy_feed_preview"
        ),
        "quote": row.get("quote") or {"url": "", "text": "", "verification": {"status": "unresolved"}},
        "nested_quotes": [],
        "media": images,
        "verification": (
            dict(detail_evidence)
            if browser_verified
            else dict(feed_evidence)
            if classic_verified
            else dict(detail_evidence)
            if detail_evidence.get("basis") == "built_in_browser_detail"
            else {
                "status": "verified" if verified else "unresolved",
                "basis": "legacy_explicit_verified_flag" if verified else "legacy_preview",
                "reason": ""
                if verified
                else row.get(
                    "unresolved_reason", "Detail completeness was not verified in this capture."
                ),
            }
        ),
        **({"body_verification": dict(body_evidence)} if body_evidence else {}),
        **({"media_verification": dict(media_evidence)} if media_evidence else {}),
        **({"feed_preview_variation": row["feed_preview_variation"]}
           if row.get("feed_preview_variation") else {}),
        "links": detail.get("links", [])
        + ([{"url": row["outbound"], "text": "Outbound link"}] if row.get("outbound") else []),
        "notes": (
            [media_evidence.get("reason", "Media completeness remains unresolved.")]
            if media_evidence and media_evidence.get("status") != "verified"
            else ["Full attachment sequence was not verified."]
            if row.get("type") == "multi_media" and not verified
            else []
        ),
        "blocks": row.get("blocks", []),
        "legacy": original,
    }


def choose_images(images):
    """Prefer original Reddit assets to preview variants while retaining DOM order."""
    import re

    selected = {}
    for value in images:
        image = {"url": value} if isinstance(value, str) else dict(value)
        url = image.get("url") or image.get("src") or ""
        parsed = urlsplit(url)
        if parsed.netloc and parsed.netloc not in {
            "i.redd.it",
            "preview.redd.it",
            "external-preview.redd.it",
        }:
            continue
        basename = parsed.path.rsplit("/", 1)[-1]
        match = re.search(r"-v0-([^./?]+)", basename)
        key = match.group(1) if match else basename.rsplit(".", 1)[0]
        key = image.get("asset_id") or key or url
        old = selected.get(key)
        rank = {"i.redd.it": 3, "preview.redd.it": 2, "external-preview.redd.it": 1}
        if old is None or rank.get(parsed.netloc, 0) > rank.get(urlsplit(old["url"]).netloc, 0):
            selected[key] = {**image, "url": url, "asset_id": key}
    return list(selected.values())
