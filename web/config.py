"""Settings for the website, read from environment variables (see web/README.md).

API key VALUES are read here and kept in memory only; they are never logged or rendered."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

AI_KEY_ENV = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
              "gemini": "GEMINI_API_KEY", "perplexity": "PERPLEXITY_API_KEY"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    return default if not raw else raw in ("1", "true", "yes", "on")


@dataclass
class Settings:
    data_dir: Path = ROOT / "data"
    result_ttl_days: int = 30
    # audits
    max_pages: int = 5
    job_timeout_s: int = 120             # whole audit, including PageSpeed
    max_requests_per_job: int = 60       # HTTP requests one audit may make to the scanned site
    audit_workers: int = 4               # audits running at once (global)
    max_active_jobs: int = 12            # queued + running (global); more -> "busy, try again"
    max_active_per_ip: int = 2
    audits_per_ip_per_hour: int = 15
    run_pagespeed: bool = True
    pagespeed_key: str = ""
    # light AI check
    ai_mode: str = "demo"                # demo | live. Live spends money; it needs explicit opt-in.
    ai_engines: tuple = ("gemini", "perplexity")
    ai_keys: dict = field(default_factory=dict)
    ai_daily_limit: int | None = None    # None -> geo_ai_light's own default / env
    ai_daily_usd: float | None = None
    ai_checks_per_ip_per_day: int = 5
    leads_per_ip_per_hour: int = 10
    # offline demo: every audit reads the bundled sample site instead of the internet
    demo_site: bool = False
    trust_proxy: bool = False            # read the client IP from X-Forwarded-For (behind a proxy)
    ip_salt: str = "geo-web"
    # JSON API v1 (/api/v1, for a separate frontend)
    cors_origins: tuple = ("http://localhost:3000", "http://localhost:5173")
    api_token: str = ""                  # set -> v1 POSTs need "Authorization: Bearer <token>"
    api_docs: bool = True                # /api/v1/docs (ReDoc) and /api/v1/openapi.json
    ai_stage_timeout_s: int = 300        # AI presence / AI plan still pending after this -> error "timeout"
    # AI-written GEO plan (geo_ai_plan.py): off | demo | live. Live spends money; explicit opt-in.
    ai_plan_mode: str = "demo"
    ai_plan_key: str = ""                # ANTHROPIC_API_KEY, read only when AI_PLAN_MODE=live

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def ai_live(self) -> bool:
        return self.ai_mode == "live" and bool(self.ai_keys)

    @property
    def ai_plan_live(self) -> bool:
        return self.ai_plan_mode == "live" and bool(self.ai_plan_key)


def _origins(raw: str | None) -> tuple:
    if raw is None or not raw.strip():
        return Settings.cors_origins
    return tuple(o.strip().rstrip("/") for o in raw.split(",") if o.strip())


def load_settings() -> Settings:
    mode = os.environ.get("AI_CHECK_MODE", "demo").strip().lower()
    mode = mode if mode in ("demo", "live") else "demo"
    engines = tuple(e.strip() for e in os.environ.get("AI_CHECK_ENGINES", "gemini,perplexity").split(",")
                    if e.strip() in AI_KEY_ENV)[:2] or ("gemini", "perplexity")
    # Keys are only collected in live mode, so demo mode can't spend money even by mistake.
    keys = {e: os.environ.get(AI_KEY_ENV[e], "") for e in engines} if mode == "live" else {}
    daily_limit = os.environ.get("AI_CHECK_DAILY_LIMIT", "").strip()
    daily_usd = os.environ.get("AI_CHECK_DAILY_USD", "").strip()
    plan_mode = os.environ.get("AI_PLAN_MODE", "demo").strip().lower()
    plan_mode = plan_mode if plan_mode in ("off", "demo", "live") else "demo"
    return Settings(
        data_dir=Path(os.environ.get("GEO_WEB_DATA_DIR") or ROOT / "data"),
        result_ttl_days=_int("RESULT_TTL_DAYS", 30),
        max_pages=max(1, min(_int("AUDIT_MAX_PAGES", 5), 8)),
        job_timeout_s=_int("AUDIT_TIMEOUT_S", 120),
        audit_workers=max(1, _int("AUDIT_WORKERS", 4)),
        max_active_jobs=max(1, _int("AUDIT_MAX_ACTIVE", 12)),
        max_active_per_ip=max(1, _int("AUDIT_MAX_ACTIVE_PER_IP", 2)),
        audits_per_ip_per_hour=_int("AUDITS_PER_IP_PER_HOUR", 15),
        run_pagespeed=_flag("RUN_PAGESPEED", True),
        pagespeed_key=os.environ.get("PAGESPEED_API_KEY", ""),
        ai_mode=mode,
        ai_engines=engines,
        ai_keys={e: k for e, k in keys.items() if k},
        ai_daily_limit=int(daily_limit) if daily_limit.isdigit() else None,
        ai_daily_usd=_float("AI_CHECK_DAILY_USD", 0.0) if daily_usd else None,
        ai_checks_per_ip_per_day=_int("AI_CHECKS_PER_IP_PER_DAY", 5),
        leads_per_ip_per_hour=_int("LEADS_PER_IP_PER_HOUR", 10),
        demo_site=_flag("DEMO_SITE"),
        trust_proxy=_flag("TRUST_PROXY"),
        ip_salt=os.environ.get("IP_HASH_SALT", "geo-web"),
        cors_origins=_origins(os.environ.get("CORS_ORIGINS")),
        api_token=os.environ.get("API_TOKEN", "").strip(),
        api_docs=_flag("API_DOCS", True),
        ai_stage_timeout_s=max(30, _int("AI_STAGE_TIMEOUT_S", 300)),
        ai_plan_mode=plan_mode,
        # Like the AI check keys: read only in live mode, so demo mode can't spend money by mistake.
        ai_plan_key=os.environ.get("ANTHROPIC_API_KEY", "").strip() if plan_mode == "live" else "",
    )
