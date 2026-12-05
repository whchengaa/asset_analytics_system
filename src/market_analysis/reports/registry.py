"""Discover and run saved report recipes without import-time side effects."""
from importlib import import_module
from pathlib import Path
import sys


def list_recipes():
    folder = Path(__file__).parent / "recipes"
    return sorted(
        ".".join(p.relative_to(folder).with_suffix("").parts)
        for p in folder.rglob("*.py")
        if p.stem not in {"__init__", "report_content"}
    )


def run_recipe(name, arguments=()):
    if name not in list_recipes():
        raise ValueError(f"Unknown report recipe: {name}")
    module = import_module("market_analysis.reports.recipes." + name)
    before = sys.argv
    try:
        sys.argv = [f"market-analysis recipe {name}", *arguments]
        result = module.main()
        from ..assets import consolidate_assets

        if name != "refresh_report_valuations":
            consolidate_assets()
        return result if isinstance(result, int) else 0
    finally:
        sys.argv = before
