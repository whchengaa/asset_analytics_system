"""Build a dated CoinGecko-ranked, Yahoo-verified crypto configuration.

Inputs are frozen public ranking/category snapshots and a symbol-reference CSV.
The catalog supplies candidates only: Yahoo identity and recent daily prices
must both pass before a symbol is included. All Yahoo traffic uses YahooProvider.
"""

import argparse
import csv
import json
from pathlib import Path
import re
import unicodedata

import pandas as pd

from .calendars import utc_timestamp
from .config import ReportConfig
from .network import DownloadPaused
from .paths import CONFIG_DIR
from .provider import YahooProvider
from .storage import atomic_csv
from .utils import atomic_json


ALIASES = {
    "bnb": ["BinanceCoin"],
    "leotoken": ["UNUS SED LEO"],
    "htxdao": ["HTX"],
    "gramprevtoncoin": ["Gram", "Toncoin"],
    "polexmatic": ["Polygon Ecosystem Token", "Polygon", "Polygon (prev. MATIC)"],
    "pearl": ["Pearl (pearlresearch.ai)"],
    "suntoken": ["SUN", "Sun [New]"],
    "bitcoincash": ["BitcoinCash"],
    "bittorrent": ["BitTorrent [New]", "BitTorrent (New)"],
    "hedera": ["HederaHashgraph"],
    "cronos": ["CryptocomCoin", "Crypto.com Coin"],
    "ethereumclassic": ["EthereumClassic"],
    "xdcnetwork": ["XinFinNetwork"],
    "filecoin": ["FilecoinFutures"],
    "curvedao": ["CurveDAOToken"],
    "aero": ["Aerodrome Finance"],
    "artificialsuperintelligencealliance": ["Fetch", "Fetch.ai"],
    "gate": ["GateToken"],
    "kucoin": ["KuCoin Token"],
    "cosmoshub": ["Cosmos"],
    "pinetwork": ["Pi"],
    "bitcoinsv": ["BitcoinSV"],
}


def normalized(name):
    name = str(name or "")
    name = re.sub(r"\s+USD$", "", name, flags=re.I)
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", name).lower())


def names_for(coin):
    name = normalized(coin["name"])
    return {name, *(normalized(v) for v in ALIASES.get(name, []))} - {""}


def ranked_candidates(coins):
    """The overall CoinGecko rank is a hard boundary, before exclusions."""
    return sorted(
        (
            coin
            for coin in coins
            if type(coin.get("market_cap_rank")) is int and 1 <= coin["market_cap_rank"] <= 100
        ),
        key=lambda coin: coin["market_cap_rank"],
    )


def publish(result, folder, *, apply=False, config_path=CONFIG_DIR / "universe.toml"):
    result.pop("stop_detail", None)
    result["selected"].sort(key=lambda row: row["coingecko_rank"])
    for order, row in enumerate(result["selected"], 1):
        row["selection_order"] = order
    target = folder / "coingecko_top100_filtered_yahoo.csv"
    atomic_json(folder / "coingecko_top100_filtered_yahoo.json", result)
    atomic_csv(pd.DataFrame(result["selected"]), target, index=False)
    if apply:
        update_config(config_path, [r["yahoo_symbol"] for r in result["selected"]], str(target))
    return result


def update_config(path, symbols, provenance):
    if not symbols or len(symbols) > 100 or len(set(symbols)) != len(symbols):
        raise ValueError("Require 1 to 100 distinct verified symbols; no padding below rank 100")
    text = Path(path).read_text()
    match = re.search(r"(?ms)^\[groups\.crypto\]\n.*?(?=^\[(?!groups\.crypto\])|\Z)", text)
    if not match:
        raise ValueError("Missing groups.crypto section")
    section = match.group()
    section = re.sub(
        r"(?m)^# (?:CoinGecko market-cap order;|CoinGecko overall ranks|Excludes stablecoins, yield-bearing stablecoins|Ranked snapshot and matching evidence:).*\n",
        "",
        section,
    )
    array = "symbols = [\n" + "".join(f'  "{symbol}",\n' for symbol in symbols) + "]"
    section, count = re.subn(r"(?ms)^symbols\s*=\s*\[.*?\]", array, section, count=1)
    if count != 1:
        raise ValueError("Expected one crypto symbol array")
    note = (
        f"# CoinGecko overall ranks 1-100 only; {len(symbols)} verified Yahoo USD matches after exclusions.\n"
        "# Excludes stablecoins, yield-bearing stablecoins and gold-backed tokens.\n"
        f"# Ranked snapshot and matching evidence: {provenance}\n"
    )
    section = section.replace("symbols = [", note + "symbols = [", 1)
    updated = text[: match.start()] + section + text[match.end() :]
    # Replace the file atomically without altering other groups or rate policies.
    from .listing_sources import atomic_bytes

    atomic_bytes(Path(path), updated.encode())


