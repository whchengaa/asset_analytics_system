"""Run parameter combinations and chronological periods as independent frozen runs."""
import itertools
from pathlib import Path
import tomllib

from ..calendars import utc_timestamp
from ..feature_cache import stable_hash
from ..paths import project_output
from ..utils import atomic_json
from .config import day, integer, load_settings
from .events import run_study
from .history import Dataset
from .portfolio import Portfolio
from .reporting import ROOT, new_run, plain, safe


def grid(path, requested_period, max_runs):
    path = project_output(Path(path))
    with path.open("rb") as file:
        config = tomllib.load(file)
    if config.keys() - {"name", "mode", "preset", "as_of", "parameters", "periods"}:
        raise ValueError("Unknown experiment settings")
    mode = config["mode"]
    if mode not in {"study", "backtest"}:
        raise ValueError("Experiment mode must be study or backtest")
    parameters = config.get("parameters", {})
    if any(not isinstance(values, list) or not values for values in parameters.values()):
        raise ValueError("Each experiment parameter needs a nonempty list")
    as_of = utc_timestamp(config.get("as_of")).isoformat()
    periods = config.get("periods", {})
    validated = []
    for name, bounds in periods.items():
        if set(bounds) != {"start", "end"} or day(bounds["start"]) > day(bounds["end"]):
            raise ValueError(f"Invalid bounds for {name}")
        validated.append((day(bounds["start"]), day(bounds["end"]), name))
    validated.sort()
    if any(left[1] >= right[0] for left, right in zip(validated, validated[1:])):
        raise ValueError("Experiment periods must be disjoint")
    if periods and requested_period not in periods:
        raise ValueError("Select one configured period with --period")
    if not periods and requested_period:
        raise ValueError("No periods are configured")
    count = 1
    for values in parameters.values():
        count *= len(values)
    if count > integer(max_runs, "max-runs", 1):
        raise ValueError(f"Experiment contains {count} runs. Raise --max-runs or reduce the grid.")
    same_sources = None
    results = []
    for values in itertools.product(*parameters.values()):
        overrides = dict(zip(parameters, values))
        if requested_period:
            bounds = periods[requested_period]
            overrides.update(bounds)
            if mode == "study":
                overrides["outcome_end"] = bounds["end"]
        overrides["as_of"] = as_of
        settings = load_settings(mode, config["preset"], overrides)
        dataset = Dataset(settings)
        current_sources = {name: row.get("source_sha256") for name, row in dataset.coverage.items()}
        if same_sources is not None and current_sources != same_sources:
            raise ValueError("Cached sources changed during the experiment. Completed runs remain available.")
        same_sources = current_sources
        if not any(t in dataset.frames for t in dataset.symbols):
            raise ValueError("No verified input data for the experiment")
        if mode == "backtest":
            portfolio = Portfolio(dataset, settings)
            if not portfolio.models:
                raise ValueError("No usable portfolio instruments for the experiment")
            tables, charts = portfolio.run()
        else:
            tables, charts = run_study(dataset, settings)
        folder, manifest = new_run(dataset, settings, tables, charts)
        results.append({"run": manifest["run_id"], "status": manifest["status"],
                        "report": str(folder / "report.html"), "overrides": plain(overrides)})
    group = {"experiment": plain(config), "as_of": as_of, "period": requested_period, "runs": results}
    name = safe(config.get("name", path.stem))
    target = ROOT / "experiments" / f"{name}-{stable_hash(group)[:14]}.json"
    atomic_json(target, group)
    return target, results
