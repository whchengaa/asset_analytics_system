"""Shared saved-report CSV reading and presentation helpers."""
import csv
from pathlib import Path
from urllib.parse import quote


def records(path):
    with Path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def money(value):
    return f"${float(value):,.2f}"


def pct(value):
    return f"{float(value):+.2f}%"


def history_url(symbol):
    return f"https://finance.yahoo.com/quote/{quote(symbol, safe='')}/history/"
