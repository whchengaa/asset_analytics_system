"""Project storage is independent of the process working directory."""
from pathlib import Path
import os
import re


def _project_dir():
    if os.environ.get("MARKET_ANALYSIS_HOME"):
        return Path(os.environ["MARKET_ANALYSIS_HOME"]).expanduser().resolve()
    source = Path(__file__).resolve().parents[2]
    if (source / "config/report.toml").exists():
        return source
    for candidate in (Path.cwd(), *Path.cwd().parents):
        for home in (candidate, candidate / "asset_analytics_system"):
            if (home / "config/report.toml").is_file() and (
                (home / "pyproject.toml").is_file() or (home / "data").is_dir()
            ):
                return home.resolve()
    raise RuntimeError("Set MARKET_ANALYSIS_HOME to this checkout's asset_analytics_system directory.")


PROJECT_DIR = _project_dir()
REPOSITORY_DIR = PROJECT_DIR.parent
CACHE_DIR = PROJECT_DIR / "data" / "market_cache"
OUTPUT_DIR = PROJECT_DIR / "output"
CONFIG_DIR = PROJECT_DIR / "config"


def workflow_root(kind, workflow, root=PROJECT_DIR):
    if kind not in {"runs", "checks", "work"} or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", workflow):
        raise ValueError(f"Invalid workflow location: {kind!r}/{workflow!r}")
    return Path(root) / "output" / kind / workflow


def run_root(workflow, root=PROJECT_DIR):
    return workflow_root("runs", workflow, root)


def workflow_job(kind, workflow, run_id, root=PROJECT_DIR):
    if Path(run_id).name != run_id or run_id in {"", ".", ".."}:
        raise ValueError(f"Invalid run ID: {run_id!r}")
    return workflow_root(kind, workflow, root) / run_id


def output_reference(path, kind, root=PROJECT_DIR):
    """Return a portable reference to an existing artifact in this output tree."""
    if not path:
        return None
    root = Path(root).resolve()
    relative = Path(path)
    target = (root / relative).resolve()
    if target.is_relative_to(root / "output" / kind) and target.exists():
        return target.relative_to(root).as_posix()
    return None


def run_workflow(folder, default, root=PROJECT_DIR):
    reference = output_reference(Path(folder).resolve(), "runs", root)
    parts = Path(reference).parts if reference else ()
    return parts[2] if len(parts) == 4 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", parts[2]) else default


def find_run(workflow, run_id, root=PROJECT_DIR):
    current = workflow_job("runs", workflow, run_id, root)
    legacy = Path(root) / "output/research" / workflow.replace("-", "_") / run_id
    return current if current.exists() or not legacy.exists() else legacy


def project_output(path):
    """Reject accidental artifact writes outside the consolidated project."""
    path = Path(path).expanduser().absolute()
    resolved = path.parent.resolve() / path.name
    if not resolved.is_relative_to(PROJECT_DIR) or (path.is_dir() and not path.resolve().is_relative_to(PROJECT_DIR)):
        raise ValueError(f"Output must be under {PROJECT_DIR}: {path}")
    return path