def build(folder, *, apply=False, config_path=CONFIG_DIR / "universe.toml"):
    folder = Path(folder)
    ranking = json.loads((folder / "coingecko_market_cap_snapshot.json").read_text())
    coins = ranked_candidates(ranking["coins"])
    if {c["market_cap_rank"] for c in coins} != set(range(1, 101)) or len(coins) != 100:
        raise ValueError("CoinGecko snapshot does not completely cover overall ranks 1-100")
    excluded = {}
    for filename, reason in (
        ("coingecko_stablecoins_snapshot.json", "stablecoin"),
        ("coingecko_yield-bearing-stablecoins.json", "yield-bearing stablecoin"),
        ("coingecko_tokenized-gold.json", "gold-backed token"),
        ("coingecko_commodity-backed-stablecoin.json", "commodity-backed stablecoin"),
    ):
        for coin in json.loads((folder / filename).read_text())["coins"]:
            excluded[coin["id"]] = reason
    # Cash-like fund tokens outside CoinGecko's stablecoin categories are not
    # substituted for volatile crypto exposure. Their exact exclusion is logged.
    for coin in coins:
        if re.search(
            r"US Dollar Yield|USYC|Money Market Fund|T-Bills|Treasury Fund|Government Bond Fund|Government Securities Fund|Digital Liquidity Fund|CLO Fund|Overnight Swap Fund",
            coin["name"],
            re.I,
        ):
            excluded[coin["id"]] = "cash-like tokenized fund / yield token"
    catalog = [
        row
        for row in csv.DictReader((folder / "financedatabase_cryptos.csv").open())
        if row["currency"] == "USD"
    ]
    result_path = folder / "selection_progress.json"
    result = (
        json.loads(result_path.read_text())
        if result_path.exists()
        else {
            "ranking_captured_at": ranking["captured_at"],
            "started_at": utc_timestamp().isoformat(),
            "selected": [],
            "skipped": [],
            "attempts": [],
            "excluded": excluded,
            "catalog_source": "https://raw.githubusercontent.com/JerBouma/FinanceDatabase/main/database/cryptos.csv",
        }
    )
    eligible = {coin["id"] for coin in coins if coin["id"] not in excluded}
    result["out_of_scope_verified"] = result.get("out_of_scope_verified", []) + [
        row for row in result["selected"] if row["coingecko_id"] not in eligible
    ]
    result["selected"] = [row for row in result["selected"] if row["coingecko_id"] in eligible]
    result["skipped"] = [row for row in result["skipped"] if row["coingecko_id"] in eligible]
    result["scope"] = {
        "overall_coingecko_rank_min": 1,
        "overall_coingecko_rank_max": 100,
        "ranked_candidates": len(coins),
        "eligible_after_exclusions": len(eligible),
        "padding_below_rank_100": False,
    }
    completed = {r["coingecko_id"] for r in result["selected"]} | {
        r["coingecko_id"] for r in result["skipped"]
    }
    if eligible <= completed:
        atomic_json(result_path, result)
        return publish(result, folder, apply=apply, config_path=config_path)
    selected_symbols = {r["yahoo_symbol"] for r in result["selected"]}
    provider = YahooProvider(ReportConfig(download_threads=1))
    now = utc_timestamp()
    end = now.tz_localize(None).normalize() + pd.Timedelta(days=1)
    start = end - pd.Timedelta(days=10)
    stop = None

    def persist():
        result["last_network_run"] = provider.guard.summary()
        result["updated_at"] = utc_timestamp().isoformat()
        atomic_json(result_path, result)

    try:
        with provider.guard.job():
            native_path = folder / "yahoo_usd_crypto_lookup.json"
            if native_path.exists():
                native = json.loads(native_path.read_text())
            else:
                frame = provider.lookup_crypto("USD", count=1000)
                native = frame.astype(object).where(frame.notna(), None).to_dict("index")
                atomic_json(native_path, native)
            print(f"Yahoo USD identifier lookup: {len(native)} records", flush=True)
            for coin in coins:
                if coin["id"] in completed or coin["id"] in excluded:
                    continue
                acceptable = names_for(coin)
                candidates = [
                    s
                    for s, r in native.items()
                    if s.endswith("-USD")
                    and normalized(r.get("longName") or r.get("shortName", "")) in acceptable
                ]
                candidates.sort(key=lambda s: (not s.startswith(coin["symbol"].upper()), s))
                checked = {
                    a["candidate"]
                    for a in result["attempts"]
                    if a["coingecko_id"] == coin["id"] and a.get("status") == "rejected"
                }
                accepted = None
                for pass_number in range(3):
                    if pass_number:
                        query = coin["name"] if pass_number == 1 else coin["symbol"]
                        if pass_number == 1 and any(ord(char) > 127 for char in coin["name"]):
                            english = re.search(r"\(([A-Za-z][A-Za-z0-9 .-]+)\)", coin["name"])
                            if english:
                                query = english.group(1)
                        if pass_number == 1 and "prev." in coin["name"]:
                            query = coin["name"].split("prev.", 1)[1].strip(" )")
                        cache = folder / ("lookup_" + re.sub(r"[^A-Za-z0-9]", "_", query) + ".json")
                        if cache.exists():
                            lookup = json.loads(cache.read_text())
                        else:
                            frame = provider.lookup_crypto(query, count=100)
                            lookup = frame.astype(object).where(frame.notna(), None).to_dict("index")
                            atomic_json(cache, lookup)
                        candidates += [
                            s
                            for s, r in lookup.items()
                            if s.endswith("-USD")
                            and normalized(r.get("longName") or r.get("shortName", "")) in acceptable
                            and s not in candidates
                        ]
                        if pass_number == 2:
                            candidates += [
                                r["symbol"]
                                for r in catalog
                                if normalized(r["name"]) in acceptable and r["symbol"] not in candidates
                            ]
                    for symbol in candidates:
                        if symbol in checked or symbol in selected_symbols:
                            continue
                        checked.add(symbol)
                        attempt = {
                            "coingecko_id": coin["id"],
                            "rank": coin["market_cap_rank"],
                            "candidate": symbol,
                        }
                        try:
                            info = provider.history_metadata(symbol)
                            name = info.get("longName") or info.get("shortName", "")
                            attempt["yahoo_name"] = name
                            if (
                                info.get("quoteType", "").upper() != "CRYPTOCURRENCY"
                                or info.get("currency") != "USD"
                                or normalized(name) not in acceptable
                            ):
                                raise ValueError("Yahoo identity/type/currency does not match CoinGecko")
                            frames = provider.fetch([symbol], start, end)
                            frame = frames.get(symbol)
                            if frame is None:
                                raise ValueError("Yahoo returned no daily price history")
                            frame = frame.loc[frame.index < now.tz_localize(None).normalize()]
                            if frame.empty or frame.index.max() < start + pd.Timedelta(days=6):
                                raise ValueError("No recent completed daily bars")
                            close = float(frame["Close"].iloc[-1])
                            spot = float(coin["current_price"])
                            if not (close > 0 and spot > 0 and 0.5 <= close / spot <= 2):
                                raise ValueError(
                                    "Price cross-check differs by more than 2x; identity unresolved"
                                )
                            accepted = dict(
                                selection_order=len(result["selected"]) + 1,
                                coingecko_rank=coin["market_cap_rank"],
                                coingecko_id=coin["id"],
                                coin_name=coin["name"],
                                coingecko_symbol=coin["symbol"],
                                market_cap_usd=coin["market_cap"],
                                coingecko_price_usd=spot,
                                yahoo_symbol=symbol,
                                yahoo_name=name,
                                yahoo_last_close=close,
                                yahoo_latest_completed_date=str(frame.index.max().date()),
                                verified_at=utc_timestamp().isoformat(),
                            )
                            fields = [
                                "longName",
                                "shortName",
                                "currency",
                                "quoteType",
                                "exchange",
                                "exchangeTimezoneName",
                                "timezone",
                            ]
                            atomic_json(
                                provider.config.cache_dir / "yahoo/instrument_metadata" / (symbol + ".json"),
                                {
                                    "symbol": symbol,
                                    "fetched_at": utc_timestamp().isoformat(),
                                    "yahoo": {k: info[k] for k in fields if k in info},
                                },
                            )
                            attempt["status"] = "verified"
                        except DownloadPaused:
                            raise
                        except Exception as exc:
                            attempt.update(status="rejected", reason=f"{type(exc).__name__}: {exc}")
                        result["attempts"].append(attempt)
                        persist()
                        if accepted:
                            break
                    if accepted:
                        break
                if accepted:
                    result["selected"].append(accepted)
                    selected_symbols.add(accepted["yahoo_symbol"])
                    print(
                        f"Verified {len(result['selected'])}: overall rank {coin['market_cap_rank']} {coin['name']} -> {accepted['yahoo_symbol']}",
                        flush=True,
                    )
                else:
                    result["skipped"].append(
                        {
                            "coingecko_id": coin["id"],
                            "rank": coin["market_cap_rank"],
                            "name": coin["name"],
                            "reason": "No unambiguous Yahoo USD identity with recent history",
                        }
                    )
                    print(f"Skipped rank {coin['market_cap_rank']}: {coin['name']}", flush=True)
                persist()
    except DownloadPaused as exc:
        stop = str(exc)
        result["stop_detail"] = stop
    finally:
        persist()
        provider.session.close()
    if stop:
        raise RuntimeError(stop + "; verification incomplete, config was not changed")
    return publish(result, folder, apply=apply, config_path=config_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    build(args.folder, apply=args.apply)
