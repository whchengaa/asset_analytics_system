"""Parse previously saved HTML only. No network or writes. Requires the sources extra."""

import base64
import json
import re
from pathlib import Path


def soup_for(html):
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:
        raise ValueError("Saved HTML parsing requires uv sync --extra sources") from exc
    return BeautifulSoup(html, "html.parser")


def js_unescape(value: str) -> str:
    return json.loads('"' + value + '"')


def enc_tweet(tweet_id: str) -> str:
    return base64.b64encode(f"Tweet:{tweet_id}".encode()).decode()


def parse_date_published(html: str) -> str:
    match = re.search(r'"datePublished":"([^"]+)"', html)
    if not match:
        soup = soup_for(html)
        article = soup.find("article")
        if article:
            for token in article.stripped_strings:
                if re.fullmatch(r"\d{1,2}:\d{2} [AP]M · [A-Z][a-z]{2} \d{1,2}, \d{4}", token):
                    raise ValueError("Saved visible timestamp has no timezone; use browser ISO datetime")
        raise ValueError("datePublished not found")
    return match.group(1)


def extract_text(html: str, tweet_id: str | None) -> str | None:
    if not tweet_id:
        return None
    encoded = enc_tweet(tweet_id)
    note_match = re.search(
        rf'client:{re.escape(encoded)}:note_tweet.*?NoteTweet\\",text:\\"((?:\\\\.|[^"\\\\])*)\\"',
        html,
        re.S,
    )
    if note_match:
        return js_unescape(note_match.group(1)).strip()
    full_match = re.search(
        rf'client:{re.escape(encoded)}:details.*?full_text:\\"((?:\\\\.|[^"\\\\])*)\\"',
        html,
        re.S,
    )
    if full_match:
        return js_unescape(full_match.group(1)).strip()
    return None


def extract_quote_id(html: str, tweet_id: str) -> str | None:
    encoded = enc_tweet(tweet_id)
    match = re.search(
        rf'client:{re.escape(encoded)}.*?quoted_tweet_results:\$R\[\d+\]={{__ref:\\"TweetResults:(\d+)\\"}}',
        html,
        re.S,
    )
    return match.group(1) if match else None


def extract_image_urls(html: str) -> list[str]:
    soup = soup_for(html)
    article = soup.find("article")
    if not article:
        return []

    urls: list[str] = []
    seen: set[str] = set()
    for img in article.find_all("img"):
        src = img.get("src") or ""
        if "pbs.twimg.com/media/" not in src:
            continue
        src = src.split("&", 1)[0]
        if src in seen:
            continue
        seen.add(src)
        urls.append(src)
    return urls


def normalize_joined_text(tokens: list[str]) -> str:
    text = " ".join(token for token in tokens if token and token != "Show more")
    text = re.sub(r"\$\s+([A-Z0-9]+)", r"$\1", text)
    text = re.sub(r"\s+([,.;:?!])", r"\1", text)
    text = re.sub(r"([(\[])\s+", r"\1", text)
    text = re.sub(r"\s+([)\]])", r"\1", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r" {2,}", " ", text)
    return text.strip()


def extract_from_article_fallback(html: str) -> tuple[str | None, str | None]:
    soup = soup_for(html)
    article = soup.find("article")
    if not article:
        return None, None

    strings = list(article.stripped_strings)
    if len(strings) < 3:
        return None, None

    timestamp_idx = None
    for i, token in enumerate(strings):
        if re.fullmatch(r"\d{1,2}:\d{2} [AP]M · .+", token):
            timestamp_idx = i
            break
    if timestamp_idx is None:
        timestamp_idx = len(strings)

    quote_start = None
    for i in range(3, timestamp_idx - 2):
        if strings[i].startswith("@") and re.fullmatch(r"[A-Z][a-z]{2} \d{1,2}, \d{4}", strings[i + 1]):
            quote_start = i - 1
            break

    if quote_start is None:
        main_tokens = strings[2:timestamp_idx]
        return normalize_joined_text(main_tokens), None

    main_tokens = strings[2:quote_start]
    quote_tokens = strings[quote_start + 3 : timestamp_idx]
    return normalize_joined_text(main_tokens), normalize_joined_text(quote_tokens)


def collect_profile_status_urls(html):
    soup = soup_for(html)
    links = [
        node.get("data-href") or node.get("href")
        for node in soup.select('[data-href*="/status/"], a[href*="/status/"]')
    ]
    return list(
        dict.fromkeys(
            "https://x.com" + link if link.startswith("/") else link
            for link in links
            if link and re.search(r"/status/\d+$", link)
        )
    )


def enrich_saved_html(capture, directory):
    records = []
    for record in capture["records"]:
        record = dict(record)
        path = Path(directory) / f"status_{record['id']}.html"
        if not path.is_file():
            record["notes"] = [
                *record.get("notes", []),
                "Saved status HTML unavailable; browser enrichment required.",
            ]
            records.append(record)
            continue
        html = path.read_text(encoding="utf-8", errors="replace")
        text = extract_text(html, record["id"])
        quote_id = extract_quote_id(html, record["id"])
        quoted = extract_text(html, quote_id)
        if not text:
            text, fallback = extract_from_article_fallback(html)
            quoted = quoted or fallback
        if text:
            record["text"] = text
            record["text_origin"] = "saved_legacy_html_unverified"
        if quoted:
            record["quote"] = {**record["quote"], "text": quoted}
        try:
            record["published_at"] = record.get("published_at") or parse_date_published(html)
        except ValueError as exc:
            record["notes"] = [*record.get("notes", []), str(exc)]
        record["media"] = record.get("media") or extract_image_urls(html)
        record["verification"] = {
            "status": "unresolved",
            "basis": "saved_legacy_html",
            "reason": "Historical HTML parsing is not new browser detail verification.",
        }
        record["saved_html_path"] = str(path)
        records.append(record)
    return {**capture, "records": records}
