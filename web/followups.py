"""What a v1 analysis runs after its audit is stored (on the jobs' AI pool): the light AI-presence check,
then the AI-written plan. Each updates its own section in the analyses table; a section that's no
longer 'pending' is never touched again.

Money: the AI check is live only with AI_CHECK_MODE=live and keys (settings.ai_live); the plan only with
AI_PLAN_MODE=live and ANTHROPIC_API_KEY (settings.ai_plan_live). Keys are always passed explicitly."""

from __future__ import annotations

import logging
import re
import time

from .analysis import build_analysis
from .analysis_sections import REFUSAL_REASON

log = logging.getLogger("geo_web.followups")
PLAN_KEYS = ("status", "demo", "summary", "steps", "quick_wins", "model", "cost_usd", "reason", "reason_code",
             "message")
CODE = re.compile(r"[a-z_]{1,40}")


def _ms(t0: float) -> int:
    return round((time.monotonic() - t0) * 1000)


def _pending(c, job_id: str, name: str) -> bool:
    row = c.store.get_analysis(job_id)
    return bool(row) and (row["sections"].get(name) or {}).get("status") == "pending"


def _set(c, job_id: str, name: str, sec: dict, ms: int | None = None) -> None:
    c.store.update_analysis(job_id, sections={name: sec}, timings={f"{name}_ms": ms} if ms is not None else None,
                            only_pending=True)


def make_after(c, *, email: str | None, lang: str):
    """The follow-up for one analysis. The email lives only in this closure and in the stored lead /
    AI-check row, never in the analysis row (GET responses can't leak it)."""
    def after(job_id: str, result: dict) -> None:
        if email and _pending(c, job_id, "ai_presence"):
            run_ai_presence(c, job_id, result, email, lang)
        if _pending(c, job_id, "ai_plan"):
            run_ai_plan(c, job_id, lang)
    return after


def run_ai_presence(c, job_id: str, result: dict, email: str, lang: str) -> None:
    t0 = time.monotonic()
    if not c.engine.capabilities().get("ai"):
        return _set(c, job_id, "ai_presence", {"status": "skipped", "reason": "not_available"})
    budget = c.budget()                     # None in demo mode: sample answers cost nothing
    if budget is not None:
        code, _retry = budget.would_allow(result.get("domain") or "", email, 0.0)
        if code:
            c.store.create_ai_check(job_id, email, lang, "refused")
            c.store.update_ai_check(job_id, status="refused", result={"refused": code, "ok": False})
            return _set(c, job_id, "ai_presence", {"status": "skipped", "reason": REFUSAL_REASON.get(code, "budget")})
    c.store.create_ai_check(job_id, email, lang, "running")
    try:
        out = c.engine.run_ai_check(result, email=email, lang=lang, budget=budget)
        refused = out.get("refused") or out.get("ok") is False
        c.store.update_ai_check(job_id, status="refused" if refused else "done", result=out)
        sec = {"status": "skipped", "reason": REFUSAL_REASON.get(str(out.get("refused") or ""), "budget")} \
            if refused else {"status": "done"}
    except Exception:  # noqa: BLE001 - shown as a section error, the rest of the analysis stands
        log.exception("AI presence check for %s failed", job_id)
        c.store.update_ai_check(job_id, status="error", error="failed")
        sec = {"status": "error", "reason": "failed"}
    _set(c, job_id, "ai_presence", sec, _ms(t0))


def _plan_budget(c):
    """geo_ai_plan's own PlanBudget (daily dollars + 24-hour cache per domain, same data/app.db) for a LIVE
    plan; None otherwise. Its cap comes from AI_PLAN_DAILY_USD (default $1.00)."""
    if not c.settings.ai_plan_live:
        return None
    cls = getattr(c.engine.module("geo_ai_plan"), "PlanBudget", None)
    return cls(str(c.settings.db_path)) if cls is not None else None


def _plan_reason(status, out: dict) -> tuple[str, str | None]:
    """geo_ai_plan gives its reason as a sentence in the plan's language plus a stable reason_code
    (mode_off, daily_usd, busy, refused, max_tokens, invalid_output, network, ...): the code becomes the
    section's reason and the sentence its message. Without a reason_code, a code-like reason is kept as the
    code, and anything else falls back to plan_skipped / failed."""
    reason, code = str(out.get("reason") or ""), str(out.get("reason_code") or "")
    if CODE.fullmatch(code):
        return code, reason[:300] or str(out.get("message") or "")[:300] or None
    if CODE.fullmatch(reason):
        return reason, str(out.get("message") or "")[:300] or None
    return ("plan_skipped" if status == "skipped" else "failed"), reason[:300] or None


def run_ai_plan(c, job_id: str, lang: str) -> None:
    t0 = time.monotonic()
    if not c.engine.plan_available():
        return _set(c, job_id, "ai_plan", {"status": "skipped", "reason": "not_available"})
    job, row = c.store.get_job(job_id), c.store.get_analysis(job_id)
    if job is None or row is None:
        return
    analysis = build_analysis(job, row, c.store.get_ai_check(job_id), lang, demo_site=c.settings.demo_site,
                              with_plan=False)
    try:
        out = c.engine.run_ai_plan(analysis, lang=lang, budget=_plan_budget(c))
        out = {k: out.get(k) for k in PLAN_KEYS if k in out} if isinstance(out, dict) else {}
        status = out.get("status")
        if status == "done":
            sec = {"status": "done", "lang": lang, "result": out}
        else:
            code, msg = _plan_reason(status, out)
            sec = {"status": "skipped" if status == "skipped" else "error", "reason": code, "message": msg}
    except Exception:  # noqa: BLE001
        log.exception("AI plan for %s failed", job_id)
        sec = {"status": "error", "reason": "failed"}
    _set(c, job_id, "ai_plan", sec, _ms(t0))
