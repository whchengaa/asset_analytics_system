"""Resolve normalized social text, exact JSON evidence and approved image text."""

from .records import identity
from .sources import reddit, twitter


def social_record(row, kind, *, canonical=False):
    """Use the same source decoder for publication, archive search and claims."""
    if canonical or ("published_at" in row and "text_origin" in row and isinstance(row.get("verification"), dict)):
        if kind != "twitter":
            return row
        # Earlier schema-v1 writers could mark an empty loading shell as verified.
        # Preserve the immutable input and carry uncertainty into every reader.
        evidence = row["verification"]
        revised = dict(row)
        if evidence.get("basis") == "browser_detail" and evidence.get("status") == "verified" and not (
            twitter.verified_detail(evidence, identity(row.get("url")), row.get("text", ""), row.get("published_at"))
        ):
            revised["verification"] = {**evidence, "status": "unresolved", "reason": "Stored body evidence is incomplete"}
        quote = row.get("quote") or {}
        proof = quote.get("verification") or {}
        if proof.get("basis") == "browser_detail" and proof.get("status") == "verified":
            legacy = row.get("legacy") or {}
            stamp = quote.get("published_at") or (legacy.get("quotedCapture") or {}).get("datetime") or legacy.get("quoteDate")
            if not twitter.verified_detail(proof, identity(quote.get("url")), quote.get("text", ""), stamp):
                revised["quote"] = {**quote, "verification": {**proof, "status": "unresolved",
                                                             "reason": "Stored quoted detail evidence is incomplete"}}
        return revised
    return (reddit if kind == "reddit" else twitter).normalize(row)


def text_pointer(row, body, *, quote=False):
    """Locate an exact normalized value while keeping raw fields and variants intact."""
    paths = (("fullQuoteText", "quoteFullText", "quote/text", "quoteText", "quote_text", "quoteTextVisible",
              "quotedPostText", "quoted_post_text", "fxtwitterQuoteText") if quote else
             ("fullText", "detail/text", "text", "mainText", "mainTextVisible", "fxtwitterText", "feed/text"))
    for path in paths:
        obj = row
        for field in path.split("/"):
            obj = obj.get(field) if isinstance(obj, dict) else None
        if body and isinstance(obj, str) and obj.replace("\r\n", "\n").strip() == body.strip():
            return "/" + path
    return None


def approved_ocr(item, image_digest, *, numeric=False):
    """Return the approved field and text for these exact image bytes."""
    if not isinstance(item, dict) or item.get("reviewed") is not True or not image_digest or item.get("sha256") != image_digest:
        return None
    fields = ["publication_text"]
    if numeric and item.get("numeric_transcription_reviewed") is True:
        fields.insert(0, "numeric_transcription")
    for field in fields:
        value = item.get(field)
        if isinstance(value, str) and value.strip():
            return field, value
    return None
