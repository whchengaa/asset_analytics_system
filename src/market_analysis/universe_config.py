"""Strict configuration for maintained market-data universes."""

from dataclasses import dataclass, field, fields, asdict
from pathlib import Path
import math
import re
import tomllib

from .constants import MARKETS
from .paths import CONFIG_DIR


def symbols(values):
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ValueError("symbols must be a list of Yahoo symbol strings")
    result = []
    for value in values:
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^=\-]*", value):
            raise ValueError(f"Invalid Yahoo symbol: {value!r}")
        if value not in result:
            result.append(value)
    return result


@dataclass
class History:
    years: int = 10
    interval: str = "1d"
    overlap_days: int = 14
    close_delay_minutes: int = 60


@dataclass
class Discovery:
    refresh_hours: float = 24.0
    allow_stale_sources: bool = False


@dataclass
class Download:
    workers: int = 1
    batch_size: int = 10
    max_backfill_symbols_per_run: int = 50
    max_attempts: int = 3
    timeout_seconds: float = 20.0
    retry_backoff_seconds: float = 5.0
    failed_symbol_cooldown_hours: float = 24.0
    quarantine_invalid_rows: bool = True


@dataclass
class RateLimit:
    min_request_interval_seconds: float = 2.0
    request_jitter_seconds: float = 1.0
    max_requests_per_run: int = 500
    stop_on_rate_limit: bool = True
    cooldown_minutes: float = 10.0
    max_cooldown_minutes: float = 10.0


@dataclass
class Calibration:
    enabled: bool = False
    worker_candidates: list = field(default_factory=lambda: [1, 2, 3])
    sample_symbols: int = 10
    repeats: int = 2
    max_requests: int = 150
    minimum_throughput_gain_percent: float = 10.0


@dataclass
class Selection:
    include_symbols: list = field(default_factory=list)
    exclude_symbols: list = field(default_factory=list)


@dataclass
class Group:
    enabled: bool = True
    market: str = ""
    asset_type: str = ""
    mode: str = "list"
    symbols: list = field(default_factory=list)
    include_adrs: bool = True
    include_reits: bool = True
    include_preferred: bool = False


@dataclass
class UniverseConfig:
    history: History = field(default_factory=History)
    discovery: Discovery = field(default_factory=Discovery)
    download: Download = field(default_factory=Download)
    rate_limit: RateLimit = field(default_factory=RateLimit)
    calibration: Calibration = field(default_factory=Calibration)
    selection: Selection = field(default_factory=Selection)
    groups: dict = field(default_factory=dict)
    schema_version: int = 1
    registry_name: str = "latest"

    def snapshot(self):
        data = asdict(self)
        if self.registry_name == "latest":
            data.pop("registry_name")
        return data

    def registry_path(self, root):
        return Path(root) / "data/universe/registry" / (self.registry_name + ".json")


def _section(cls, value):
    if not isinstance(value, dict):
        raise ValueError(f"{cls.__name__} must be a TOML table")
    allowed = {f.name for f in fields(cls)}
    if set(value) - allowed:
        raise ValueError(f"Unknown {cls.__name__} settings: {sorted(set(value) - allowed)}")
    defaults = cls()
    for key, val in value.items():
        default = getattr(defaults, key)
        if isinstance(default, bool):
            valid = type(val) is bool
        elif isinstance(default, int):
            valid = type(val) is int
        elif isinstance(default, float):
            valid = type(val) in (int, float) and math.isfinite(val)
        elif isinstance(default, str):
            valid = isinstance(val, str)
        else:
            valid = isinstance(val, list)
        if not valid:
            raise ValueError(f"Invalid type for {cls.__name__}.{key}")
    return cls(**value)


