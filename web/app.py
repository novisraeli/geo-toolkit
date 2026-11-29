"""FastAPI app. Run:  python -m uvicorn web.app:app --port 8000

create_app() builds an app with its own settings, storage and engine, so tests can make isolated
apps with fakes; `app` below is the one uvicorn serves."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware

from .config import Settings, load_settings
from .engine import Engine
from .jobs import JobManager
from .limits import RateLimiter
from .security import SECURITY_HEADERS
from .store import Store

WEB_DIR = Path(__file__).resolve().parent
V1 = "/api/v1"
log = logging.getLogger("geo_web")


class PathCORS:
    """CORS for the v1 API only: the website's own /api/ endpoints stay same-origin."""

    def __init__(self, app, prefix: str, **kw):
        self.app, self.prefix, self.cors = app, prefix, CORSMiddleware(app, **kw)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(self.prefix):
            await self.cors(scope, receive, send)
        else:
            await self.app(scope, receive, send)


@dataclass
class AppContext:
    settings: Settings
    store: Store
    engine: Engine
    jobs: JobManager
    limiter: RateLimiter
    _budget: object = field(default=None, repr=False)

    def budget(self):
        """geo_ai_light.Budget for LIVE checks (same data/app.db), or None in demo mode."""
        if not self.settings.ai_live:
            return None
        if self._budget is None:
            ai = self.engine.module("geo_ai_light")
            if ai is None or not hasattr(ai, "Budget"):
                return None
            self._budget = ai.Budget(str(self.settings.db_path), daily_limit=self.settings.ai_daily_limit,
                                     daily_usd=self.settings.ai_daily_usd)
        return self._budget


def _session_factories(settings: Settings):
    if not settings.demo_site:
        return None, None
    from .demo import DemoSession
    return (lambda deadline: DemoSession(deadline=deadline)), (lambda deadline: DemoSession(deadline=deadline))


def create_app(settings: Settings | None = None, *, engine: Engine | None = None, session_factory=None,
               pagespeed_session_factory=None) -> FastAPI:
    settings = settings or load_settings()
    store = Store(settings.db_path, ttl_days=settings.result_ttl_days, salt=settings.ip_salt)
    engine = engine or Engine(settings)
    demo_sf, demo_psf = _session_factories(settings)
    jobs = JobManager(store, engine, settings, session_factory=session_factory or demo_sf,
                      pagespeed_session_factory=pagespeed_session_factory or demo_psf)
    @asynccontextmanager
    async def lifespan(_app):
        yield
        jobs.close()
        store.close()

    # No /docs for the website: that page loads scripts from a CDN, which the CSP (rightly) blocks. The v1 API
    # has its schema at /api/v1/openapi.json and ReDoc at /api/v1/docs (own CSP), unless API_DOCS=0.
    from .analysis import API_VERSION
    app = FastAPI(title="GEO toolkit API", version=API_VERSION, docs_url=None, redoc_url=None,
                  openapi_url=V1 + "/openapi.json" if settings.api_docs else None, lifespan=lifespan,
                  description="Website in, GEO / SEO / AI-presence insights out. Guide: docs/API.md.")
    app.state.ctx = AppContext(settings=settings, store=store, engine=engine, jobs=jobs, limiter=RateLimiter())

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if request.url.path.startswith(V1 + "/"):          # read cross-origin by the frontend (CORS decides)
            response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
        return response

    app.add_middleware(PathCORS, prefix=V1 + "/", allow_origins=list(settings.cors_origins),
                       allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Authorization", "Content-Type"],
                       expose_headers=["Retry-After", "Location"], max_age=600)

    from .api import router as api_router
    from .api_v1 import ApiError, docs_page, error_fields, message, request_lang
    from .api_v1 import router as v1_router
    from .pages import not_found
    from .pages import router as pages_router
    app.include_router(api_router, include_in_schema=False)
    app.include_router(v1_router)
    app.include_router(pages_router, include_in_schema=False)
    if settings.api_docs:
        app.add_api_route(V1 + "/docs", docs_page, include_in_schema=False)

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError):
        return exc.response()

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if not request.url.path.startswith(V1 + "/"):
            return await request_validation_exception_handler(request, exc)
        lang = request_lang(request)
        return ApiError(422, "validation_error", message(lang, "validation_error"),
                        fields=error_fields(exc.errors())).response()
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        path = request.url.path
        if path.startswith(V1 + "/"):
            code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "error")
            msg = message(request_lang(request), "bad_request" if exc.status_code != 404 else "analysis_not_found")
            return ApiError(exc.status_code, code, msg).response()
        if exc.status_code == 404 and not path.startswith(("/api/", "/static/")):
            return not_found(request, "en" if path == "/en" or path.startswith("/en/") else "he")
        return JSONResponse({"error": "not_found" if exc.status_code == 404 else "error"},
                            status_code=exc.status_code)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"ok": True, "modules": engine.capabilities()}

    return app


app = create_app()
