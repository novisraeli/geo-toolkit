"""JSON API v1 for a separate frontend: POST /api/v1/analyses, GET /api/v1/analyses/{id}, /health, /example.
Errors always look like {"error": {"code", "message", ...}}. Reference: docs/API.md."""

from __future__ import annotations

import hmac
import json
import math
import re
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import followups
from .analysis import API_VERSION, INCLUDE_ALL, build_analysis
from .api import JOB_ID_RE
from .export_md import render_markdown
from .i18n import t
from .jobs import Busy
from .schemas import Analysis, AnalysisCreate, AnalysisCreated, ErrorResponse, Health, Lang
from .security import MAX_JSON_BYTES, client_ip
from .urlcheck import UnsafeURL, check_public, normalize_url
from .v1_text import text

DOCS_DIR = Path(__file__).resolve().parents[1] / "docs"
ERRORS = {code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 413, 415, 422, 429, 503)}
MD_TYPES = ("text/markdown", "text/x-markdown")
MD_RESPONSES = {
    200: {"description": "The analysis as JSON; or, with `?format=md` or `Accept: text/markdown`, as Markdown for AI "
                         "agents (YAML front matter, the ranked insights with snippets and 'Done when' checks, the "
                         "checks, AI presence and AI plan; see docs/API.md)",
          "content": {"text/markdown": {"schema": {"type": "string"}}}},
    409: {"model": ErrorResponse, "description": "Markdown was asked for, but the analysis isn't finished yet "
                                                 "(`analysis_not_ready`, with Retry-After)"}}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, reason: str | None = None,
                 retry_after: int | None = None, fields: list | None = None):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message
        self.reason, self.retry_after, self.fields = reason, retry_after, fields

    def response(self) -> JSONResponse:
        body = {"code": self.code, "message": self.message}
        for k in ("reason", "retry_after", "fields"):
            if getattr(self, k) is not None:
                body[k] = getattr(self, k)
        headers = {"Retry-After": str(self.retry_after)} if self.retry_after else {}
        if self.status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return JSONResponse({"error": body}, status_code=self.status, headers=headers or None)


def message(lang: str, code: str, **fields) -> str:
    """Error text: the website's own wording when it has one (err_<code>), else the v1 table."""
    key = "err_" + code
    from .i18n import STRINGS
    return t(lang, key, **fields) if key in STRINGS.get(lang, {}) else text(lang, key, **fields)


def guard_post(request: Request) -> None:
    """Token (when API_TOKEN is set), JSON only, size cap, and Origin: a browser may only POST from an
    allowed frontend (CORS_ORIGINS) or from this host."""
    s = request.app.state.ctx.settings
    if s.api_token:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].strip().encode(), s.api_token.encode()):
            raise ApiError(401, "unauthorized", message("he", "unauthorized"))
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise ApiError(415, "unsupported_media_type", message("he", "bad_request"))
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_JSON_BYTES:
        raise ApiError(413, "payload_too_large", message("he", "too_large"))
    origin = request.headers.get("origin", "").rstrip("/")
    if origin and origin not in s.cors_origins and origin.split("://", 1)[-1] != request.headers.get("host", ""):
        raise ApiError(403, "forbidden", message("he", "forbidden"))


router = APIRouter(prefix="/api/v1", tags=["v1"])


@router.post("/analyses", status_code=202, response_model=AnalysisCreated, responses=ERRORS,
             dependencies=[Depends(guard_post)], summary="Start an analysis")
async def create_analysis(body: AnalysisCreate, request: Request):
    """Queues the audit and returns at once. Poll `status_url` (every 1-2 s) until `status` is done or error."""
    c = request.app.state.ctx
    ip = client_ip(request, c.settings.trust_proxy)
    job_id = await run_in_threadpool(_start, c, body, ip)
    url = f"/api/v1/analyses/{job_id}"
    return JSONResponse({"id": job_id, "status": "queued", "status_url": url, "lang": body.lang}, status_code=202,
                        headers={"Location": url})


