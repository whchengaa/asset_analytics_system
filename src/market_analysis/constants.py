"""Shared market, price-schema and category definitions."""
from __future__ import annotations

import re


PRICE_COLUMNS = ["Open", "High", "Low", "Close", "Adj Close"]


DATA_COLUMNS = PRICE_COLUMNS + ["Volume", "Dividends", "Stock Splits"]


SCHEMA_VERSION = 1


EXTENDED_BAR_INTERVAL = "5m"


RSI_PERIOD = 14
YIELD_SYMBOLS = frozenset({"^IRX", "^FVX", "^TNX", "^TYX"})


CATEGORY_ORDER = (
    "Macro",
    "Commodity",
    "Crypto",
    "BigTech",
    "Memory",
    "Optic",
    "CPU/GPU",
    "AI Server",
    "NeoCloud",
    "Packaging",
    "Power Semi",
    "Semi Equipment",
    "Semi Material",
    "SaaS",
    "RoboticC",
    "Robotic Data",
    "Robotic",
    "Power Equipment",
    "Power Plant",
    "Cell",
    "Space",
    "Other AI",
    "Other",
)


MARKETS = {
    "US": ("XNYS", "America/New_York"),
    "HK": ("XHKG", "Asia/Hong_Kong"),
    "SH": ("XSHG", "Asia/Shanghai"),
    "SZ": ("XSHE", "Asia/Shanghai"),
    "TW": ("XTAI", "Asia/Taipei"),
    "JP": ("XTKS", "Asia/Tokyo"),
    "KR": ("XKRX", "Asia/Seoul"),
    "FR": ("XPAR", "Europe/Paris"),
    "US_FUTURES": ("CMES", "America/Chicago"),
    "CBOE": ("XCBF", "America/Chicago"),
    "CRYPTO": (None, "UTC"),
    "FX": (None, "UTC"),
}


def category_key(category):
    """Match categories consistently in sorting and PDF section grouping."""
    return re.sub(r"[^a-z0-9]", "", category.casefold())


def ordered_instruments(instruments):
    """Apply the shared category sequence, retaining input order within a category.

    Case, spaces and punctuation do not affect category matching. Unlisted or
    empty categories follow the named categories, in their original input order.
    """
    ranks = {category_key(category): rank for rank, category in enumerate(CATEGORY_ORDER)}
    return sorted(instruments, key=lambda item: ranks.get(category_key(item.category), len(ranks)))
