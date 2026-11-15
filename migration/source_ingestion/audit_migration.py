"""Read-only preservation audit, plus an explicit one-time baseline/backup step."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import tarfile

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
ROOT = PROJECT.parent
SOURCES = (
    "Citrini_substack",
    "feedly",
    "Gaetano_substack",
    "lok_patreon",
    "macro_investment_tweets",
    "reddit",
    "SemiAnalysis_substack",
    "serenity_tweets",
    "tech_investment_2_tweets",
    "tech_investment_tweets",
)
SCRIPT_EXTENSIONS = {
    ".py",
    ".ipynb",
    ".sh",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".swift",
    ".command",
    ".zsh",
    ".bash",
    ".applescript",
    ".scpt",
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def snapshot():
    rows = {}
    roots = [ROOT / name for name in SOURCES]
    roots += [
        PROJECT / name
        for name in ("src/market_analysis", "config", "data", "charts", "tests")
    ]
    for folder in roots:
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if "source_ingestion" in path.parts or path.name == "sources.toml":
                continue
            rows[str(path.relative_to(ROOT))] = {
                "sha256": digest(path),
                "bytes": path.stat().st_size,
                "symlink": str(path.readlink()) if path.is_symlink() else None,
            }
    return rows


def baseline():
    target = HERE / "baseline.json"
    if target.exists():
        raise SystemExit("Baseline already exists; refusing to replace it")
    rows = snapshot()
    scripts = []
    for name, row in rows.items():
        path = ROOT / name
        if name.split("/")[0] not in SOURCES or path.suffix not in SCRIPT_EXTENSIONS:
            continue
        functions, imports = [], []
        if path.suffix == ".py":
            source = path.read_text()
            tree = ast.parse(source)
            functions = [
                n.name
                for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            ]
            imports = [
                ast.get_source_segment(source, n)
                for n in tree.body
                if isinstance(n, (ast.Import, ast.ImportFrom))
            ]
        scripts.append({"path": name, **row, "functions": functions, "imports": imports})
    with tarfile.open(HERE / "original_scripts.tar.gz", "w:gz") as archive:
        for row in scripts:
            archive.add(ROOT / row["path"], arcname=row["path"])
    target.write_text(json.dumps(rows, indent=2) + "\n")
    (HERE / "inventory.json").write_text(json.dumps(scripts, indent=2) + "\n")
    print(
        json.dumps(
            {
                "protected_files": len(rows),
                "scripts": len(scripts),
                "backup": str(HERE / "original_scripts.tar.gz"),
            }
        )
    )


def verify():
    before = json.loads((HERE / "baseline.json").read_text())
    scripts = {r["path"] for r in json.loads((HERE / "inventory.json").read_text())}
    changes, missing, removed, unchanged = [], [], [], 0
    for name, row in before.items():
        folder, _, relative = name.partition("/")
        path = PROJECT / relative if folder == "python_scripts" else ROOT / name
        if not path.exists():
            (removed if name in scripts else missing).append(name)
        elif (
            digest(path) != row["sha256"]
            or (str(path.readlink()) if path.is_symlink() else None) != row["symlink"]
        ):
            changes.append(name)
        else:
            unchanged += 1
    backup_errors = []
    with tarfile.open(HERE / "original_scripts.tar.gz") as archive:
        for name in scripts:
            if hashlib.sha256(archive.extractfile(name).read()).hexdigest() != before[name]["sha256"]:
                backup_errors.append(name)
    result = {
        "unchanged_files": unchanged,
        "removed_scripts": removed,
        "changed_files": changes,
        "missing_files": missing,
        "backup_errors": backup_errors,
    }
    print(json.dumps(result, indent=2))
    return bool(changes or missing or backup_errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["baseline", "verify"])
    args = parser.parse_args()
    if args.action == "baseline":
        baseline()
    else:
        raise SystemExit(verify())
