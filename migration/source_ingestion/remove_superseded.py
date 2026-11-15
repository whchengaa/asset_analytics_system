"""Remove ONLY the checksummed backed-up scripts after replacement validation."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tarfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    project = here.parents[1]
    root = project.parent
    rows = json.loads((here / "relocation.json").read_text())
    with tarfile.open(here / "original_scripts.tar.gz") as archive:
        for row in rows:
            if hashlib.sha256(archive.extractfile(row["original"]).read()).hexdigest() != row["sha256"]:
                raise ValueError(f"Backup mismatch: {row['original']}")
            path = root / row["original"]
            if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
                raise ValueError(f"Original changed during migration: {path}")
            if not all((project / name).is_file() for name in row["replacements"]):
                raise ValueError(f"Replacement missing: {row['original']}")
    if args.apply:
        for row in rows:
            (root / row["original"]).unlink(missing_ok=True)
        for directory in sorted({(root / row["original"]).parent for row in rows}):
            # Never remove data folders or recurse into a source archive.
            if directory.name == "scripts" and not any(directory.iterdir()):
                directory.rmdir()
    print(json.dumps({"scripts": len(rows), "removed": args.apply}))


if __name__ == "__main__":
    main()
