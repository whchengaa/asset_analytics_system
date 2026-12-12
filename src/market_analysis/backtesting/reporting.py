"""Persist run evidence and render its chart inventory from saved inputs."""
import ast
from dataclasses import asdict
from importlib.util import resolve_name
from hashlib import sha256 as bytes_digest
from html import escape
import json
import math
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote

from filelock import FileLock
import numpy as np
import pandas as pd

from ..assets import audit_assets, consolidate_assets, sha256
from ..charts import _use_batch_backend, plot_research_period, plotting
from ..feature_cache import stable_hash
from ..metrics import METRIC_VERSION
from ..paths import PROJECT_DIR, find_run, project_output, run_root
from ..storage import atomic_csv, atomic_parquet
from ..utils import atomic_json, package_versions
from .catalog import archived_run
from .history import date_text


ROOT = run_root("backtests")
LEDGERS = {"orders", "fills", "trades", "equity", "holdings", "cash_flows", "liquidity_equity",
           "liquidity_fills", "liquidity_orders"}
EVIDENCE = {"Summary": "summary.csv", "Events": "events.csv", "Outcomes": "outcomes.csv",
            "Trades": "trades.csv", "Fills": "fills.csv", "Orders": "orders.csv",
            "Daily NAV": "daily_reconciliation.csv", "Exposure": "exposures.csv",
            "Coverage": "coverage.json", "Variants": "liquidity_summary.csv"}


