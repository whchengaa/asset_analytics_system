"""Run an archived research procedure on independent copies of its evidence."""
from functools import wraps
import json
from pathlib import Path
import re
import shutil
from uuid import uuid4

from filelock import FileLock

from ..assets import sha256
from ..paths import PROJECT_DIR, run_root
from ..publications import publish_file
from ..report_links import local_links
from ..storage import copy_artifact
from ..utils import atomic_json


def frozen_seed(relative):
    """Locate an edition's input bundle on either side of the output migration."""
    path = PROJECT_DIR / relative
    if path.exists():
        return path
    parts = Path(relative).parts
    legacy = {"daily": "daily", "weekly": "weekly", "investment-research": "research", "screen-batches": "reports"}
    if len(parts) >= 4 and parts[:2] == ("output", "runs") and parts[2] in legacy:
        old = PROJECT_DIR / "output" / legacy[parts[2]] / Path(*parts[3:])
        if old.exists():
            return old
    return path


def replay_job(name, seed=None):
    """Pass an isolated workspace to the recipe, resuming its last successful step.

    Copy through archive symlinks. Writers which open a file directly can then
    never truncate its historical object. Concurrent steps in a workflow are
    serialized and a failed step cannot replace the success pointer.
    """
    def decorate(operation):
        @wraps(operation)
        def run(*args, **kwargs):
            folder = PROJECT_DIR / "output/work/recipe-replay" / name
            folder.mkdir(parents=True, exist_ok=True)
            with FileLock(str(folder / ".lock")):
                pointer = folder / "current.json"
                origin = frozen_seed(seed) if seed else None
                if pointer.exists():
                    previous = json.loads(pointer.read_bytes())["generation"]
                    if not re.fullmatch("[0-9a-f]{32}", previous):
                        raise ValueError(f"Invalid recipe workspace generation for {name}")
                    origin = folder / previous
                generation = uuid4().hex
                work = folder / generation
                if origin is not None:
                    shutil.copytree(origin, work, symlinks=False)
                else:
                    work.mkdir()
                result = operation(work, *args, **kwargs)
                if isinstance(result, int) and result != 0:
                    return result
                atomic_json(pointer, {"generation": generation, "recipe": operation.__module__})
                return result
        return run
    return decorate


def publish_recipe(work, source, *, family, edition, title, draft=0):
    """Issue a verified edition and preserve linked media independently of the workspace."""
    source = Path(source)
    redirects = {}
    if source.suffix in {".md", ".html"}:
        for _, _, target in local_links(source):
            if not target.is_relative_to(work):
                continue
            digest = sha256(target)
            asset = run_root("recipe-replay", PROJECT_DIR) / "media" / digest[:2] / (digest + target.suffix)
            if not asset.exists():
                copy_artifact(target, asset)
            if sha256(asset) != digest:
                raise ValueError(f"Replay media checksum mismatch for {target}")
            redirects[target] = asset
    return publish_file(source, family=family, edition=edition, title=title,
                        run_id=f"{work.parent.name}-{work.name}", draft=draft, revise=not draft,
                        portable=True, redirects=redirects, root=PROJECT_DIR,
                        provenance={"recipe_workspace": str(work.relative_to(PROJECT_DIR))})
