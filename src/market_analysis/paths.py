"""Project storage is independent of the process working directory."""
from pathlib import Path
import os


def _project_dir():
    if os.environ.get("MARKET_ANALYSIS_HOME"):
        return Path(os.environ["MARKET_ANALYSIS_HOME"]).expanduser().resolve()
    source = Path(__file__).resolve().parents[2]
    if (source / "config/report.toml").exists():
        return source
    for candidate in (Path.cwd(), *Path.cwd().parents):
        for home in (candidate, candidate / "asset_analytics_system", candidate / "python_scripts"):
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


def project_output(path):
    """Reject accidental artifact writes outside the consolidated project."""
    path = Path(path).expanduser().absolute()
    resolved = path.parent.resolve() / path.name
    if not resolved.is_relative_to(PROJECT_DIR):
        raise ValueError(f"Output must be under {PROJECT_DIR}: {path}")
    return path
