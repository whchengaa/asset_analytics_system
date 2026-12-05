"""Stream public structured files into an immutable local archive."""

from datetime import datetime, timezone
import hashlib
import json
from filelock import FileLock
import os
from pathlib import Path
import tempfile
import time
import tomllib
from urllib.error import HTTPError
from urllib.parse import urlparse, urljoin
from html.parser import HTMLParser
from urllib.request import Request, urlopen

from market_analysis.assets import sha256
from market_analysis.utils import atomic_json


def endpoints(config):
    return tomllib.loads(Path(config).read_text())["fund_activity"]


def capture(archive, location, *, user_agent=None, origin=None):
    """Return original bytes and a receipt. Identical content retains its original capture time."""
    remote = str(location).startswith("https://")
    url = str(location) if remote else origin or Path(location).resolve().as_uri()
    archive = Path(archive)
    archive.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=archive, prefix=".incoming-", delete=False) as temp:
        stage = Path(temp.name)
    try:
        if remote:
            host = urlparse(url).hostname or ""
            is_sec = host == "sec.gov" or host.endswith(".sec.gov")
            if is_sec:
                if not user_agent:
                    raise ValueError("Set SEC_USER_AGENT to your organization and contact email for EDGAR.")
                time.sleep(0.35)
            request = Request(
                url, headers={"User-Agent": user_agent if is_sec else "Investment Analytics Research/1.0"}
            )
            for attempt in range(3):
                try:
                    stream = urlopen(request, timeout=90)
                    break
                except HTTPError as exc:
                    if exc.code not in {500, 502, 503, 504} or attempt == 2:
                        raise
                    time.sleep(2**attempt)
        else:
            stream = Path(location).open("rb")
        expected = stream.headers.get("Content-Length") if remote else None
        digest = hashlib.sha256()
        with stream, stage.open("wb") as target:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                target.write(chunk)
        if expected is not None and stage.stat().st_size != int(expected):
            raise ValueError("Source transfer ended before the declared file length")
        if stage.stat().st_size == 0:
            raise ValueError("Empty source file")
        key = digest.hexdigest()
        final = archive / key
        with FileLock(str(archive / ".receipt.lock")):
            if final.exists():
                if sha256(final) != key:
                    raise ValueError(f"Damaged source archive {final}")
            else:
                os.replace(stage, final)
            observed = datetime.now(timezone.utc).isoformat()
            identity = hashlib.sha256(url.encode()).hexdigest()[:16]
            receipt = archive / f"{key}.{identity}.json"
            if not receipt.exists():
                atomic_json(
                    receipt, dict(url=url, retrieved_at=observed, sha256=key, bytes=final.stat().st_size)
                )
            return final, json.loads(receipt.read_bytes())
    finally:
        stage.unlink(missing_ok=True)


class ArchiveLinks(HTMLParser):
    """Read the published ZIP links from an SEC dataset catalog."""

    def __init__(self, base):
        super().__init__()
        self.base = base
        self.files = {}

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag != "a" or not href:
            return
        url = urljoin(self.base, href)
        parsed = urlparse(url)
        if (
            parsed.scheme == "https"
            and parsed.hostname == "www.sec.gov"
            and parsed.path.lower().endswith(".zip")
        ):
            self.files[Path(parsed.path).name.lower()] = url


def archive_links(path, base):
    parser = ArchiveLinks(base)
    parser.feed(path.read_text(encoding="utf-8"))
    if not parser.files:
        raise ValueError("SEC download catalog contains no archive links")
    return parser.files
