"""JSON API: start an audit, poll it, request the light AI check, leave a contact lead."""

from __future__ import annotations

import math
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .i18n import t
from .jobs import Busy
from .security import (BadRequest, check_same_origin, clean, client_ip, is_bot, lang_of, read_json,
                       valid_email, valid_phone)
from .urlcheck import UnsafeURL, check_public, normalize_url

router = APIRouter()
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,40}$")


def report_path(job_id: str, lang: str) -> str:
    return f"/en/r/{job_id}" if lang == "en" else f"/r/{job_id}"


def err(lang: str, code: str, status: int, retry_after: int | None = None, **fields) -> JSONResponse:
    headers = {"Retry-After": str(retry_after)} if retry_after else None
    return JSONResponse({"error": code, "message": t(lang, "err_" + code, **fields)}, status_code=status,
                        headers=headers)


def rate_limited(lang: str, retry: int) -> JSONResponse:
    return err(lang, "rate_limited", 429, retry_after=retry, minutes=max(1, math.ceil(retry / 60)))


async def _body(request: Request) -> dict:
    check_same_origin(request)
    return await read_json(request)


def start_audit(c, raw_url: str, lang: str, ip: str) -> tuple[str | None, JSONResponse | None]:
    """Shared by the JSON API and the no-JavaScript form. (job_id, None) or (None, error response)."""
    try:
        url = normalize_url(str(raw_url or "")[:2000])
    except UnsafeURL as exc:
        return None, err(lang, exc.code, 400)
    ok, retry = c.limiter.hit("audit:" + ip, c.settings.audits_per_ip_per_hour, 3600)
    if not ok:
        return None, rate_limited(lang, retry)
    if not c.settings.demo_site:
        try:
            check_public(url)
        except UnsafeURL as exc:
            return None, err(lang, exc.code, 400)
    try:
        return c.jobs.submit(url, lang, ip), None
    except Busy as exc:
        return None, err(lang, exc.code, 429 if exc.code == "ip_busy" else 503, retry_after=30)


@router.post("/api/audit")
async def create_audit(request: Request):
    c = request.app.state.ctx
    try:
        data = await _body(request)
    except BadRequest as exc:
        return err("he", exc.code, exc.status)
    lang = lang_of(data.get("lang"))
    if is_bot(data):
        return err(lang, "bad_request", 400)
    job_id, error = await run_in_threadpool(start_audit, c, data.get("url"), lang,
                                            client_ip(request, c.settings.trust_proxy))
    if error is not None:
        return error
    return {"job_id": job_id, "report_url": report_path(job_id, lang)}


@router.get("/api/audit/{job_id}")
def audit_status(job_id: str, request: Request, lang: str = "he"):
    c = request.app.state.ctx
    lang = lang_of(lang)
    job = c.jobs.status(job_id) if JOB_ID_RE.match(job_id) else None
    if job is None:
        return err(lang, "not_found", 404)
    out = {"status": job["status"], "report_url": report_path(job_id, lang),
           "steps": [{**s, "label": t(lang, "step_" + s["id"])} for s in job["steps"]]}
    if job["status"] == "error":
        out["error"] = job["error"]
        out["message"] = t(lang, "job_timeout" if job["error"] == "timeout" else "job_failed")
    if job["status"] == "done":
        out["result"] = job["result"]
    return JSONResponse(out)


def ai_message(check: dict, lang: str) -> str:
    status = check["status"]
    if status == "refused":
        code = str((check.get("result") or {}).get("refused") or "")
        return t(lang, "ai_refused_recent" if code.endswith("_recent") else "ai_refused")
    key = {"running": "ai_running", "unavailable": "ai_unavailable", "error": "ai_error"}.get(status)
    return t(lang, key) if key else ""


