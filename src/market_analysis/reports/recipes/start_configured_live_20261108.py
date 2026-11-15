"""Start bounded live batches in every enabled universe group.

Uses the public CLI sequentially. Broad listing groups receive five initial
backfills each; explicit lists advance in configured capped batches. No parallel
Yahoo jobs and no recurring/background scheduler are created.
"""

import json
import math
from pathlib import Path
import subprocess
import sys
import time


def main():
    from market_analysis.calendars import utc_timestamp
    from market_analysis.paths import PROJECT_DIR
    from market_analysis.universe_config import load_universe_config
    from market_analysis.utils import atomic_json

    config = load_universe_config()
    output = (
        PROJECT_DIR
        / "output/research/market_coverage"
        / ("live_start_" + utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ"))
    )
    output.mkdir(parents=True)
    summary = {"started_at": utc_timestamp().isoformat(), "config": config.snapshot(), "jobs": []}
    print(f"Live-start summary: {output}", flush=True)
    for name, group in config.groups.items():
        if not group.enabled:
            continue
        limit = 5 if group.mode == "all_listed" else config.download.max_backfill_symbols_per_run
        passes = 1 if group.mode == "all_listed" else max(1, math.ceil(len(group.symbols) / limit))
        for number in range(1, passes + 1):
            network = PROJECT_DIR / "data/ingestion/network.json"
            if network.exists() and json.loads(network.read_text()).get("cooldown_until", 0) > time.time():
                summary["stop_detail"] = "Shared Yahoo cooldown active; all further live jobs deferred"
                atomic_json(output / "summary.json", summary)
                print(summary["stop_detail"], flush=True)
                return 1
            command = [
                sys.executable,
                "-u",
                "-m",
                "market_analysis",
                "prices",
                "backfill",
                "--groups",
                name,
                "--limit",
                str(limit),
            ]
            log = output / f"{name}_{number}.log"
            started = time.time()
            print(f"Starting {name}, batch {number}/{passes}, symbol cap {limit}", flush=True)
            with log.open("w") as stream:
                completed = subprocess.run(command, cwd=PROJECT_DIR, stdout=stream, stderr=subprocess.STDOUT)
            candidates = [
                p
                for p in (PROJECT_DIR / "output/research/market_coverage").glob("20*/run.json")
                if p.stat().st_mtime >= started
            ]
            report_path = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
            report = json.loads(report_path.read_text()) if report_path else {}
            job = {
                "group": name,
                "batch": number,
                "command": command,
                "exit_code": completed.returncode,
                "log": str(log),
                "report": str(report_path) if report_path else None,
                "attempted": report.get("attempted"),
                "summary": report.get("summary"),
                "requests": report.get("network", {}).get("requests"),
                "stop_reason": report.get("stop_reason"),
                "stop_detail": report.get("stop_detail"),
            }
            summary["jobs"].append(job)
            atomic_json(output / "summary.json", summary)
            print(
                f"Finished {name}: {job['summary']}, {job['requests']} HTTP sends, exit {completed.returncode}",
                flush=True,
            )
    summary["finished_at"] = utc_timestamp().isoformat()
    summary["remaining_work"] = (
        "Broad listing groups remain queued after their initial five-symbol batches; rerun prices backfill to continue."
    )
    atomic_json(output / "summary.json", summary)
    return int(any(job["exit_code"] for job in summary["jobs"]))


if __name__ == "__main__":
    raise SystemExit(main())