def load_universe_config(path=CONFIG_DIR / "universe.toml", groups=None):
    with Path(path).open("rb") as stream:
        raw = tomllib.load(stream)
    allowed = {f.name for f in fields(UniverseConfig)}
    if (
        set(raw) - allowed
        or type(raw.get("schema_version", 1)) is not int
        or raw.get("schema_version", 1) != 1
    ):
        raise ValueError("Unknown universe settings or unsupported schema_version")
    registry_name = raw.get("registry_name", "latest")
    if not isinstance(registry_name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", registry_name):
        raise ValueError("registry_name must contain only letters, digits, underscores or hyphens")
    config = UniverseConfig(
        registry_name=registry_name,
        **{
            name: _section(cls, raw.get(name, {}))
            for name, cls in (
                ("history", History),
                ("discovery", Discovery),
                ("download", Download),
                ("rate_limit", RateLimit),
                ("calibration", Calibration),
                ("selection", Selection),
            )
        }
    )
    for section in (config.history, config.discovery, config.download, config.rate_limit, config.calibration):
        for name, value in asdict(section).items():
            if type(value) in (int, float):
                nonnegative = name in {
                    "close_delay_minutes",
                    "retry_backoff_seconds",
                    "request_jitter_seconds",
                    "minimum_throughput_gain_percent",
                }
                if not math.isfinite(value) or (value < 0 if nonnegative else value <= 0):
                    raise ValueError(f"Invalid {name}: {value}")
    if config.history.interval != "1d":
        raise ValueError("Only completed daily observations (interval=1d) are supported")
    if not config.rate_limit.stop_on_rate_limit:
        raise ValueError("stop_on_rate_limit must remain true")
    if config.rate_limit.max_cooldown_minutes < config.rate_limit.cooldown_minutes:
        raise ValueError("max_cooldown_minutes must be >= cooldown_minutes")
    if not 0 <= config.calibration.minimum_throughput_gain_percent < 100:
        raise ValueError("Calibration tolerance must be between 0 and 100")
    if not config.calibration.worker_candidates or any(
        type(v) is not int or v < 1 or v > 3 for v in config.calibration.worker_candidates
    ):
        raise ValueError("Calibration worker_candidates must contain integers from 1 to 3")
    config.selection.include_symbols = symbols(config.selection.include_symbols)
    config.selection.exclude_symbols = symbols(config.selection.exclude_symbols)
    definitions = raw.get("groups", {})
    if not isinstance(definitions, dict):
        raise ValueError("groups must be a TOML table")
    if groups is not None and set(groups) - set(definitions):
        raise ValueError(f"Unknown groups: {sorted(set(groups) - set(definitions))}")
    for name, value in definitions.items():
        group = _section(Group, value)
        group.symbols = symbols(group.symbols)
        if group.market not in {*MARKETS, "FX"}:
            raise ValueError(f"{name}: unsupported market {group.market!r}")
        if group.asset_type not in {"equity", "etf", "fx", "crypto", "sovereign_yield"}:
            raise ValueError(f"{name}: unsupported asset_type")
        if group.asset_type in {"equity", "etf"} and group.market not in {
            "US",
            "HK",
            "SH",
            "SZ",
            "TW",
            "JP",
            "KR",
            "FR",
        }:
            raise ValueError(f"{name}: unsupported equity/ETF market")
        if group.asset_type != "equity" and set(value) & {
            "include_adrs",
            "include_reits",
            "include_preferred",
        }:
            raise ValueError(f"{name}: equity filters only apply to equity groups")
        if (
            group.asset_type in {"fx", "crypto"}
            and group.market != {"fx": "FX", "crypto": "CRYPTO"}[group.asset_type]
        ):
            raise ValueError(f"{name}: asset type and market disagree")
        if group.asset_type == "sovereign_yield" and (
            group.market != "US" or set(group.symbols) - {"^IRX", "^FVX", "^TNX", "^TYX"}
        ):
            raise ValueError(f"{name}: only the four configured US yield benchmarks are supported")
        if group.mode not in {"list", "all_listed"}:
            raise ValueError(f"{name}: mode must be list or all_listed")
        if group.mode == "all_listed" and (
            group.symbols or not (
                group.market in {"US", "HK", "TW", "KR", "JP"} and group.asset_type in {"equity", "etf"}
                or group.market in {"SH", "SZ"} and group.asset_type == "equity"
            )
        ):
            raise ValueError(f"{name}: all_listed requires a supported adapter and no symbols "
                             "(US/HK/TW/KR/JP equity or ETF, SH/SZ equity)")
        if group.mode == "list" and not group.symbols:
            raise ValueError(f"{name}: list mode requires symbols")
        if groups is not None:
            group.enabled = name in groups
        config.groups[name] = group
    return config
