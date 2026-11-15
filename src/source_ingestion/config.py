"""Source registry. Paths in TOML are relative to the configuration file."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib
from zoneinfo import ZoneInfo

from .paths import find_config, within


@dataclass(frozen=True)
class Source:
    id: str
    kind: str
    root: Path
    prefix: str
    url: str = ""
    timezone: str = "UTC"
    image_dir: str = "images"
    cutoff_policy: str = "latest_export_newest_post"
    export_glob: str = ""
    options: dict = field(default_factory=dict)
    download: dict = field(default_factory=dict)

    @property
    def supported(self):
        return self.kind in {"twitter", "reddit"}


def load_sources(config=None):
    path = find_config(config)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    archive = (path.parent / data.get("archive_root", "../..")).resolve()
    result = {}
    for key, row in data["sources"].items():
        ZoneInfo(row.get("timezone", "UTC"))
        directory = within(archive, row["directory"])
        prefix = row.get("prefix", key)
        if Path(prefix).name != prefix or prefix in {".", ".."}:
            raise ValueError(f"Invalid export prefix for {key}")
        image_dir = row.get("image_dir", "images")
        within(directory, image_dir)
        result[key] = Source(
            id=key,
            kind=row["kind"],
            root=directory,
            prefix=prefix,
            url=row.get("url", ""),
            timezone=row.get("timezone", "UTC"),
            image_dir=image_dir,
            cutoff_policy=row.get("cutoff_policy", "latest_export_newest_post"),
            export_glob=row.get("export_glob", f"{prefix}_*.md"),
            options=row,
            download={**data.get("download", {}), **row.get("download", {})},
        )
    return result
