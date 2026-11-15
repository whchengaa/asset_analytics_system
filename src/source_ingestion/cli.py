"""source-ingestion: saved captures -> media/OCR -> source-linked Markdown."""

from __future__ import annotations

import argparse
from dataclasses import replace
from importlib.resources import files
import json
from pathlib import Path
import sys

from .config import load_sources
from .manifests import read_manifest
from .media import download_manifest
from .ocr import run_ocr
from .paths import write_json
from .validation import inspect_source, validate
from . import workflows


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument(
        "--config", help="sources.toml path; otherwise SOURCE_INGESTION_CONFIG or checkout discovery"
    )
    commands = root.add_subparsers(dest="command", required=True)
    sources = commands.add_parser("sources", help="Inspect source destinations and cutoffs")
    sub = sources.add_subparsers(dest="source_action", required=True)
    sub.add_parser("list")
    sub.add_parser("inspect").add_argument("--source", required=True)
    resources = commands.add_parser("resources", help="Locate packaged browser/Swift helpers")
    resources.add_argument("--json", action="store_true")
    for name in ("prepare", "download", "ocr", "export", "validate", "process"):
        command = commands.add_parser(name)
        command.add_argument("--source", required=True)
        command.add_argument(
            "--source-root", type=Path, help="Explicit archive-root override for replay/testing"
        )
        command.add_argument("--output", type=Path)
        if name in {"download", "ocr"}:
            command.add_argument("--manifest", type=Path, required=True)
            command.add_argument(
                "--format",
                default="auto",
                choices=["auto", "json", "tsv-header", "tsv-url-path", "tsv-path-url"],
            )
        else:
            command.add_argument("--input", type=Path, required=True)
            command.add_argument("--manifest", type=Path)
            command.add_argument("--cutoff", help="Exclusive ISO timestamp with timezone; filters records")
            command.add_argument("--through", help="Inclusive ISO timestamp with timezone; filters records")
            command.add_argument(
                "--saved-status-dir", type=Path, help="Enrich legacy records using already-saved HTML only"
            )
            command.add_argument(
                "--allow-partial",
                action="store_true",
                help="Return 0 for explicitly disclosed coverage/media gaps; structural errors still fail",
            )
        if name == "prepare":
            command.add_argument("--manifest-output", type=Path)
        elif name == "download":
            command.add_argument("--workers", type=int)
        elif name == "ocr":
            command.add_argument("--languages", nargs="+")
        elif name == "export":
            command.add_argument("--ocr-input", type=Path)
        elif name == "validate":
            command.add_argument("--markdown", type=Path)
        elif name == "process":
            command.add_argument(
                "--work-dir", type=Path, help="New directory for intermediate captures and validation"
            )
            command.add_argument(
                "--download", action="store_true", help="Explicitly enable media network requests"
            )
            command.add_argument("--ocr", action="store_true")
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "resources":
            result = {
                name: str(files("source_ingestion").joinpath(name))
                for name in (
                    "browser/twitter_list.mjs",
                    "browser/twitter_detail.mjs",
                    "browser/reddit_list.mjs",
                    "browser/reddit_detail.mjs",
                    "native/vision_ocr.swift",
                )
            }
        else:
            sources = load_sources(args.config)
            if args.command == "sources" and args.source_action == "list":
                result = [
                    {
                        "id": s.id,
                        "kind": s.kind,
                        "root": str(s.root),
                        "operations": ["prepare", "download", "ocr", "export", "validate", "process"]
                        if s.supported
                        else ["inspect", "download", "ocr"],
                        "browser_collection": "requires Codex built-in browser session",
                    }
                    for s in sources.values()
                ]
            else:
                if args.source not in sources:
                    raise ValueError(f"Unknown source: {args.source}; run sources list")
                source = sources[args.source]
                if getattr(args, "source_root", None):
                    source = replace(source, root=args.source_root.resolve())
                if args.command == "sources":
                    result = inspect_source(source)
                elif args.command in {"download", "ocr"}:
                    entries = read_manifest(args.manifest, source, format=args.format)
                    if args.command == "download":
                        output = args.output or args.manifest.with_name(
                            args.manifest.stem + ".download-results.json"
                        )
                        if output.resolve() == args.manifest.resolve():
                            raise ValueError("Download results must not overwrite the input manifest")
                        settings = source.download.copy()
                        if args.workers is not None:
                            settings["workers"] = args.workers
                        result = download_manifest(entries, source.root, output=output, **settings)
                        result = {
                            "output": str(output),
                            "assets": len(entries),
                            "failed": result["failed"],
                            "pending": result["pending"],
                        }
                    else:
                        output = args.output or args.manifest.with_name(args.manifest.stem + ".ocr.json")
                        result = run_ocr(
                            entries,
                            source.root,
                            output,
                            languages=args.languages or source.options.get("ocr_languages", []),
                        )
                        result = {
                            "output": str(output),
                            "images": len(result["images"]),
                            "failed": sum(
                                v["status"] in {"missing", "failed"} for v in result["images"].values()
                            ),
                            "review_required": True,
                        }
                else:
                    options = dict(
                        manifest=args.manifest,
                        cutoff=args.cutoff,
                        through=args.through,
                        saved_status_dir=args.saved_status_dir,
                    )
                    if args.command == "process":
                        result = workflows.process(
                            source,
                            args.input,
                            output=args.output,
                            work_dir=args.work_dir,
                            download=args.download,
                            ocr=args.ocr,
                            **options,
                        )
                    else:
                        capture, entries = workflows.prepare(source, args.input, **options)
                        if args.command == "prepare":
                            output = args.output or args.input.with_name(args.input.stem + ".normalized.json")
                            manifest_output = args.manifest_output or output.with_name(
                                output.stem + ".manifest.json"
                            )
                            if (
                                output.exists()
                                or manifest_output.exists()
                                or output.resolve() == manifest_output.resolve()
                            ):
                                raise ValueError("Preparation outputs must be distinct new files")
                            write_json(output, capture)
                            write_json(manifest_output, {"schema_version": 1, "assets": entries})
                            result = {
                                "output": str(output),
                                "manifest": str(manifest_output),
                                **validate(capture, source, entries),
                            }
                        elif args.command == "export":
                            output = workflows.export_path(capture, source, args.output)
                            recognized = json.loads(args.ocr_input.read_text()) if args.ocr_input else None
                            result = workflows.export(source, capture, entries, output, ocr=recognized)
                        else:
                            result = validate(capture, source, entries, markdown=args.markdown)
                            if args.output:
                                write_json(args.output, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if isinstance(result, dict):
            if result.get("errors"):
                return 2
            if (
                result.get("failed")
                or result.get("pending")
                or (result.get("warnings") and not getattr(args, "allow_partial", False))
            ):
                return 3
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"source-ingestion: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
