"""Background audit jobs and light AI checks, with concurrency caps and a total time limit.

API v1 analyses are audit jobs with options (a forced profile, SEO on or off) and a follow-up
(`after`) that runs the AI presence check and the AI plan on the AI pool once the audit is stored."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .limits import ConcurrencyGate
from .safe_http import SafeSession

log = logging.getLogger("geo_web.jobs")
STEPS = ("fetch", "geo", "seo", "speed")
GRACE_S = 15          # after the deadline, a job that hasn't reported back is marked as timed out


class Busy(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code          # ip_busy | server_busy


class JobManager:
    def __init__(self, store, engine, settings, session_factory=None, pagespeed_session_factory=None):
        self.store, self.engine, self.settings = store, engine, settings
        self.gate = ConcurrencyGate(settings.max_active_jobs, settings.max_active_per_ip)
        self.pool = ThreadPoolExecutor(settings.audit_workers, thread_name_prefix="audit")
        self.side_pool = ThreadPoolExecutor(settings.audit_workers, thread_name_prefix="pagespeed")
        self.ai_pool = ThreadPoolExecutor(2, thread_name_prefix="ai-check")
        self.session_factory = session_factory or (
            lambda deadline: SafeSession(deadline=deadline, max_requests=settings.max_requests_per_job))
        self.pagespeed_session_factory = pagespeed_session_factory or (
            lambda deadline: SafeSession(deadline=deadline, max_requests=4))
        self.deadlines: dict[str, float] = {}
        self._lock = threading.Lock()

    # -------------------------------------------------------------------- audits
    def submit(self, url: str, lang: str, ip: str, *, profile: str | None = None, with_seo: bool = True,
               on_created=None, after=None) -> str:
        """Queue an audit and return its id. on_created(job_id) runs before the audit can start (the API
        stores its analysis row there); after(job_id, result) runs on the AI pool once the audit is done."""
        refused = self.gate.acquire(ip)
        if refused:
            raise Busy(refused)
        job_id = secrets.token_urlsafe(12)
        opts = {k: v for k, v in (("profile", profile), ("with_seo", with_seo)) if v not in (None, True)}
        try:
            self.store.create_job(job_id, url, lang, ip, [{"id": s, "state": "pending"} for s in STEPS])
            if on_created is not None:
                on_created(job_id)
            self.deadlines[job_id] = time.monotonic() + self.settings.job_timeout_s
            self.pool.submit(self._run, job_id, url, ip, opts, after)
        except Exception:
            self.gate.release(ip)
            self.deadlines.pop(job_id, None)
            raise
        return job_id

    def _run(self, job_id: str, url: str, ip: str, opts: dict | None = None, after=None) -> None:
        steps = {s: "pending" for s in STEPS}
        step_lock = threading.Lock()

        def progress(step: str, state: str) -> None:
            with step_lock:
                if step in steps:
                    steps[step] = state
                snapshot = [{"id": s, "state": st} for s, st in steps.items()]
            self.store.update_job(job_id, steps=snapshot, active_only=True)

        deadline = self.deadlines.get(job_id, time.monotonic() + self.settings.job_timeout_s)
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError("waited too long in the queue")
            self.store.update_job(job_id, status="running", active_only=True)
            result = self.engine.run_audit(
                url, session=self.session_factory(deadline),
                pagespeed_session=self.pagespeed_session_factory(deadline),
                progress=progress, pool=self.side_pool, **(opts or {}))
            with step_lock:
                final = [{"id": s, "state": "skipped" if st == "skipped" else "done"} for s, st in steps.items()]
            if self.store.update_job(job_id, status="done", result=result, steps=final, active_only=True) and after:
                self.ai_pool.submit(self._after, after, job_id, result)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a visible job error
            code = "timeout" if isinstance(exc, TimeoutError) else "failed"
            log.exception("audit job %s failed", job_id)
            self.store.update_job(job_id, status="error", error=code, active_only=True)
        finally:
            self.gate.release(ip)
            self.deadlines.pop(job_id, None)

    def status(self, job_id: str) -> dict | None:
        job = self.store.get_job(job_id)
        if job and job["status"] in ("queued", "running"):
            dl = self.deadlines.get(job_id)
            if dl is None or time.monotonic() > dl + GRACE_S:     # stuck, or lost in a restart
                if self.store.update_job(job_id, status="error", error="timeout", active_only=True):
                    job = self.store.get_job(job_id)
        return job

    @staticmethod
    def _after(fn, job_id: str, result: dict) -> None:
        try:
            fn(job_id, result)
        except Exception:  # noqa: BLE001 - the follow-up marks its own sections; never kill the pool
            log.exception("follow-up for %s failed", job_id)

    # ---------------------------------------------------------------- AI checks
    def submit_ai(self, job_id: str, result: dict, email: str, lang: str, budget=None) -> None:
        self.ai_pool.submit(self._run_ai, job_id, result, email, lang, budget)

    def _run_ai(self, job_id: str, result: dict, email: str, lang: str, budget) -> None:
        try:
            out = self.engine.run_ai_check(result, email=email, lang=lang, budget=budget)
            status = "refused" if out.get("refused") or out.get("ok") is False else "done"
            self.store.update_ai_check(job_id, status=status, result=out)
        except Exception:  # noqa: BLE001
            log.exception("AI check for %s failed", job_id)
            self.store.update_ai_check(job_id, status="error", error="failed")

    def close(self) -> None:
        for pool in (self.pool, self.side_pool, self.ai_pool):
            pool.shutdown(wait=False, cancel_futures=True)
