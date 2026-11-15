"""Launch one finite full backfill and stream checkpoints for active supervision.

No scheduler or recurring automation. Pauses return control to the supervising
agent for diagnosis; this helper never clears cooldowns or retries a block.
"""

from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from filelock import FileLock

from market_analysis.calendars import utc_timestamp
from market_analysis.network import NetworkGuard
from market_analysis.paths import PROJECT_DIR
from market_analysis.universe_config import load_universe_config
from market_analysis.utils import atomic_json


def main():
    root = PROJECT_DIR
    state = root / "data/ingestion"
    config = load_universe_config()
    with FileLock(state / "backfill_monitor.lock").acquire(timeout=0):
        with FileLock(state / "full_backfill.lock").acquire(timeout=0):
            with NetworkGuard(config.rate_limit, state).job():
                pass
        stamp = utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ")
        log = state / f"full_backfill_{stamp}.log"
        command = [sys.executable, "-u", "-m", "market_analysis", "prices", "backfill", "--until-done"]
        with log.open("xb") as stream:
            process = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
        awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(process.pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True)
        manifest = dict(pid=process.pid, monitor_pid=os.getpid(), started_at=utc_timestamp().isoformat(),
            command=command, log=str(log), status=str(state / "full_backfill.json"),
            idle_sleep_assertion_pid=awake.pid)
        atomic_json(root / "output/research/market_coverage" / f"full_backfill_launch_{stamp}.json", manifest)
        atomic_json(state / "full_backfill_launch.json", manifest)
        temp = state / "full_backfill.log.new"
        temp.unlink(missing_ok=True)
        temp.symlink_to(log.name)
        temp.replace(state / "full_backfill.log")
        print("LAUNCHED", json.dumps(manifest), flush=True)
        last, known = None, set()
        while True:
            runner = json.loads((state / "full_backfill.json").read_text())
            registry = json.loads((root / "data/universe/registry/latest.json").read_text())
            records = {k: r for k, r in registry["records"].items() if r.get("selected")}
            counts = dict(Counter(r.get("status", "not_attempted") for r in records.values()))
            network = json.loads((state / "network.json").read_text())
            status = dict(checked_at=utc_timestamp().isoformat(), pid=process.pid, monitor_pid=os.getpid(),
                process_exit=process.poll(), runner_status=runner.get("status"), selected=len(records),
                counts=counts, batches=len(runner.get("batches", [])),
                requests_total=network.get("total_requests"), cooldown_until=network.get("cooldown_until"),
                registry_updated_at=registry.get("updated_at"))
            atomic_json(state / "backfill_monitor.json", status)
            signature = (counts.get("fresh", 0), counts.get("failed", 0), counts.get("stale", 0),
                status["runner_status"], status["process_exit"])
            if signature != last:
                print("PROGRESS", json.dumps(status), flush=True)
                last = signature
            for symbol, row in records.items():
                if row.get("status") not in {"failed", "stale"}:
                    continue
                key = (symbol, row.get("status"), row.get("error"))
                if key not in known:
                    print("ISSUE", json.dumps({"symbol": symbol, "status": row.get("status"),
                        "error": row.get("error"), "retry_after": row.get("retry_after")}, ensure_ascii=False), flush=True)
                    known.add(key)
            if status["process_exit"] is not None:
                print("RUN_STOPPED", json.dumps({key: runner.get(key) for key in
                    ["pid", "status", "attempted", "summary", "stop_detail", "last_batch_file"]}), flush=True)
                return int(process.returncode != 0)
            time.sleep(30)


if __name__ == "__main__":
    raise SystemExit(main())
