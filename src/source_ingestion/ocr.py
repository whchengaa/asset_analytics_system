"""macOS Vision wrapper. Raw OCR is separate from reviewed publication text."""

from __future__ import annotations

from importlib.resources import as_file, files
import json
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from .media import transfer_failed
from .paths import sha256, within, write_json


def run_ocr(entries, root, output, *, languages=(), runner=subprocess.run):
    if platform.system() != "Darwin" or not shutil.which("swift"):
        raise ValueError(
            "Vision OCR needs macOS and Swift command-line tools; saved OCR JSON can still be used elsewhere"
        )
    if Path(output).exists():
        raise FileExistsError(f"OCR output already exists: {output}")
    with tempfile.TemporaryDirectory(prefix="source-ocr-") as work:
        work = Path(work)
        items = []
        for entry in entries:
            if transfer_failed(entry):
                continue
            path = within(root, entry["path"])
            items.append(
                {
                    "path": entry["path"],
                    "absolute_path": str(path),
                    "sha256": sha256(path) if path.is_file() else None,
                }
            )
        request = work / "request.json"
        response = work / "response.json"
        request.write_text(json.dumps({"images": items, "languages": list(languages)}))
        resource = files("source_ingestion").joinpath("native/vision_ocr.swift")
        with as_file(resource) as script:
            result = runner(
                [
                    "swift",
                    "-module-cache-path",
                    str(work / "module-cache"),
                    str(script),
                    str(request),
                    str(response),
                ],
                capture_output=True,
                text=True,
            )
        if result.returncode:
            raise RuntimeError(f"Vision OCR failed: {result.stderr.strip()}")
        images = json.loads(response.read_text())
        for item in items:
            value = images[item["path"]]
            value.update({"sha256": item["sha256"], "reviewed": False, "publication_text": None})
            path = within(root, item["path"])
            if item["sha256"] and (not path.is_file() or sha256(path) != item["sha256"]):
                value.update(status="failed", text="", error="Image changed while OCR ran")
        payload = {
            "schema_version": 1,
            "engine": "macOS Vision",
            "languages": list(languages),
            "images": images,
        }
        write_json(output, payload)
        return payload
