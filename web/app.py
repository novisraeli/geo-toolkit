"""FastAPI app. Run:  python -m uvicorn web.app:app --port 8000

create_app() builds an app with its own settings, storage and engine, so tests can make isolated
apps with fakes; `app` below is the one uvicorn serves."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from .config import Settings, load_settings
from .engine import Engine
from .jobs import JobManager
from .limits import RateLimiter
from .security import SECURITY_HEADERS
from .store import Store

WEB_DIR = Path(__file__).resolve().parent
log = logging.getLogger("geo_web")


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

    # No /docs: its page loads scripts from a CDN, which the CSP (rightly) blocks.
    app = FastAPI(title="GEO website", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.ctx = AppContext(settings=settings, store=store, engine=engine, jobs=jobs, limiter=RateLimiter())

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    from .api import router as api_router
    app.include_router(api_router)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static"), check_dir=False), name="static")

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "modules": engine.capabilities()}

    return app


app = create_app()
