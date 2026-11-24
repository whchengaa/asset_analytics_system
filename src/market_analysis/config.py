"""Validated report settings and indicator warm-up windows."""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import pandas as pd
from .constants import RSI_PERIOD
from .paths import CACHE_DIR, OUTPUT_DIR


@dataclass
class ReportConfig:
    timeframe: str = "daily"
    export_timeframes: tuple[str, ...] = ("daily",)
    display_months: int | None = 6
    display_years: int | None = None  # optional legacy override
    display_start: str | None = None
    ma_windows: tuple[int, ...] = (200, 150, 50, 20, 10)
    show_bollinger: bool = True
    bb_window: int = 20
    bb_std: float = 2.0
    bb_ddof: int = 0
    volume_ma_window: int = 50
    price_basis: str = "adjusted"  # or provider_close (Yahoo Close is split-adjusted)
    data_mode: str = "update"
    cache_format: str = "parquet"
    cache_dir: Path = CACHE_DIR
    output_dir: Path = OUTPUT_DIR
    overlap_days: int = 14
    full_refresh_days: int = 30
    metadata_refresh_days: int = 30
    valuation_refresh_hours: float = 24
    retry_stale_minutes: int = 60
    close_delay_minutes: int = 60
    download_threads: int = 6
    download_batch_size: int = 25
    max_attempts: int = 3
    timeout: float = 20
    retry_delay: float = 3
    chart_type: str = "candlestick"
    price_scale: str = "linear"
    show_volume: bool = True
    chart_series_cache: bool = False
    chart_workers: int = 1
    output_mode: str = "report"  # images_csv overrides PDF/PNG/HTML flags
    export_pdf: bool = True
    pdf_charts_per_page: int = 1  # 1 (existing layout), 9 (3x3), or 12 (4x3)
    export_png: bool = False
    export_html: bool = False
    snapshot_data: bool = False
    as_of: str | None = None
    fetch_start: str | None = None
    extended_quotes: bool = True
    stagger_full_refresh: bool = False
    metadata_source: str = "info"
    quarantine_invalid_rows: bool = False
    prefetch_history_for_metadata: bool = False
    maximum_history: bool = False

    def __post_init__(self):
        if type(self.chart_workers) is not int or not 1 <= self.chart_workers <= 4:
            raise ValueError("Chart workers must be an integer between one and four")
        if not isinstance(self.chart_series_cache, bool):
            raise ValueError("chart_series_cache must be true or false")
        if self.metadata_source not in {"info", "history"}:
            raise ValueError("metadata_source must be info or history")
        self.cache_dir, self.output_dir = Path(self.cache_dir), Path(self.output_dir)
        self.ma_windows = tuple(dict.fromkeys(self.ma_windows))
        self.export_timeframes = tuple(dict.fromkeys(self.export_timeframes))
        for value in (self.timeframe, *self.export_timeframes):
            if value not in {"daily", "weekly"}:
                raise ValueError("Timeframe must be daily or weekly.")
        if not self.ma_windows or any(not isinstance(w, int) or w < 1 for w in self.ma_windows):
            raise ValueError("MA windows must be positive integers.")
        if self.bb_window < 2 or not 0 <= self.bb_ddof < self.bb_window or self.bb_std <= 0:
            raise ValueError("Invalid Bollinger parameters.")
        if not isinstance(self.show_bollinger, bool):
            raise ValueError("show_bollinger must be True or False.")
        if not math.isfinite(self.valuation_refresh_hours) or self.valuation_refresh_hours <= 0:
            raise ValueError("valuation_refresh_hours must be positive and finite.")
        if not isinstance(self.volume_ma_window, int) or self.volume_ma_window < 1:
            raise ValueError("volume_ma_window must be a positive integer.")
        if self.display_years is not None:
            if not isinstance(self.display_years, int) or self.display_years < 1:
                raise ValueError("display_years must be a positive integer or None.")
            self.display_months = None
        elif not isinstance(self.display_months, int) or self.display_months < 1:
            raise ValueError("display_months must be a positive integer.")
        if self.data_mode not in {"update", "cache_only", "full_refresh"}:
            raise ValueError("Invalid data_mode.")
        if self.cache_format not in {"csv", "parquet"}:
            raise ValueError("cache_format must be csv or parquet.")
        if self.price_basis not in {"adjusted", "provider_close"}:
            raise ValueError("Invalid price_basis.")
        if self.chart_type not in {"line", "candlestick"} or self.price_scale not in {"linear", "log"}:
            raise ValueError("Invalid chart type or price scale.")
        if self.output_mode not in {"report", "images_csv"}:
            raise ValueError("output_mode must be report or images_csv.")
        if type(self.pdf_charts_per_page) is not int or self.pdf_charts_per_page not in {1, 9, 12}:
            raise ValueError("pdf_charts_per_page must be 1, 9, or 12.")
        if (
            min(
                self.download_threads,
                self.download_batch_size,
                self.metadata_refresh_days,
                self.max_attempts,
                self.overlap_days,
                self.full_refresh_days,
            )
            < 1
        ):
            raise ValueError("History, concurrency, retry and refresh settings must be positive.")
        if min(self.close_delay_minutes, self.retry_stale_minutes, self.retry_delay) < 0:
            raise ValueError("Delay settings cannot be negative.")

    @property
    def timeframes(self):
        return tuple(dict.fromkeys((self.timeframe, *self.export_timeframes)))

    def chart_start(self, now):
        if self.display_start:
            value = pd.Timestamp(self.display_start).tz_localize(None).normalize()
            if value > now.tz_convert("Asia/Hong_Kong").tz_localize(None).normalize():
                raise ValueError("display_start cannot be in the future.")
            return value
        offset = (
            pd.DateOffset(years=self.display_years)
            if self.display_years is not None
            else pd.DateOffset(months=self.display_months)
        )
        return now.tz_convert("Asia/Hong_Kong").tz_localize(None).normalize() - offset

    def history_start(self, now):
        if self.fetch_start:
            return pd.Timestamp(self.fetch_start).normalize()
        longest = max(
            *self.ma_windows,
            self.volume_ma_window,
            RSI_PERIOD + 1,
            self.bb_window if self.show_bollinger else 0,
        )
        # Extra buffer covers holidays and empty trading weeks; actual coverage is reported.
        warmup = (
            pd.Timedelta(weeks=math.ceil(longest * 1.3))
            if "weekly" in self.timeframes
            else pd.Timedelta(days=longest * 2 + 30)
        )
        return min(
            self.chart_start(now) - warmup, now.tz_localize(None).normalize() - pd.Timedelta(weeks=53)
        ).normalize()
