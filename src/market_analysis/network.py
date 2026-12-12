"""Shared Yahoo HTTP pacing, accounting and persistent circuit breaker.

The transport gates every send, including redirects and yfinance's own retries.
No URL query, cookie or authentication value is recorded.
"""

from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import random
import threading
import time
from urllib.parse import urljoin, urlsplit
from email.utils import parsedate_to_datetime

from filelock import FileLock, Timeout
from .paths import PROJECT_DIR, workflow_root
from .utils import atomic_json
from .universe_config import RateLimit


class DownloadPaused(RuntimeError):
    """No further network requests may be scheduled in this run."""


class RequestBudgetExceeded(DownloadPaused):
    pass


class YahooRedirectLimitExceeded(DownloadPaused):
    """A single request exhausted the allowed redirect chain."""


class YahooPacingTrial:
    """Share a rate-limit fallback across the phases of selected refresh runs."""

    @classmethod
    def for_run(cls, run_id):
        path = workflow_root("work", "yf-pacing") / "trial.json"
        if not path.is_file():
            return None
        state = json.loads(path.read_bytes())
        return cls(path, state) if run_id in state["run_ids"] else None

    def __init__(self, path, state):
        self.path = path
        self.state = state
        self.settings = state[state["active"]]

    @property
    def workers(self):
        return self.settings["workers"]

    @property
    def multiplier(self):
        return 2 if self.state["active"] == "trial" else 1

    def policy(self, policy):
        return replace(policy,
                       min_request_interval_seconds=self.settings["min_request_interval_seconds"],
                       request_jitter_seconds=self.settings["request_jitter_seconds"])

    def apply(self, guard):
        guard.policy = self.policy(guard.policy)
        observe = guard.observe

        def observe_trial(started, status=None, retry_after=None):
            with guard.mutex:
                observe(started, status, retry_after)
                if status == 429 and self.state["active"] == "trial":
                    self.state.update(active="fallback", http_status=status,
                                      fallen_back_at=datetime.now(timezone.utc).isoformat(),
                                      cooldown_until=guard.state().get("cooldown_until"))
                    atomic_json(self.path, self.state)

        guard.observe = observe_trial


class NetworkGuard:
    def __init__(self, policy=None, root=None, *, clock=time.time, sleep=time.sleep, jitter=random.uniform):
        self.policy = policy or RateLimit()
        self.root = root or PROJECT_DIR / "data/ingestion"
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.root / "network.json"
        self.mutex = threading.RLock()
        self.clock, self.sleep, self.jitter = clock, sleep, jitter
        self.requests, self.events, self.halted = 0, [], None
        self._budget_start = 0
        self.active, self.peak_active = 0, 0
        self.job_lock = FileLock(str(self.root / "yahoo_job.lock"), thread_local=False)

    def state(self):
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def check(self):
        if self.halted:
            raise self.halted
        state = self.state()
        if state.get("cooldown_until", 0) > self.clock():
            self.halted = DownloadPaused(f"Yahoo cooldown until {state['cooldown_until']} UTC epoch seconds")
            raise self.halted

    @contextmanager
    def job(self):
        # Shared across report, valuation, ingestion and calibration jobs.
        try:
            with self.job_lock.acquire(timeout=0):
                self.check()
                yield self
        except Timeout as exc:
            raise DownloadPaused("Another project Yahoo job is active; retry after it finishes") from exc

    def begin_batch(self):
        """Renew the local request allowance at a committed batch boundary."""
        if self.halted is not None:
            raise self.halted
        self._budget_start = self.requests

    def reserve(self):
        # Serialize request starts, but let response observers persist a block
        # while another worker is waiting for its slot.
        with FileLock(str(self.root / "network.lock")):
            self.check()
            if self.requests - self._budget_start >= self.policy.max_requests_per_run:
                self.halted = RequestBudgetExceeded(
                    "Yahoo request budget exhausted; remaining work is resumable"
                )
                raise self.halted
            state = self.state()
            wait = max(0, state.get("next_request_at", 0) - self.clock())
            if wait:
                self.sleep(wait)
            with self.mutex, FileLock(str(self.root / "network_state.lock")):
                self.check()
                state = self.state()
                stamp = self.clock()
                state["next_request_at"] = (
                    stamp
                    + self.policy.min_request_interval_seconds
                    + self.jitter(0, self.policy.request_jitter_seconds)
                )
                state["total_requests"] = state.get("total_requests", 0) + 1
                atomic_json(self.state_path, state)
                self.requests += 1
                self.active += 1
                self.peak_active = max(self.peak_active, self.active)
                return stamp

    def observe(self, started, status=None, retry_after=None):
        with self.mutex:
            self.active -= 1
            self.events.append({"started_at": started, "seconds": self.clock() - started, "status": status})
            if status not in {429, 401, 403}:
                return
            with FileLock(str(self.root / "network_state.lock")):
                state = self.state()
                strikes = state.get("rate_limit_strikes", 0) + 1
                minutes = min(
                    self.policy.max_cooldown_minutes, self.policy.cooldown_minutes * 2 ** min(strikes - 1, 12)
                )
                until = self.clock() + minutes * 60
                if retry_after:
                    try:
                        until = max(until, self.clock() + float(retry_after))
                    except (ValueError, TypeError):
                        try:
                            until = max(until, parsedate_to_datetime(retry_after).timestamp())
                        except (ValueError, TypeError):
                            pass
                until = max(until, state.get("cooldown_until", 0))
                state.update(cooldown_until=until, rate_limit_strikes=strikes, last_block_status=status)
                atomic_json(self.state_path, state)
            self.halted = DownloadPaused(
                f"Yahoo HTTP {status}; progress saved; cooldown for at least {minutes:g} minutes"
            )

    def summary(self):
        return {
            "requests": self.requests,
            "peak_active_requests": self.peak_active,
            "policy": asdict(self.policy),
            "state": self.state(),
            "events": self.events,
        }


def guarded_session(guard):
    """A supported curl_cffi Session subclass; redirects are paced explicitly."""
    from curl_cffi.requests import Session

    class GuardedSession(Session):
        def request(self, method, url, **kwargs):
            follow = kwargs.pop("allow_redirects", True)
            kwargs.pop("max_redirects", None)
            for redirect in range(6):
                host = urlsplit(url).hostname or ""
                if not (host == "yahoo.com" or host.endswith(".yahoo.com")):
                    raise DownloadPaused(f"Unexpected Yahoo transport host: {host}")
                started = guard.reserve()
                response = None
                try:
                    response = super().request(method, url, allow_redirects=False, **kwargs)
                finally:
                    guard.observe(
                        started,
                        getattr(response, "status_code", None),
                        response.headers.get("Retry-After") if response is not None else None,
                    )
                guard.check()
                if not follow or response.status_code not in {301, 302, 303, 307, 308}:
                    return response
                location = response.headers.get("Location")
                if not location:
                    return response
                if redirect == 5:
                    raise YahooRedirectLimitExceeded("Yahoo redirect limit exceeded")
                url = urljoin(url, location)
                kwargs.pop("params", None)
                if response.status_code == 303 or (
                    response.status_code in {301, 302} and method.upper() == "POST"
                ):
                    method = "GET"
                    kwargs.pop("data", None)
                    kwargs.pop("json", None)
            raise AssertionError("unreachable")

    return GuardedSession(impersonate="chrome")
