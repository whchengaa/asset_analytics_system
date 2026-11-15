"""Offline safeguards for crypto identity matching and narrow config updates."""

from pathlib import Path
import tempfile
import tomllib
import unittest

from market_analysis.crypto_selection import names_for, normalized, update_config, ranked_candidates


class CryptoSelectionTests(unittest.TestCase):
    def test_similar_tickers_are_not_equivalent_identities(self):
        self.assertNotIn(normalized("Skycoin USD"), names_for({"name": "Sky"}))
        self.assertNotIn(normalized("PCHAIN USD"), names_for({"name": "Pi Network"}))
        self.assertIn(normalized("Pi USD"), names_for({"name": "Pi Network"}))
        self.assertIn(normalized("BinanceCoin USD"), names_for({"name": "BNB"}))

    def test_only_crypto_array_changes_and_other_groups_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "universe.toml"
            text = '[download]\nworkers=1\n[groups.crypto]\nenabled=true\nmarket="CRYPTO"\nasset_type="crypto"\nmode="list"\nsymbols=["BTC-USD"]\n[groups.us_equities]\nenabled=true\nmarket="US"\nasset_type="equity"\nmode="list"\nsymbols=["AAPL"]\n'
            path.write_text(text)
            values = [f"COIN{i}-USD" for i in range(75)]
            update_config(path, values, "evidence.csv")
            parsed = tomllib.loads(path.read_text())
            self.assertEqual(parsed["groups"]["crypto"]["symbols"], values)
            self.assertEqual(parsed["groups"]["us_equities"], tomllib.loads(text)["groups"]["us_equities"])
            self.assertEqual(parsed["download"], {"workers": 1})

    def test_empty_duplicate_or_oversized_list_cannot_replace_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "universe.toml"
            path.write_text('[groups.crypto]\nsymbols=["BTC-USD"]\n')
            for values in ([], ["BTC-USD"] * 75, [f"COIN{i}-USD" for i in range(101)]):
                with self.assertRaises(ValueError):
                    update_config(path, values, "evidence.csv")
            self.assertEqual(path.read_text(), '[groups.crypto]\nsymbols=["BTC-USD"]\n')

    def test_overall_rank_boundary_is_applied_before_filtering_and_never_padded(self):
        coins = [dict(id=str(rank), market_cap_rank=rank) for rank in [101, 2, 100, 1, 138]]
        ranked = ranked_candidates(coins)
        self.assertEqual([coin["market_cap_rank"] for coin in ranked], [1, 2, 100])
        # Removing a stablecoin does not pull rank 101 into the eligible set.
        remaining = [coin for coin in ranked if coin["id"] != "2"]
        self.assertEqual([coin["market_cap_rank"] for coin in remaining], [1, 100])


if __name__ == "__main__":
    unittest.main()