def _start(c, body: AnalysisCreate, ip: str) -> str:
    lang = body.lang
    try:
        url = normalize_url(body.url.strip())
    except UnsafeURL as exc:
        raise ApiError(400, "invalid_url", message(lang, exc.code), reason=exc.code) from None
    ok, retry = c.limiter.hit("audit:" + ip, c.settings.audits_per_ip_per_hour, 3600)
    if not ok:
        raise ApiError(429, "rate_limited", message(lang, "rate_limited", minutes=max(1, math.ceil(retry / 60))),
                       retry_after=retry)
    if not c.settings.demo_site:
        try:
            check_public(url)
        except UnsafeURL as exc:
            raise ApiError(400, "invalid_url", message(lang, exc.code), reason=exc.code) from None
    include = tuple(body.include or INCLUDE_ALL)
    sections = {"ai_presence": _presence_start(c, include, body.email, ip), "ai_plan": _plan_start(c, include)}
    options = {"include": list(include), "profile": body.profile, "lang": lang}
    pending = any(s["status"] == "pending" for s in sections.values())
    try:
        job_id = c.jobs.submit(url, lang, ip, profile=body.profile, with_seo="seo" in include,
                               on_created=lambda jid: c.store.create_analysis(jid, options, sections),
                               after=followups.make_after(c, email=body.email, lang=lang) if pending else None)
    except Busy as exc:
        raise ApiError(429 if exc.code == "ip_busy" else 503, exc.code, message(lang, exc.code), retry_after=30) from None
    if body.email and "ai_presence" in include:
        c.store.add_lead("ai_check", body.email, job_id=job_id, url=url, consent=body.consent, lang=lang, ip=ip)
    return job_id


def _presence_start(c, include: tuple, email: str | None, ip: str) -> dict:
    if "ai_presence" not in include:
        return {"status": "skipped", "reason": "not_requested"}
    if not email:
        return {"status": "skipped", "reason": "email_required"}
    if not c.engine.capabilities().get("ai"):
        return {"status": "skipped", "reason": "not_available"}
    ok, _retry = c.limiter.hit("ai:" + ip, c.settings.ai_checks_per_ip_per_day, 86_400)
    return {"status": "pending"} if ok else {"status": "skipped", "reason": "rate_limited"}


def _plan_start(c, include: tuple) -> dict:
    if "ai_plan" not in include:
        return {"status": "skipped", "reason": "not_requested"}
    if c.settings.ai_plan_mode == "off":
        return {"status": "skipped", "reason": "disabled"}
    return {"status": "pending"} if c.engine.plan_available() else {"status": "skipped", "reason": "not_available"}


@router.get("/analyses/{analysis_id}", response_model=Analysis, responses={**ERRORS, **MD_RESPONSES},
            summary="Get an analysis")
def get_analysis(analysis_id: str, request: Request, response: Response,
                 lang: Optional[Lang] = Query(None, description="Render the texts in this language "
                                              "(default: the language it was created with)"),
                 fmt: Optional[Literal["json", "md"]] = Query(
                     None, alias="format", description="`md`: Markdown for AI agents (text/markdown), once the "
                     "analysis is finished (409 before). Default: JSON, or Markdown when the Accept header prefers "
                     "text/markdown")):
    """The whole analysis so far. Sections fill in as they finish; poll until `status` is done or error.
    `?format=md` (or `Accept: text/markdown`) returns the finished analysis as Markdown for AI agents."""
    a = _analysis(analysis_id, request, lang)
    response.headers["Vary"] = "Accept"
    if not wants_markdown(fmt, request.headers.get("accept", "")):
        return a
    if a["status"] in ("queued", "running"):
        raise ApiError(409, "analysis_not_ready", message(a["lang"], "analysis_not_ready"), retry_after=2)
    data = Analysis.model_validate(a).model_dump(mode="json")          # exactly what the JSON response carries
    return Response(render_markdown(data), media_type="text/markdown", headers={"Vary": "Accept"})


def wants_markdown(fmt: str | None, accept: str) -> bool:
    """?format= decides; else the Accept header: Markdown when it rates text/markdown higher than
    application/json (or the same, listed first). Wildcards (*/*) mean JSON."""
    if fmt:
        return fmt == "md"
    best: dict[str, tuple[float, int]] = {}
    for n, part in enumerate(accept.split(",")[:20]):
        kind, *params = [x.strip() for x in part.split(";")]
        q = 1.0
        for p in params:
            if p.lower().startswith("q="):
                try:
                    q = float(p[2:])
                except ValueError:
                    q = 0.0
        key = "md" if kind.lower() in MD_TYPES else "json" if kind.lower() == "application/json" else None
        if key and key not in best:
            best[key] = (q, n)
    md, js = best.get("md", (0.0, 0)), best.get("json", (0.0, 0))
    return md[0] > 0 and (md[0] > js[0] or (md[0] == js[0] and md[1] < js[1]))


