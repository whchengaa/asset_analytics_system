"""Market analysis: a shared price cache, chart engine and report workflows."""
import os
from pathlib import Path
import tempfile

os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "market_report_mpl"))

from .constants import CATEGORY_ORDER, RSI_PERIOD, category_key, ordered_instruments
from .config import ReportConfig
from .calendars import MarketClock, utc_timestamp
from .cache import CacheStore
from .provider import YahooProvider
from .instruments import (
    Instrument,
    load_watchlist,
    watchlist_rows,
    notebook_watchlist,
    instrument_from_yahoo,
    resolve_watchlist,
)
from .prices import (
    normalise_daily,
    split_price_block,
    repair_split_prices,
    price_frame,
    weekly_bars,
    relative_strength_index,
    add_indicators,
    distance_percent,
    merge_daily,
    adjustment_changed,
)
from .utils import atomic_json, package_versions
from .engine import FetchRequest, MarketReport
from .tables import style_summary

__version__ = "1.0.0"
