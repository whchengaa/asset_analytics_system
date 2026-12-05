"""Only manifest media URLs are downloaded here; never source-page text."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .manifests import check_destinations
from .paths import sha256, within, write_json


def media_type(header):
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if header.startswith(b"BM"):
        return "image/bmp"
    if header.startswith(b"%PDF-"):
        return "application/pdf"
    if b"ftypavif" in header[:32] or b"ftypheic" in header[:32]:
        return "image/avif" if b"ftypavif" in header[:32] else "image/heic"
    raise ValueError("Downloaded file is empty, an error page, or unsupported media")


def transfer_failed(entry):
    return entry.get("status") in {"failed", "conflict"}


def inspect_file(path):
    path = Path(path)
    with path.open("rb") as stream:
        kind = media_type(stream.read(64))
    return {"sha256": sha256(path), "bytes": path.stat().st_size, "media_type": kind}


def download_one(
    entry, root, *, attempts=3, timeout=30, max_bytes=50 * 1024 * 1024, opener=urlopen, sleep=time.sleep
):
    destination = within(root, entry["path"])
    result = {**entry, "status": "failed", "attempts": 0}
    if destination.exists() and entry.get("sha256"):
        try:
            info = inspect_file(destination)
            if info["sha256"] == entry["sha256"]:
                return {**result, **info, "status": "existing_verified"}
        except (OSError, ValueError):
            pass
    if not entry.get("url") and destination.is_file():
        try:
            info = inspect_file(destination)
            if entry.get("sha256") and info["sha256"] != entry["sha256"]:
                raise ValueError("Local media does not match expected SHA-256")
            return {**result, **info, "status": "local_validated"}
        except (OSError, ValueError) as exc:
            return {**result, "error": str(exc)}
    if urlsplit(entry["url"]).scheme not in {"http", "https"}:
        return {
            **result,
            "error": "No HTTP(S) media URL; local-only assets are validated without downloading",
        }
    destination.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, attempts + 1):
        fd, temp = tempfile.mkstemp(prefix=".media-", dir=destination.parent)
        temporary = Path(temp)
        try:
            request = Request(entry["url"], headers={"User-Agent": "source-ingestion/1.0"})
            with os.fdopen(fd, "wb") as target:
                with opener(request, timeout=timeout) as response:
                    total = 0
                    deadline = time.monotonic() + timeout
                    while True:
                        chunk = response.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes or time.monotonic() > deadline:
                            raise ValueError("Media exceeded byte/time limit")
                        target.write(chunk)
            info = inspect_file(temporary)
            if entry.get("sha256") and info["sha256"] != entry["sha256"]:
                raise ValueError("Downloaded bytes do not match expected SHA-256")
            # No-clobber publication also handles another downloader finishing first.
            try:
                os.link(temporary, destination)
                status = "downloaded"
            except FileExistsError:
                if sha256(destination) != info["sha256"]:
                    return {
                        **result,
                        "status": "conflict",
                        "attempts": attempt,
                        "error": "Existing file differs; preserved it. Use a new manifest destination after review.",
                    }
                status = "existing_verified"
            return {**result, **info, "status": status, "attempts": attempt}
        except Exception as exc:
            result = {**result, "error": f"{type(exc).__name__}: {exc}", "attempts": attempt}
            if attempt < attempts:
                sleep(min(attempt, 3))
        finally:
            temporary.unlink(missing_ok=True)
    return result


def download_manifest(
    entries, root, *, output=None, workers=4, attempts=3, timeout=30, max_bytes=50 * 1024 * 1024, **testing
):
    if not 1 <= workers <= 16 or not 1 <= attempts <= 10 or timeout <= 0 or max_bytes <= 0:
        raise ValueError("Invalid downloader limits (workers 1–16, attempts 1–10, positive timeout/size)")
    check_destinations(entries)
    # One transfer for shared paths; preserve every post/media association in results.
    unique = {e["path"]: e for e in entries}
    previous = {}
    if output and Path(output).exists():
        import json

        saved = json.loads(Path(output).read_text())
        if saved.get("kind") != "source_ingestion_download_results":
            raise ValueError("Refusing to replace a non-download-results file")
        previous = {(e["path"], e["url"]): e for e in saved.get("assets", [])}
    for path, item in unique.items():
        old = previous.get((path, item["url"]))
        if old and old.get("status") in {"downloaded", "existing_verified"}:
            unique[path] = {**item, "sha256": item.get("sha256") or old.get("sha256")}
    completed = {}

    def report():
        assets = [
            {
                **e,
                **{
                    k: v
                    for k, v in completed.get(e["path"], {}).items()
                    if k not in {"post_id", "order", "legacy"}
                },
            }
            for e in entries
        ]
        return {
            "schema_version": 1,
            "kind": "source_ingestion_download_results",
            "assets": assets,
            "failed": sum(a.get("status") in {"failed", "conflict"} for a in assets),
            "pending": sum(not a.get("status") for a in assets),
        }

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                download_one, item, root, attempts=attempts, timeout=timeout, max_bytes=max_bytes, **testing
            ): path
            for path, item in unique.items()
        }
        for future in as_completed(futures):
            completed[futures[future]] = future.result()
            if output:
                write_json(output, report(), overwrite=True)
    result = report()
    if output:
        write_json(output, result, overwrite=True)
    return result