def _analysis(analysis_id: str, request: Request, lang: str | None) -> dict:
    c = request.app.state.ctx
    job = c.jobs.status(analysis_id) if JOB_ID_RE.match(analysis_id) else None
    if job is None:
        raise ApiError(404, "analysis_not_found", message(lang or "he", "analysis_not_found"))
    lang = lang or job.get("lang") or "he"
    ai_row = c.store.get_ai_check(analysis_id)
    row = c.store.get_analysis(analysis_id) or _legacy_row(job, ai_row)
    row = _expire_follow_ups(c, job, row)
    modules = {**c.engine.capabilities(), "ai_plan": c.engine.plan_available()}
    return build_analysis(job, row, ai_row, lang, demo_site=c.settings.demo_site, modules=modules)


def _legacy_row(job: dict, ai_row: dict | None) -> dict:
    """A report started from the website (no v1 options): show its AI check if it has one."""
    return {"options": {}, "timings": {}, "updated": job.get("updated"),
            "sections": {"ai_presence": {"status": "done"} if ai_row else {"status": "skipped", "reason": "not_requested"},
                         "ai_plan": {"status": "skipped", "reason": "not_requested"}}}


def _expire_follow_ups(c, job: dict, row: dict) -> dict:
    """A follow-up still pending long after the audit finished (lost in a restart, stuck) -> error timeout."""
    if job["status"] != "done" or "id" not in row:
        return row
    pending = [k for k, s in row["sections"].items() if (s or {}).get("status") == "pending"]
    last = max(job.get("updated") or 0, row.get("updated") or 0)
    if pending and c.store.clock() - last > c.settings.ai_stage_timeout_s:
        c.store.update_analysis(row["id"], sections={k: {"status": "error", "reason": "timeout"} for k in pending},
                                only_pending=True)
        row = c.store.get_analysis(row["id"]) or row
    return row


@router.get("/health", response_model=Health, summary="Health and which parts are available")
def health(request: Request):
    c = request.app.state.ctx
    return {"status": "ok", "api_version": API_VERSION,
            "modules": {**c.engine.capabilities(), "ai_plan": c.engine.plan_available()},
            "ai_check_mode": "live" if c.settings.ai_live else "demo",
            "ai_plan_mode": c.settings.ai_plan_mode if c.settings.ai_plan_mode != "live" or c.settings.ai_plan_live
            else "demo", "demo_site": c.settings.demo_site}


@router.get("/example", response_model=Analysis, responses=ERRORS, summary="A fixed, complete example analysis")
def example(lang: Lang = Query("he")):
    """A realistic finished analysis (the bundled sample bakery, offline), for building the UI without
    running audits. The same file is in the repo: docs/example-analysis.<lang>.json."""
    path = DOCS_DIR / f"example-analysis.{lang}.json"
    if not path.is_file():
        raise ApiError(404, "example_missing", message(lang, "example_missing"))
    return JSONResponse(json.loads(path.read_text(encoding="utf-8")))


DOCS_CSP = ("default-src 'none'; script-src https://cdn.jsdelivr.net; style-src 'unsafe-inline' "
            "https://fonts.googleapis.com; font-src https://fonts.gstatic.com; img-src 'self' data: https:; "
            "connect-src 'self'; worker-src blob:; base-uri 'none'; frame-ancestors 'none'")


def docs_page(request: Request):
    """ReDoc for /api/v1/openapi.json. Its own CSP allows the ReDoc script from jsDelivr; nothing else does."""
    from fastapi.openapi.docs import get_redoc_html
    page = get_redoc_html(openapi_url="/api/v1/openapi.json", title="GEO toolkit API v1",
                          redoc_js_url="https://cdn.jsdelivr.net/npm/redoc@2.1.5/bundles/redoc.standalone.js")
    page.headers["Content-Security-Policy"] = DOCS_CSP
    return page


def error_fields(errors: list) -> list[dict]:
    out = []
    for e in errors[:10]:
        loc = [str(x) for x in e.get("loc", ()) if x != "body"]
        out.append({"field": ".".join(loc) or "body", "message": str(e.get("msg") or "")[:200]})
    return out


def request_lang(request: Request) -> str:
    q = request.query_params.get("lang")
    return q if q in ("he", "en") else "he"
