"""Versioned rules and storage locations for local discovery runs."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import tomllib

from ..config import ReportConfig
from ..paths import PROJECT_DIR, run_root

SCHEMA = 1
RULE_VERSION = "discovery-2"
HORIZONS = ("week", "month", "six_months", "year")
TRADE_ASSETS = {"stock", "etf", "crypto"}


@dataclass(frozen=True)
class Settings:
    root: Path
    rules: dict
    config_sha256: str

    def __post_init__(self):
        object.__setattr__(self, "root", self.root.resolve())

    @property
    def data(self):
        return self.root / "data/discovery"

    @property
    def runs(self):
        return run_root("discovery", self.root)

    @property
    def prices(self):
        return ReportConfig(cache_dir=self.root / "data/market_cache", data_mode="cache_only",
                            close_delay_minutes=self.rules["close_delay_minutes"])

    def __getitem__(self, name):
        return self.rules[name]


def load_settings(path=None, *, root=PROJECT_DIR):
    contents = Path(path or root / "config/discovery.toml").read_bytes()
    rules = tomllib.loads(contents.decode())
    if not 0 < rules["coverage"] <= 1 or rules["min_issuers"] < 2:
        raise ValueError("Invalid discovery group coverage")
    if rules["correlation_windows"] != [60, 126, 252]:
        raise ValueError("Discovery uses 60, 126 and 252 observations for grouping and change comparisons")
    if any(len(rules[key]) != 6 or sorted(set(rules[key])) != rules[key]
           for key in ("stock_windows", "crypto_windows")):
        raise ValueError("Supply six ascending unique return windows per asset family")
    if any(rules[key] <= 0 for key in ("batch_size", "workers", "history_sessions", "pair_block")):
        raise ValueError("Discovery bounds must be positive")
    if rules["screening_cost_bps"] not in rules["cost_bps"]:
        raise ValueError("Include the screening cost in cost_bps")
    if not 0 < rules["minimum_peer_move"] < 1 or any(not 0 < x < 1 for x in rules["peer_move_sensitivity"]):
        raise ValueError("Peer move thresholds use positive fractional returns")
    if not 0 <= rules["cap_dated_quote_match_relative"] <= .01:
        raise ValueError("Dated quote price tolerance must be between 0 and 1%")
    return Settings(root, rules, hashlib.sha256(contents).hexdigest())
