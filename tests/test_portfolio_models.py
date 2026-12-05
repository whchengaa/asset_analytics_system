"""Dated attribution and model-risk fixtures with hand-calculated active return and variance."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np
import pandas as pd

from market_analysis.backtesting.config import load_settings
from market_analysis.backtesting.models import load_models, modeled_analytics
from market_analysis.paths import PROJECT_DIR


DATES = pd.date_range("2024-01-02T21:00Z", periods=3)
START, END, NEXT = DATES


def examples():
    interval = {
        "start": START.isoformat(),
        "end": END.isoformat(),
        "weights_available_at": START.isoformat(),
        "returns_available_at": END.isoformat(),
        "constituents": [
            {"symbol": "A", "sector": "Technology", "weight": 0.5, "return": 0.08},
            {"symbol": "B", "sector": "Utilities", "weight": 0.5, "return": 0.0},
        ],
    }
    factor = {
        "model_id": "fixture-v1",
        "effective_at": START.isoformat(),
        "available_at": START.isoformat(),
        "valid_until": END.isoformat(),
        "factors": ["Market", "Style"],
        "annual_covariance": [[0.04, 0.01], [0.01, 0.09]],
        "securities": {
            "A": {"loadings": [1.0, 0.0], "annual_specific_variance": 0.01},
            "B": {"loadings": [0.0, 1.0], "annual_specific_variance": 0.04},
        },
    }
    return {
        "benchmark_periods": {
            "schema": 1,
            "base_currency": "USD",
            "source": "synthetic hand calculation",
            "benchmark": "TEST",
            "return_basis": "cash_total_return",
            "records": [interval],
        },
        "factor_models": {
            "schema": 1,
            "base_currency": "USD",
            "source": "synthetic hand calculation",
            "records": [factor],
        },
    }


def tables():
    return {
        "daily_reconciliation": [
            {"at": t, "nav": value, "cash": 10.0, "status": "reconciled", "stale_positions": 0}
            for t, value in zip(DATES, [100.0, 106.0, 106.0])
        ],
        "daily_contributions": [{"at": END, "symbol": "A", "net_pnl": 6.0}],
        "holdings": [
            {"at": t, "symbol": ticker, "market_value": value}
            for t, a in zip(DATES, [60.0, 66.0, 66.0])
            for ticker, value in (("A", a), ("B", 30.0))
        ],
        "equity": [
            {"at": t, "benchmark": v, "benchmark_stale": False} for t, v in zip(DATES, [100.0, 104.0, 104.0])
        ],
    }


class OptionalPortfolioModelTests(TestCase):
    def load(self, payload, cutoff=NEXT):
        (PROJECT_DIR / "tmp").mkdir(exist_ok=True)
        with TemporaryDirectory(dir=PROJECT_DIR / "tmp") as work:
            directory = Path(work)
            cfg = directory / "portfolio.toml"
            paths = {
                key: (directory / (key + ".json")).relative_to(PROJECT_DIR).as_posix() for key in payload
            }
            for key, path in paths.items():
                (PROJECT_DIR / path).write_text(json.dumps(payload[key]))
            preset = (
                (PROJECT_DIR / "config/backtests/portfolio_performance.toml")
                .read_text()
                .replace('benchmark = "SPY"', 'benchmark = "TEST"')
            )
            cfg.write_text(
                preset
                + "\n[analytics_inputs]\n"
                + "\n".join(f'{key} = "{path}"' for key, path in paths.items())
            )
            raw = load_settings("backtest", str(cfg)).raw
            raw["analytics_evidence"] = load_models(raw, cutoff)
            return raw

    def test_attribution_and_euler_risk(self):
        computed = modeled_analytics(tables(), self.load(examples()))
        first, missing = computed["sector_attribution_checks"]
        self.assertEqual(first["status"], "reconciled")
        self.assertAlmostEqual(first["allocation"], 0.008)
        self.assertAlmostEqual(first["selection"], 0.01)
        self.assertAlmostEqual(first["interaction"], 0.002)
        self.assertAlmostEqual(first["active_return"], 0.02)
        self.assertAlmostEqual(first["residual"], 0.0)
        self.assertEqual(missing["status"], "no_eligible_benchmark_period")
        risk = computed["factor_risk_checks"][0]
        self.assertEqual(risk["status"], "reconciled")
        # Exposures .6/.3; two independent specific terms of .0036 each.
        self.assertAlmostEqual(risk["annual_portfolio_volatility"], np.sqrt(0.0333))
        rows = [r for r in computed["factor_risk"] if r["at"] == START]
        np.testing.assert_allclose([r["variance_contribution"] for r in rows], [0.0162, 0.0099, 0.0072])
        self.assertAlmostEqual(sum(r["volatility_contribution"] for r in rows), np.sqrt(0.0333))
        self.assertEqual(computed["factor_risk_checks"][-1]["status"], "no_eligible_model")

    def test_coverage_exclusions_and_future_revisions(self):
        data = examples()
        future = deepcopy(data["benchmark_periods"]["records"][0])
        future.update(weights_available_at=NEXT.isoformat(), returns_available_at=NEXT.isoformat())
        future["constituents"][0]["return"] = 4
        data["benchmark_periods"]["records"].append(future)
        model = data["factor_models"]["records"][0]
        model["available_at"] = END.isoformat()
        del model["securities"]["B"]
        sectors = data["benchmark_periods"]["records"][0]["constituents"]
        sectors[0]["sector"] = ""
        result = modeled_analytics(tables(), self.load(data))
        self.assertEqual(result["sector_attribution_checks"][0]["status"], "unmapped_sector")
        self.assertEqual(result["factor_risk_checks"][0]["status"], "no_eligible_model")
        partial = result["factor_risk_checks"][1]
        self.assertEqual(partial["status"], "partial_coverage")
        self.assertIsNone(partial["annual_portfolio_volatility"])
        self.assertEqual(partial["unmapped_symbols"], "B")
        self.assertAlmostEqual(partial["invested_weight_covered"], 66 / 96)
        sectors[1]["weight"] = 0.4
        self.assertEqual(
            modeled_analytics(tables(), self.load(data))["sector_attribution_checks"][0]["status"],
            "incomplete_benchmark_weights",
        )
        sectors[1]["weight"] = 0.5
        sectors[1]["return"] = -0.02
        result = modeled_analytics(tables(), self.load(data))["sector_attribution_checks"][0]
        self.assertEqual(result["status"], "benchmark_return_mismatch")
        self.assertAlmostEqual(result["benchmark_return_gap"], -0.01)
        self.assertAlmostEqual(result["residual"], 0.0)
        self.assertEqual(modeled_analytics(tables(), {}), {})

    def test_invalid_model_and_entry_day_contribution(self):
        data = examples()
        data["factor_models"]["records"][0]["annual_covariance"] = [[0.01, 1.0], [1.0, 0.01]]
        with self.assertRaisesRegex(ValueError, "positive semidefinite"):
            self.load(data)
        data = examples()
        snapshots = tables()
        snapshots["daily_reconciliation"][0]["cash"] = 100.0
        snapshots["holdings"] = [r for r in snapshots["holdings"] if r["at"] != START]
        result = modeled_analytics(snapshots, self.load(data))["sector_attribution_checks"][0]
        self.assertAlmostEqual(result["intraday_entry"], 0.06)
        self.assertAlmostEqual(result["allocation"], -0.04)
        self.assertEqual(result["status"], "reconciled")
        self.assertAlmostEqual(result["residual"], 0.0)
