"""Serve interactive market charts on loopback from the existing Yahoo cache."""

from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import re
from urllib.parse import parse_qs, urlsplit

from .cache import CacheStore
from .constants import RSI_PERIOD
from .engine import MarketReport
from .instruments import resolve_watchlist
from .workflows import load_config

QUICK_SYMBOLS = ("SPY", "QQQ", "NVDA", "0700.HK", "BTC-USD", "ETH-USD")
YAHOO_SYMBOL = re.compile(r"[A-Z0-9^][A-Z0-9.^=\-]{0,31}")
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/viewer.css": ("viewer.css", "text/css; charset=utf-8"),
    "/viewer.mjs": ("viewer.mjs", "text/javascript; charset=utf-8"),
    "/vendor/lightweight-charts.mjs": ("vendor/lightweight-charts.mjs", "text/javascript; charset=utf-8"),
    "/vendor/LICENSE": ("vendor/LICENSE", "text/plain; charset=utf-8"),
    "/vendor/NOTICE": ("vendor/NOTICE", "text/plain; charset=utf-8"),
}


@lru_cache(maxsize=4)
def _cached_symbols(folder, extension, directory_mtime_ns):
    return sorted(path.stem for path in folder.glob(f"*.{extension}") if not path.name.startswith("."))


def symbol_candidates(query):
    """Keep exact Yahoo tickers ahead of any USD pair aliases."""
    candidates = [query] if YAHOO_SYMBOL.fullmatch(query) else []
    explicit_pair = re.fullmatch(r"([A-Z0-9]{1,24})/?USD", query)
    if explicit_pair:
        candidates.append(f"{explicit_pair[1]}-USD")
    if re.fullmatch(r"[A-Z0-9]{1,24}", query):
        candidates.append(f"{query}-USD")
    return candidates


def search_symbols(config, query):
    folder = CacheStore(config).paths("SPY")[0].parent
    if not folder.is_dir():
        return []
    symbols = _cached_symbols(folder, config.cache_format, folder.stat().st_mtime_ns)
    if not query:
        preferred = [symbol for symbol in QUICK_SYMBOLS if symbol in symbols]
        return preferred or symbols[:4]
    preferred = [symbol for symbol in symbol_candidates(query) if symbol in symbols]
    matches = [symbol for symbol in symbols if symbol.startswith(query) and symbol not in preferred]
    return (preferred + sorted(matches, key=lambda symbol: (len(symbol), symbol)))[:12]


def chart_payload(config, symbol, timeframe):
    price_path, _ = CacheStore(config).paths(symbol)
    if not price_path.is_file():
        raise LookupError(f"No cached prices for {symbol}.")
    rows = [{"symbol": symbol, "category": "", "enabled": True}]
    instruments = resolve_watchlist(rows, config, progress=None)
    report = MarketReport(config, instruments, progress=None)
    report.update()
    record = report.records[symbol]
    bars = report.bars(symbol, timeframe)
    if bars.empty:
        raise LookupError(f"No completed {timeframe} bars for {symbol}. {record['Notes']}".strip())

    item = instruments[0]
    indicator_columns = [f"SMA_{period}" for period in config.ma_windows]
    indicator_columns += [f"RSI_{RSI_PERIOD}", f"Volume_SMA_{config.volume_ma_window}"]
    if config.show_bollinger:
        indicator_columns += ["BB_upper", "BB_middle", "BB_lower"]
    columns = ["Open", "High", "Low", "Close", "Volume", *indicator_columns]
    series = bars[columns].copy()
    series.insert(0, "time", bars.index.strftime("%Y-%m-%d"))
    return {
        "symbol": item.symbol,
        "name": item.name,
        "market": item.market,
        "currency": item.currency,
        "timeframe": timeframe,
        "through": bars["Source Date"].iloc[-1].strftime("%Y-%m-%d"),
        "basis": config.price_basis,
        "scale": config.price_scale,
        "expected_session": record["Expected date"],
        "cached_session": record["Latest date"],
        "status": record["Status"],
        "notes": record["Notes"],
        "ma_windows": config.ma_windows,
        "rsi_period": RSI_PERIOD,
        "volume_ma_window": config.volume_ma_window,
        "show_volume": config.show_volume,
        "bollinger": [config.bb_window, config.bb_std] if config.show_bollinger else None,
        "bars": json.loads(series.to_json(orient="records", double_precision=15)),
    }


class ChartServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, port, config):
        self.config = config
        super().__init__(("127.0.0.1", port), ChartRequest)


class ChartRequest(BaseHTTPRequestHandler):
    def _reply(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._reply(status, body, "application/json; charset=utf-8")

    def do_GET(self):
        port = self.server.server_port
        if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self._json(HTTPStatus.FORBIDDEN, {"error": "Use the viewer's local address."})
            return
        target = urlsplit(self.path)
        if target.path in STATIC_FILES:
            name, content_type = STATIC_FILES[target.path]
            body = files("market_analysis").joinpath("chart_web", name).read_bytes()
            self._reply(HTTPStatus.OK, body, content_type)
            return
        if target.path not in {"/api/symbols", "/api/chart"}:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Page not found."})
            return

        params = parse_qs(target.query)
        config = self.server.config
        if target.path == "/api/symbols":
            query = params.get("q", [""])[0].strip().upper()
            self._json(HTTPStatus.OK, {"symbols": search_symbols(config, query)})
            return

        query = params.get("symbol", [""])[0].strip().upper()
        candidates = symbol_candidates(query)
        timeframe = params.get("timeframe", ["daily"])[0]
        if not candidates or timeframe not in {"daily", "weekly"}:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Enter a ticker and choose Daily or Weekly."})
            return
        cache = CacheStore(config)
        symbol = next((candidate for candidate in candidates if cache.paths(candidate)[0].is_file()), None)
        if symbol is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": f"No cached prices for {query}."})
            return
        try:
            payload = chart_payload(config, symbol, timeframe)
        except LookupError as exc:
            self._json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:
            self.log_error("Cannot load chart for %s: %s", symbol, exc)
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Could not read cached prices for {symbol}."})
        else:
            self._json(HTTPStatus.OK, payload)


def serve(config_path, port):
    config = load_config(
        config_path, data_mode="cache_only", extended_quotes=False,
        export_timeframes=("daily", "weekly"), chart_series_cache=False,
    )
    with ChartServer(port, config) as server:
        print(f"Market charts running at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