def plain(value):
    if isinstance(value, dict):
        return {key: plain(v) for key, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, np.generic):
        return plain(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return "Infinity" if value == math.inf else None
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat() if value.tz is None else value.isoformat()
    return value


def safe(value):
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", value).strip(".") or "run"


def material_code(root):
    """Resolve local imports recursively, including conditional fundamental and indicator imports."""
    package = root.name
    todo = [Path(__file__), *(root / "backtesting" / name for name in
                              ("events.py", "portfolio.py", "config.py", "history.py"))]
    files = {}
    def module_file(name):
        if not (name == package or name.startswith(package + ".")):
            return None
        local = root.joinpath(*name.split(".")[1:])
        path = local / "__init__.py" if local.is_dir() else local.with_suffix(".py")
        return path if path.is_file() else None
    while todo:
        path = todo.pop()
        key = path.relative_to(root).as_posix()
        if key in files:
            continue
        source = path.read_bytes()
        files[key] = bytes_digest(source).hexdigest()
        parent = ".".join((package, *path.parent.relative_to(root).parts))
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                name = "." * node.level + (node.module or "")
                base = resolve_name(name, parent) if node.level else name
                names = [base, *(base + "." + alias.name for alias in node.names)]
            else:
                continue
            todo.extend(found for name in names if (found := module_file(name)) is not None)
    return files


def identity(dataset, settings):
    root = Path(__file__).resolve().parents[1]
    code = material_code(root)
    raw = {key: value for key, value in settings.raw.items()
           if key not in {"screen", "screen_archive", "watchlist", "universe_history", "analytics_inputs", "as_of"}}
    if "fundamentals_commits" in raw:
        from ..fundamentals.store import Store
        raw["fundamentals_commits"] = sorted(set(raw["fundamentals_commits"]))
        raw["fundamental_manifest_hashes"] = {p.stem: sha256(p) for p in
            Store(dataset.cache_dir).commits(raw["fundamentals_commits"])}
    universe = ("dated_membership" if "universe_history" in settings.raw else
                "current_cache_reconstruction" if "all_cached" in raw else "fixed_list")
    instrument_inputs = {}
    for ticker, h in dataset.frames.items():
        schedule = pd.util.hash_pandas_object(h.schedule, index=True).values.tobytes()
        instrument_inputs[ticker] = {"instrument": asdict(h.item), "timezone": h.item.timezone,
            "calendar_columns": list(h.schedule.columns), "calendar_sha256": bytes_digest(schedule).hexdigest(),
            "price_metadata": {key: h.metadata.get(key) for key in
                ("observed_at", "storage_basis", "provider", "schema_version", "study_latest_completed")}}
    selection_outcomes = {
        ticker: {field: str(row[field]).replace(str(PROJECT_DIR) + "/", "")
                 for field in ("status", "execution", "reason", "revision_availability") if field in row}
        for ticker, row in sorted(dataset.coverage.items())
    }
    return {
        "selection_outcomes": selection_outcomes, "schema": 2, "mode": settings.mode, "config": plain(raw),
        "universe_basis": universe, "price_history_basis": "historical reconstruction from frozen revisions",
        "screen_basis": "dated archived selections" if "screen_archive" in settings.raw else "recomputed or none",
        "instrument_inputs": instrument_inputs,
        "as_of": dataset.now.isoformat(), "metric_version": METRIC_VERSION, "code": code,
        "versions": package_versions(),
        "ticker_selection": dataset.symbols, "categories": dataset.categories, "resolved_fx": dataset.fx,
        "sources": {key: value.get("source_sha256") for key, value in dataset.coverage.items()},
    }


def new_run(dataset, settings, tables, charts):
    config = identity(dataset, settings)
    run_id = f"{settings.mode}-{safe(settings.raw['name'])}-{stable_hash(config)[:14]}"
    folder = project_output(ROOT / run_id)
    folder.mkdir(parents=True, exist_ok=True)
    with FileLock(str(folder / ".run.lock"), timeout=1):
        path = folder / "manifest.json"
        if path.exists():
            saved = json.loads(path.read_text())
            if saved.get("status") in {"charts_pending", "complete", "chart_errors"}:
                return publish_locked(folder, saved)
        manifest = {**config, "workflow": "market-analysis-backtest", "workflow_version": 1,
                    "built_at": pd.Timestamp.now(tz="UTC").isoformat(), "run_id": run_id, "status": "writing",
                    "parent_runs": [], "artifacts": {}, "table_paths": {}, "artifact_roles": {}}
        atomic_json(path, manifest)
        files = manifest["artifacts"]
        requests = []
        chart_symbols = {c["symbol"] for c in charts}
        frame_files = {}
        extra_panels = {}
        for spec in charts:
            extra_panels.setdefault(spec["symbol"], set()).update(spec.get("panels", []))
        timeframe_metrics = {metric.name: metric for metric in settings.metrics}
        explicit = settings.raw.get("chart_indicators", [])
        for ticker, h in dataset.frames.items():
            digest = stable_hash(ticker)[:10]
            input_path = folder / "inputs" / f"{safe(ticker)}-{digest}.parquet"
            atomic_parquet(h.provider, input_path)
            files[str(input_path.relative_to(folder))] = sha256(input_path)
            schedule = folder / "inputs" / f"{safe(ticker)}-{digest}-calendar.parquet"
            atomic_parquet(h.schedule, schedule)
            files[str(schedule.relative_to(folder))] = sha256(schedule)
            if ticker not in chart_symbols:
                continue
            overlays = [name for name, metric in timeframe_metrics.items()
                        if metric.kind == "sma" and metric.timeframe == "daily"]
            panels = sorted(set(explicit) | extra_panels[ticker] | {name for name, metric in timeframe_metrics.items()
                                           if metric.kind == "rsi"})
            panels = [name for name in panels if name not in overlays]
            frame_file = folder / "chart_data" / f"{safe(ticker)}-{digest}.parquet"
            frame = h.bars[["Open", "High", "Low", "Close", "Volume"]].join(
                h.features[overlays + panels]
            )
            atomic_parquet(frame, frame_file)
            relative = str(frame_file.relative_to(folder))
            files[relative] = sha256(frame_file)
            frame_files[ticker] = (relative, overlays, panels)
        for spec in charts:
            ticker = spec["symbol"]
            h = dataset.frames[ticker]
            # Keep missing scheduled sessions visible between observed candles.
            index = h.schedule.loc[h.bars.index[0]:h.bars.index[-1]].index
            first = index.get_loc(spec["start"])
            last = index.get_loc(spec["end"])
            start = index[max(0, first - settings.raw["chart_before"])]
            end = index[min(len(index) - 1, last + settings.raw["chart_after"])]
            data, overlays, panels = frame_files[ticker]
            start_m, end_m = (date_text(spec[key]) for key in ("measurement_start", "measurement_end"))
            label = f"{start_m} to {end_m}" if start_m and end_m else "No complete outcome"
            filename = f"charts/{safe(spec['id'])}-{stable_hash(spec['id'])[:8]}.png"
            date_list = index[(index >= start) & (index <= end)]
            requests.append(plain({
                **spec, "image": filename, "data": data, "overlays": overlays, "panels": panels,
                "display_start": date_text(start), "display_end": date_text(end),
                "measurement_label": label, "dates": [date_text(d) for d in date_list],
                "timezone": h.item.timezone, "unit": ("provider yield units" if
                    h.item.asset_type == "sovereign_yield" else h.item.currency),
                "basis": settings.raw["price_basis"],
            }))
        links = {r["id"]: r["image"] for r in requests}
        for name, rows in tables.items():
            if name in {"events", "trades", "outcomes"}:
                rows = [{**row, "chart": links.get(row["id"])} for row in rows]
            relative = f"{'ledgers' if name in LEDGERS else 'results'}/{name}.csv"
            output = folder / relative
            frame = pd.DataFrame(rows)
            if frame.empty and not len(frame.columns):
                frame = pd.DataFrame(columns=["status"])
            atomic_csv(frame, output, index=False, float_format="%.17g")
            files[relative] = sha256(output)
            manifest["table_paths"][output.name] = relative
        for name, payload in (("coverage.json", plain(dataset.coverage)), ("chart_requests.json", requests)):
            atomic_json(folder / name, payload)
            files[name] = sha256(folder / name)
        manifest["artifact_roles"] = {role: evidence_path(name, manifest)
                                      for role, name in EVIDENCE.items() if has_artifact(name, manifest)}
        manifest.update(status="charts_pending", required_charts=len(requests))
        atomic_json(path, manifest)
        return publish_locked(folder, manifest)


def evidence_path(name, manifest):
    return manifest.get("table_paths", {}).get(name, name)


def has_artifact(name, manifest):
    return evidence_path(name, manifest) in manifest["artifacts"]


def checked(folder, relative, manifest):
    relative = evidence_path(relative, manifest)
    path = folder / relative
    if sha256(path) != manifest["artifacts"][relative]:
        raise ValueError(f"Saved evidence failed checksum: {relative}")
    return path


def render_image(folder, request, frames, manifest):
    ticker = request["symbol"]
    if ticker not in frames:
        frames.clear()  # requests are grouped by ticker for event studies
        frames[ticker] = pd.read_parquet(checked(folder, request["data"], manifest))
    frame = frames[ticker]
    dates = pd.to_datetime(request["dates"])
    for marker in request["markers"]:
        stamp = pd.Timestamp(marker["date"])
        if stamp not in dates or not math.isfinite(marker["y"]):
            raise ValueError(f"Invalid saved marker in {request['id']}")
        if marker["kind"] == "indicator":
            if stamp not in frame.index or not math.isclose(frame.at[stamp, marker["metric"]], marker["y"]):
                raise ValueError(f"Indicator marker disagrees with saved inputs: {request['id']}")
    _use_batch_backend()
    fig = plot_research_period(frame, request, dates=dates)
    target = folder / request["image"]
    target.parent.mkdir(exist_ok=True)
    handle, temp = tempfile.mkstemp(suffix=".png", dir=target.parent)
    os.close(handle)
    try:
        fig.savefig(temp, dpi=150)
        os.replace(temp, target)
    finally:
        plotting().close(fig)
        Path(temp).unlink(missing_ok=True)
    return sha256(target)


def publish_locked(folder, manifest):
    requests = json.loads(checked(folder, "chart_requests.json", manifest).read_text())
    index_path = folder / "chart_index.json"
    existing = json.loads(index_path.read_text()) if index_path.exists() else []
    hashes = {row["id"]: row.get("sha256") for row in existing}
    index = []
    frames = {}
    for request in sorted(requests, key=lambda r: (r["symbol"], r["start"], r["id"])):
        target = folder / request["image"]
        digest = hashes.get(request["id"])
        item = {name: request.get(name) for name in ("id", "symbol", "label", "image", "display_start",
                                                   "display_end", "measurement_start", "measurement_end", "result")}
        try:
            if not digest or not target.exists() or sha256(target) != digest:
                digest = render_image(folder, request, frames, manifest)
            item.update(status="rendered", sha256=digest)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            item.update(status="failed", error=str(exc))
        index.append(item)
        if len(index) % 10 == 0:
            completed_ids = {row["id"] for row in index}
            atomic_json(index_path, index + [row for row in existing if row["id"] not in completed_ids])
            print(f"Processed {len(index)}/{len(requests)} annotated images", flush=True)
    atomic_json(index_path, index)
    rendered = sum(row["status"] == "rendered" for row in index)
    atomic_csv(pd.DataFrame(index, columns=None if index else ["id", "symbol", "image", "status"]),
               folder / "chart_index.csv", index=False)
    assets = [folder / row["image"] for row in index if row["status"] == "rendered"]
    assets.extend(folder / name for name in manifest["artifacts"] if name.endswith(".parquet"))
    errors = []
    if assets:
        consolidate_assets(paths=assets)
        errors = audit_assets(paths=assets)["errors"]
    manifest.update(status="complete" if rendered == len(requests) and not errors else "chart_errors",
                    rendered_charts=rendered, asset_errors=errors)
    save_html(folder, manifest, index)
    for name in ("chart_index.json", "chart_index.csv", "report.html"):
        manifest["artifacts"][name] = sha256(folder / name)
    atomic_json(folder / "manifest.json", manifest)
    return folder, manifest


def save_html(folder, manifest, index):
    summary = pd.read_csv(checked(folder, "summary.csv", manifest))
    coverage = json.loads(checked(folder, "coverage.json", manifest).read_text())
    coverage_table = pd.DataFrame([
        {key: row.get(key) for key in ("symbol", "status", "first_observation", "last_observation",
                                       "warmup_start", "warmup_end", "execution", "reason")}
        for row in coverage.values()
    ])
    files = [name for name in manifest["artifacts"]
             if ("/" not in name or name.startswith(("results/", "ledgers/"))) and name != "report.html"]
    files.extend(["manifest.json", "chart_index.csv"])
    links = " · ".join(f'<a href="{quote(name)}">{escape(name)}</a>' for name in sorted(set(files)))
    config = manifest["config"]
    title = escape(config["name"])
    rules = {key: config[key] for key in ("event", "entry", "exit", "screen_definition") if key in config}
    assumptions = {key: config[key] for key in ("symbols", "price_basis", "capital", "base_currency",
                                                "benchmark", "benchmark_return_basis", "commission_bps",
                                                "slippage_bps") if key in config}
    evidence = manifest.get("artifact_roles", {})
    primary = " · ".join(f'<a href="{quote(name)}">{escape(role)}</a>' for role, name in evidence.items())
    rows = []
    for row in index:
        image = (f'<a href="{quote(row["image"])}">Open PNG</a>' if row["status"] == "rendered"
                 else f'Failed · {escape(row.get("error", ""))}')
        cols = [row["symbol"], row["id"], row["label"], row["measurement_start"], row["measurement_end"],
                row["display_start"], row["display_end"], row.get("result")]
        rows.append("<tr>" + "".join(f"<td>{escape(str(value or '—'))}</td>" for value in cols)
                    + f"<td>{image}</td></tr>")
    status = f'{manifest["rendered_charts"]} of {manifest["required_charts"]} annotated images rendered'
    headings = ["Ticker", "Record", "Condition or trade", "Measured from", "Measured through",
                "Shown from", "Shown through", "Outcome", "Image"]
    table = '<table id="images"><thead><tr>' + "".join(f"<th>{h}</th>" for h in headings) + (
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )
    html = f"""<!doctype html>
<meta charset="utf-8"><title>{title}</title>
<style>body{{font:15px system-ui;margin:2rem;color:#202632;background:#fafbfc}}
table{{border-collapse:collapse;background:white;max-width:100%}}
td,th{{padding:.45rem;text-align:left;border:1px solid #dae0e7}}
.scroll{{overflow:auto;margin:1rem 0}}input{{padding:.55rem;width:min(30rem,95%)}}
a{{color:#174c91}}</style>
<h1>{title}</h1>
<p>Requested sessions {config['start']} to {config['end']} ·
Outcome cutoff {config.get('outcome_end', config['end'])} ·
Data as of {escape(manifest['as_of'])} · {status}</p>
<p>Cached price revisions and the selected ticker universe are frozen for this run.
Coverage and dates for each individual record are available below.
Returns and fractions in CSVs use decimal units.</p>
<p>{primary}</p><h2>Summary</h2><div class="scroll">{summary.to_html(index=False, na_rep="—", float_format=lambda x: f"{x:.5g}")}</div>
<details><summary>Rules and assumptions</summary>
<pre>{escape(json.dumps({**assumptions, **rules}, indent=2))}</pre></details>
<details><summary>All saved evidence</summary><p>{links}</p></details>
<h2>Coverage by ticker</h2><div class="scroll">{coverage_table.to_html(index=False, na_rep="—")}</div>
<h2>Individual charts</h2><input type="search" aria-label="Filter charts" placeholder="Filter by ticker, date, or record">
<div class="scroll">{table}</div>
<script>
document.querySelector('input').addEventListener('input', e => {{
  const q = e.target.value.toLowerCase();
  document.querySelectorAll('#images tbody tr').forEach(row => {{
    row.hidden = !row.textContent.toLowerCase().includes(q);
  }});
}});
</script>"""
    target = folder / "report.html"
    handle, temp = tempfile.mkstemp(suffix=".html", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(html)
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)


def load_run(location, *, allow_archived=False):
    location = str(location)
    folder = project_output(find_run("backtests", location) if Path(location).name == location else Path(location))
    path = folder / "manifest.json"
    if path.is_file():
        manifest = json.loads(path.read_text())
        if manifest.get("mode") in {"backtest", "study"} and manifest.get("schema") in {1, 2}:
            if manifest.get("status") == "writing":
                raise ValueError("Saved run is still writing analytical evidence")
            return folder, manifest
    if allow_archived and folder.is_dir():
        if path.is_file() and manifest.get("artifact_roles"):
            return folder, manifest
        return folder, archived_run(folder)
    raise ValueError("This run has no packaged replay manifest. Use 'backtest inspect' for archived evidence.")


def resume(location):
    folder, _ = load_run(location)
    with FileLock(str(folder / ".run.lock"), timeout=1):
        _, manifest = load_run(str(folder))
        return publish_locked(folder, manifest)