@router.post("/api/ai-check")
async def ai_check(request: Request):
    c = request.app.state.ctx
    try:
        data = await _body(request)
    except BadRequest as exc:
        return err("he", exc.code, exc.status)
    lang = lang_of(data.get("lang"))
    if is_bot(data):
        return {"status": "running", "message": t(lang, "ai_running")}     # look normal, do nothing
    job_id = str(data.get("job_id") or "")
    job = c.store.get_job(job_id) if JOB_ID_RE.match(job_id) else None
    if job is None:
        return err(lang, "not_found", 404)
    if job["status"] != "done":
        return err(lang, "not_ready", 409)
    email = valid_email(data.get("email"))
    if not email:
        return err(lang, "email", 400)
    if data.get("consent") not in (True, "true", "on", "1", 1):
        return err(lang, "consent", 400)
    existing = c.store.get_ai_check(job_id)
    if existing:
        return {"status": existing["status"], "demo": bool((existing.get("result") or {}).get("demo")),
                "message": ai_message(existing, lang)}
    ip = client_ip(request, c.settings.trust_proxy)
    ok, retry = c.limiter.hit("ai:" + ip, c.settings.ai_checks_per_ip_per_day, 86_400)
    if not ok:
        return rate_limited(lang, retry)
    return await run_in_threadpool(_queue_ai_check, c, job, email, lang, ip)


def _queue_ai_check(c, job: dict, email: str, lang: str, ip: str) -> dict:
    job_id = job["id"]
    c.store.add_lead("ai_check", email, job_id=job_id, url=job["url"], consent=True, lang=lang, ip=ip)
    if not c.engine.capabilities()["ai"]:
        c.store.create_ai_check(job_id, email, lang, "unavailable")
        return {"status": "unavailable", "demo": False, "message": t(lang, "ai_unavailable")}
    budget = c.budget()
    if budget is not None:          # live mode only: demo checks cost nothing and aren't counted
        code, _retry = budget.would_allow((job["result"] or {}).get("domain") or "", email, 0.0)
        if code:
            c.store.create_ai_check(job_id, email, lang, "refused")
            c.store.update_ai_check(job_id, status="refused", result={"refused": code, "ok": False})
            return {"status": "refused", "demo": False, "message": ai_message({"status": "refused",
                                                                                "result": {"refused": code}}, lang)}
    if not c.store.create_ai_check(job_id, email, lang, "running"):
        existing = c.store.get_ai_check(job_id)
        return {"status": existing["status"], "message": ai_message(existing, lang)}
    c.jobs.submit_ai(job_id, job["result"] or {}, email, lang, budget)
    return {"status": "running", "demo": not c.settings.ai_live, "message": t(lang, "ai_running")}


@router.get("/api/ai-check/{job_id}")
def ai_check_status(job_id: str, request: Request, lang: str = "he"):
    c = request.app.state.ctx
    lang = lang_of(lang)
    check = c.store.get_ai_check(job_id) if JOB_ID_RE.match(job_id) else None
    if check is None:
        return err(lang, "not_found", 404)
    return {"status": check["status"], "demo": bool((check.get("result") or {}).get("demo")),
            "message": ai_message(check, lang)}


@router.post("/api/contact")
async def contact(request: Request):
    c = request.app.state.ctx
    try:
        data = await _body(request)
    except BadRequest as exc:
        return err("he", exc.code, exc.status)
    lang = lang_of(data.get("lang"))
    if is_bot(data):
        return {"ok": True, "message": t(lang, "contact_thanks")}
    email = valid_email(data.get("email"))
    if not email:
        return err(lang, "email", 400)
    phone = valid_phone(data.get("phone"))
    if phone is None:
        return err(lang, "phone", 400)
    if data.get("consent") not in (True, "true", "on", "1", 1):
        return err(lang, "consent", 400)
    ip = client_ip(request, c.settings.trust_proxy)
    ok, retry = c.limiter.hit("lead:" + ip, c.settings.leads_per_ip_per_hour, 3600)
    if not ok:
        return rate_limited(lang, retry)
    job_id = str(data.get("job_id") or "")
    job = c.store.get_job(job_id) if JOB_ID_RE.match(job_id) else None
    await run_in_threadpool(c.store.add_lead, "contact", email, job_id=job["id"] if job else None,
                            url=job["url"] if job else None, name=clean(data.get("name"), 100), phone=phone,
                            message=clean(data.get("message"), 2000), consent=True, lang=lang, ip=ip)
    return {"ok": True, "message": t(lang, "contact_thanks")}
