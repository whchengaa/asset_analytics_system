"""Normalize saved Twitter/X records without acquiring post text over HTTP."""

from __future__ import annotations

import re
from ..records import clean_text, identity, parse_time


def split_rendered(raw):
    """Conservative legacy UI extraction; the complete raw record is also retained."""
    lines = clean_text(raw).splitlines()
    handle = next((i for i, line in enumerate(lines[:5]) if re.fullmatch(r"@[\w_]+", line.strip())), None)
    if handle is not None:
        lines = lines[handle + 1 :]
        while lines and (lines[0].strip() == "·" or re.fullmatch(r"\d+[smhdw]", lines[0].strip())):
            lines.pop(0)
    end = next(
        (i for i, line in enumerate(lines) if re.match(r"\d{1,2}:\d{2}\s*(?:am|pm)?\s*·", line, re.I)),
        len(lines),
    )
    lines = lines[:end]
    quote = lines.index("Quote") if "Quote" in lines else len(lines)
    return "\n".join(lines[:quote]).strip(), "\n".join(lines[quote + 1 :]).strip()


def verified_detail(proof, post_id, text, stamp):
    try:
        parse_time(stamp)
    except (TypeError, ValueError):
        return False
    media_only = proof.get("body_evidence") == "loaded_media_only" and not text
    return (bool(post_id) and proof.get("status") == "verified" and proof.get("basis") == "browser_detail"
            and proof.get("matched_id") == post_id and proof.get("opening_matches") is True
            and proof.get("expanded") is True and (bool(text.strip()) or media_only)
            and (proof.get("opening_text_present") is not False or proof.get("body_evidence") in
                 {"rendered_text", "loaded_media_only"}))


def normalize(row):
    url = row.get("url") or row.get("sourceUrl") or row.get("href") or ""
    if url.startswith("/"):
        url = "https://x.com" + url
    post_id = identity(url) or str(row.get("id") or row.get("tweetId") or row.get("tweet_id") or "")
    text_key = next(
        (k for k in ("fullText", "mainText", "mainTextVisible", "text", "fxtwitterText") if row.get(k)), ""
    )
    text = clean_text(row.get(text_key, "") or (row.get("texts") or [""])[0])
    if row.get("fxtwitterText") and not row.get("verification"):
        text = expand_rendered_links(text, row["fxtwitterText"])
    fallback_quote = ""
    media_only = (row.get("verification") or {}).get("body_evidence") == "loaded_media_only" and row.get("fullText") == ""
    if media_only:
        text, text_key = "", "fullText"
    elif (row.get("raw") and not row.get("fullText")) or not text:
        text, fallback_quote = split_rendered(
            row.get("raw") or row.get("detailRenderedText") or row.get("renderedText") or text
        )
        text_key = "legacy_rendered_text"
    elif text.startswith("Serenity\n@aleabitoreddit"):
        text, fallback_quote = split_rendered(text)
        text_key = "legacy_rendered_text"
    quote_text = next(
        (
            clean_text(row[k])
            for k in (
                "fullQuoteText",
                "quoteFullText",
                "quoteText",
                "quote_text",
                "quoteTextVisible",
                "quotedPostText",
                "quoted_post_text",
                "fxtwitterQuoteText",
            )
            if row.get(k)
        ),
        fallback_quote,
    )
    quote_object = row.get("quote") if isinstance(row.get("quote"), dict) else {}
    quote_text = quote_text or quote_object.get("text", "")
    quote_url = (
        row.get("quoteUrl")
        or row.get("quotedPostUrl")
        or row.get("quoted_post_url")
        or quote_object.get("url")
        or row.get("fxtwitterQuoteUrl")
        or ""
    )
    if not quote_url:
        quote_url = next(
            (
                u
                for u in row.get("statusLinks", [])
                if identity(u) and identity(u) != post_id and not u.endswith("/quotes")
            ),
            "",
        )
    evidence = row.get("verification") or {}
    stamp = row.get("datetime") or row.get("datetime_utc") or row.get("listDatetime") or row.get("published_at")
    verified = verified_detail(evidence, post_id, text, stamp)
    quote_proof = row.get("quoteVerification") or quote_object.get("verification") or {"status": "unresolved"}
    quoted_capture = row.get("quotedCapture") or {}
    if quote_proof.get("status") == "verified" and not verified_detail(
            quote_proof, identity(quote_url), quote_text, quoted_capture.get("datetime") or row.get("quoteDate")):
        quote_proof = {**quote_proof, "status": "unresolved", "reason": "Quoted detail evidence is incomplete"}
    reason = (
        row.get("unresolved_reason")
        or evidence.get("reason")
        or "Legacy capture has no complete browser detail-verification evidence."
    )
    images = (
        row.get("image_paths")
        or row.get("imageFiles")
        or row.get("mediaUrls")
        or row.get("media")
        or row.get("imageUrls")
        or row.get("images")
        or []
    )
    if not images:
        images = row.get("image_urls") or []
    nested = list(row.get("nestedQuotes") or [])
    if isinstance(row.get("nestedQuote"), dict):
        nested.append(row["nestedQuote"])
    if (
        row.get("nested_quoted_post_text")
        or row.get("nested_quoted_post_url")
        or row.get("nestedQuoteText")
        or row.get("nestedQuoteUrl")
    ):
        nested.append(
            {
                "text": row.get("nested_quoted_post_text") or row.get("nestedQuoteText") or "",
                "url": row.get("nested_quoted_post_url") or row.get("nestedQuoteUrl") or "",
            }
        )
    return {
        "id": post_id,
        "url": url,
        "published_at": stamp,
        "author": row.get("author") or row.get("username") or row.get("handle") or "",
        "title": row.get("title", ""),
        "text": text,
        "text_origin": text_key,
        "quote": {
            "url": quote_url,
            "published_at": quoted_capture.get("datetime") or row.get("quoteDate"),
            "text": quote_text,
            "verification": quote_proof,
        },
        "nested_quotes": nested,
        "media": images,
        "verification": {
            **evidence,
            "status": "verified" if verified else "unresolved",
            "reason": "" if verified else reason,
        },
        "notes": [row["postNote"]] if row.get("postNote") else [],
        "links": row.get("links", []),
        "blocks": row.get("blocks", []),
        "legacy": row,
    }


def expand_rendered_links(text: str, reference_text: str) -> str:
    urls = set(re.findall(r"https?://[^\s]+", reference_text))

    def replace(match: re.Match[str]) -> str:
        display = re.sub(r"\s+", "", match.group()).rstrip("\u2026")
        display = display.replace("://www.", "://")
        candidates = [url for url in urls if url.replace("://www.", "://").startswith(display)]
        return candidates[0] if len(candidates) == 1 else match.group()

    # X can wrap an expanded URL across lines and append a display ellipsis.
    return re.sub(r"https?://(?:(?!\n\n).)*?\u2026", replace, text, flags=re.S)
