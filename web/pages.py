"""HTML pages: landing (/ and /en), report (/r/{id} and /en/r/{id}), privacy (/privacy, /en/privacy),
the AI-result fragment,
a no-JavaScript form fallback (POST /audit), and the 404 page."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool

from .api import JOB_ID_RE, report_path, start_audit
from .i18n import DIR, js_strings, t
from .jobs import STEPS
from .report import ai_view, build_report
from .security import HONEYPOT_FIELD, BadRequest, check_same_origin, client_ip, lang_of

router = APIRouter()
ENV = Environment(loader=FileSystemLoader(str(Path(__file__).resolve().parent / "templates")),
                  autoescape=select_autoescape(default=True, default_for_string=True), trim_blocks=True,
                  lstrip_blocks=True)


def render(request: Request, name: str, lang: str, status: int = 200, **ctx) -> HTMLResponse:
    c = request.app.state.ctx
    page = {
        "lang": lang, "dir": DIR[lang], "t": lambda key, **kw: t(lang, key, **kw),
        "js_strings": js_strings(lang), "demo_site": c.settings.demo_site, "honeypot": HONEYPOT_FIELD,
        "home_url": "/en" if lang == "en" else "/", "other_lang": "he" if lang == "en" else "en",
        "privacy_url": "/en/privacy" if lang == "en" else "/privacy",
    }
    page.update(ctx)
    page.setdefault("other_url", "/" if lang == "en" else "/en")
    return HTMLResponse(ENV.get_template(name).render(**page), status_code=status)


def not_found(request: Request, lang: str) -> HTMLResponse:
    return render(request, "not_found.html", lang, status=404)


def pending_steps(lang: str) -> list[dict]:
    return [{"id": s, "state": "pending", "label": t(lang, "step_" + s), "state_label": t(lang, "state_pending")}
            for s in STEPS]


@router.get("/", response_class=HTMLResponse)
def index_he(request: Request):
    return render(request, "index.html", "he", steps=pending_steps("he"))


@router.get("/en", response_class=HTMLResponse)
def index_en(request: Request):
    return render(request, "index.html", "en", steps=pending_steps("en"))


@router.get("/privacy", response_class=HTMLResponse)
def privacy_he(request: Request):
    return render(request, "privacy.html", "he", other_url="/en/privacy")


@router.get("/en/privacy", response_class=HTMLResponse)
def privacy_en(request: Request):
    return render(request, "privacy.html", "en", other_url="/privacy")


@router.post("/audit")
async def audit_form(request: Request):
    """Works without JavaScript: a normal form post, then a redirect to the report page."""
    c = request.app.state.ctx
    try:
        check_same_origin(request)
    except BadRequest:
        return not_found(request, "he")
    body = (await request.body())[:4096].decode("utf-8", "replace")
    form = {k: v[0] for k, v in parse_qs(body).items()}
    lang = lang_of(form.get("lang"))
    if form.get(HONEYPOT_FIELD):
        return RedirectResponse("/en" if lang == "en" else "/", status_code=303)
    job_id, error = await run_in_threadpool(start_audit, c, form.get("url", ""), lang,
                                            client_ip(request, c.settings.trust_proxy))
    if error is not None:
        return render(request, "index.html", lang, status=error.status_code, steps=pending_steps(lang),
                      error=json.loads(error.body)["message"], url_value=form.get("url", "")[:200])
    return RedirectResponse(report_path(job_id, lang), status_code=303)


def _report(request: Request, job_id: str, lang: str):
    c = request.app.state.ctx
    job = c.jobs.status(job_id) if JOB_ID_RE.match(job_id) else None
    if job is None:
        return not_found(request, lang)
    other = report_path(job_id, "he" if lang == "en" else "en")
    common = {"job_id": job_id, "other_url": other, "share_url": str(request.url_for("report_he", job_id=job_id))
              if lang == "he" else str(request.url_for("report_en", job_id=job_id))}
    if job["status"] != "done":
        steps = [{**s, "label": t(lang, "step_" + s["id"]), "state_label": t(lang, "state_" + s["state"])}
                 for s in job["steps"]]
        error = None
        if job["status"] == "error":
            error = t(lang, "job_timeout" if job["error"] == "timeout" else "job_failed")
        return render(request, "progress.html", lang, steps=steps, error=error, url=job["url"], **common)
    view = build_report(job, lang)
    ai = ai_view(c.store.get_ai_check(job_id), lang)
    return render(request, "report.html", lang, r=view, ai=ai, ai_available=view["modules"].get("ai", False),
                  **common)


@router.get("/r/{job_id}", response_class=HTMLResponse, name="report_he")
def report_he(request: Request, job_id: str):
    return _report(request, job_id, "he")


@router.get("/en/r/{job_id}", response_class=HTMLResponse, name="report_en")
def report_en(request: Request, job_id: str):
    return _report(request, job_id, "en")


@router.get("/r/{job_id}/ai", response_class=HTMLResponse)
def ai_fragment(request: Request, job_id: str, lang: str = "he"):
    """The AI-result block alone, rendered (and escaped) on the server; the page script swaps it in."""
    c = request.app.state.ctx
    lang = lang_of(lang)
    row = c.store.get_ai_check(job_id) if JOB_ID_RE.match(job_id) else None
    if row is None:
        return HTMLResponse("", status_code=404)
    return render(request, "_ai_result.html", lang, ai=ai_view(row, lang), job_id=job_id)
