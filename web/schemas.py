"""Pydantic models of the v1 JSON API. They drive /api/v1/openapi.json and the docs; docs/API.md
explains each field in plain words. Responses are validated against them before they're sent."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .security import valid_email

Lang = Literal["he", "en"]
Part = Literal["geo", "seo", "ai_presence", "ai_plan"]
ProfileId = Literal["general", "local_shop", "restaurant", "clinic", "professional_service", "home_service", "b2b"]
SectionStatus = Literal["pending", "done", "error", "skipped"]
Impact = Literal["high", "medium", "low"]
Effort = Literal["easy", "medium", "hard"]


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


# ------------------------------------------------------------------ request
class AnalysisCreate(BaseModel):
    """Start an analysis of one website."""
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [
        {"url": "www.classerica.com", "lang": "he", "email": "owner@example.co.il", "consent": True}]})

    url: str = Field(..., min_length=1, max_length=2000, description="The business's website. 'example.co.il' "
                     "is fine: https:// is added. Only public http/https sites on ports 80/443.")
    lang: Lang = Field("he", description="Language of every text in the response. Can be switched later "
                       "with GET ?lang=.")
    include: Optional[list[Part]] = Field(None, min_length=1, description="Parts to run. Default: all four.")
    email: Optional[str] = Field(None, max_length=254, description="Needed for ai_presence (it costs money "
                                 "when live). Stored as a lead.")
    consent: bool = Field(False, description="The visitor agreed to be contacted (stored with the lead).")
    profile: Optional[ProfileId] = Field(None, description="Force a business type instead of detecting it.")

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        if v is None or not str(v).strip():
            return None
        email = valid_email(v)
        if not email:
            raise ValueError("not a valid email address")
        return email

    @field_validator("include")
    @classmethod
    def _include(cls, v):
        return list(dict.fromkeys(v)) if v else v


class AnalysisCreated(Model):
    id: str
    status: Literal["queued"]
    status_url: str = Field(..., description="Poll this (GET) until status is done or error.")
    lang: Lang


# ------------------------------------------------------------------- errors
class FieldError(Model):
    field: str
    message: str


class ErrorBody(Model):
    code: str = Field(..., description="Stable, machine-readable: invalid_url, validation_error, unauthorized, "
                      "rate_limited, ip_busy, server_busy, analysis_not_found, payload_too_large, ...")
    message: str = Field(..., description="Plain-language text in the request's language.")
    reason: Optional[str] = Field(None, description="More detail, e.g. why a URL was refused (private, dns, ...).")
    retry_after: Optional[int] = Field(None, description="Seconds to wait (also in the Retry-After header).")
    fields: Optional[list[FieldError]] = None


class ErrorResponse(Model):
    error: ErrorBody


# ----------------------------------------------------------------- insights
class Snippet(Model):
    type: str = Field(..., description="robots.txt | json-ld | meta | llms.txt | text")
    language: str = Field(..., description="'code', or 'he' / 'en' for text that goes on the site")
    dir: Literal["rtl", "ltr"]
    code: str


class Insight(Model):
    id: str = Field(..., description="Stable id, '<source>:<name>', e.g. geo:schema, seo:title, ai_presence:src")
    source: Literal["geo", "seo", "ai_presence"]
    title: str
    why: str
    how: str
    impact: Impact
    effort: Effort
    priority: int = Field(..., description="1 = do first")
    rank_score: float = Field(..., description="impact x ease x source weight (see docs/API.md)")
    snippet: Optional[Snippet] = None
    where_to_put: Optional[list[str]] = Field(None, description="Steps on the detected website platform")
    evidence: str = Field("", description="What we found, in short")
    status: str = Field(..., description="fail | warn | optional")
    related: list[str] = Field(default_factory=list, description="Ids of findings merged into this one")
    demo: bool = Field(False, description="Built from sample (demo) data: label it as such")


# ----------------------------------------------------------------- business
class Platform(Model):
    id: str
    name: str
    seo_plugin: Optional[str] = None


class Business(Model):
    name: Optional[str] = None
    name_he: Optional[str] = None
    name_en: Optional[str] = None
    category: Optional[str] = None
    city: Optional[str] = Field(None, description="In the response language when we know the place (common Israeli "
                                "cities and towns); otherwise as the site writes it (site text, may be Hebrew in English)")
    country: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = Field(None, description="The business's public email, as found on the site")
    domain: Optional[str] = None
    profile: str
    profile_label: str
    profile_reason: str
    platform: Platform


class AiScore(Model):
    mention_rate: Optional[float] = Field(None, description="0-1: share of recommendation answers naming you")
    verdict: Optional[str] = Field(None, description="visible | sometimes | not_visible | no_category | no_data")
    demo: Optional[bool] = None


class Scores(Model):
    geo: Optional[int] = Field(None, description="0-100, AI readiness; null when AI crawlers can't read the site "
                               "(a bot wall, a block page or no answer) or the homepage is a 'coming soon' "
                               "placeholder: show sections.geo.problem.message instead")
    seo: Optional[int] = Field(None, description="0-100; stays null when no SEO check could be run "
                               "(e.g. a bot wall) and for a placeholder page, see sections.geo.problem")
    ai_presence: Optional[AiScore] = None


class ProgressStep(Model):
    id: str = Field(..., description="fetch | geo | seo | speed | ai_presence | ai_plan")
    state: str = Field(..., description="pending | active | done | skipped | error")
    label: str
    reason: Optional[str] = Field(None, description="When skipped or error: the section's reason code (e.g. "
                                  "speed: needs_key), else null")


# ----------------------------------------------------------------- sections
class Section(Model):
    status: SectionStatus
    reason: Optional[str] = Field(None, description="Why it's skipped or failed (see docs/API.md)")
    message: Optional[str] = Field(None, description="The reason in plain words, in the response language")


class Check(Model):
    id: str
    status: str = Field(..., description="pass | warn | fail | info | unknown")
    status_label: str
    title: str
    found: str
    why: str
    fix: str
    weight: float = 0
    less_relevant: bool = Field(False, description="Matters less for this business type (not scored)")
    note: Optional[str] = None
    snippet: Optional[str] = None
    group: Optional[str] = Field(None, description="SEO only: page | speed")


class Crawler(Model):
    bot: str
    kind: str = Field(..., description="search (scored) | training (reported only)")
    allowed: Optional[bool] = None
    purpose: str
    note: Optional[str] = None


class ProfileInfo(Model):
    id: str
    label: str
    source: str = Field(..., description="detected | chosen | default")
    reason: str


class Problem(Model):
    kind: str
    message: str


class GeoSection(Section):
    score: Optional[int] = None
    profile: Optional[ProfileInfo] = None
    platform: Optional[Platform] = None
    checks: list[Check] = Field(default_factory=list)
    crawlers: list[Crawler] = Field(default_factory=list)
    problem: Optional[Problem] = None
    notes: list[str] = Field(default_factory=list)


class PageSpeed(Section):
    strategy: Optional[str] = None
    performance: Optional[int] = Field(None, description="0-100 Lighthouse performance score (mobile)")
    lab: Optional[dict[str, Any]] = Field(None, description="lcp_ms, cls, tbt_ms, fcp_ms, si_ms")
    field: Optional[dict[str, Any]] = Field(None, description="Real-user data (CrUX) when Google has it")
    opportunities: list[dict[str, Any]] = Field(default_factory=list)


class SeoSection(Section):
    score: Optional[int] = None
    checks: list[Check] = Field(default_factory=list)
    pagespeed: Optional[PageSpeed] = None


class AiEngine(Model):
    id: str
    label: str
    asked: int = 0
    mentioned: int = 0
    recommended: int = 0
    discovery_asked: int = 0
    cited_own_site: int = 0
    best_rank: Optional[int] = None
    brand_known: Optional[bool] = None
    errors: int = 0


class AiPresenceSection(Section):
    demo: Optional[bool] = Field(None, description="true = sample answers, not real AI answers")
    questions_lang: Optional[str] = None
    mention_rate: Optional[float] = None
    verdict: Optional[str] = None
    verdict_text: Optional[str] = None
    summary: list[str] = Field(default_factory=list)
    engines: list[AiEngine] = Field(default_factory=list)
    competitors: list[dict[str, Any]] = Field(default_factory=list, description="[{name, count}]")
    sources: list[dict[str, Any]] = Field(default_factory=list, description="[{domain, count, own}]")
    questions: list[dict[str, Any]] = Field(default_factory=list, description="[{type, text}]")
    answers: list[dict[str, Any]] = Field(default_factory=list)
    cost_estimate_usd: float = 0.0


class PlanStep(Model):
    title: str
    why: str = ""
    how: str = ""
    effort: Optional[str] = None


class AiPlanSection(Section):
    demo: Optional[bool] = None
    lang: Optional[str] = Field(None, description="The plan is written once, in the language first asked for")
    summary: Optional[str] = None
    steps: list[PlanStep] = Field(default_factory=list)
    quick_wins: list[str] = Field(default_factory=list)
    model: Optional[str] = None
    cost_usd: float = 0.0


class Sections(Model):
    geo: GeoSection
    seo: SeoSection
    ai_presence: AiPresenceSection
    ai_plan: AiPlanSection


# ----------------------------------------------------------------- analysis
class DemoFlags(Model):
    site: bool = Field(False, description="DEMO_SITE: a bundled sample site was audited, not the URL")
    pagespeed: bool = Field(False, description="Canned speed data (demo site)")
    ai_presence: bool = Field(False, description="Sample AI answers")
    ai_plan: bool = Field(False, description="Sample plan")


class Meta(Model):
    api_version: str
    result_version: Optional[int] = None
    include: list[str]
    profile_requested: Optional[str] = None
    timings_ms: dict[str, int] = Field(default_factory=dict)
    modules: dict[str, bool] = Field(default_factory=dict)
    demo_flags: DemoFlags


class JobError(Model):
    code: str = Field(..., description="timeout | failed")
    message: str


class Analysis(Model):
    id: str
    status: Literal["queued", "running", "done", "error"]
    lang: Lang
    url: Optional[str] = None
    final_url: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    progress: list[ProgressStep]
    error: Optional[JobError] = None
    business: Optional[Business] = None
    scores: Scores
    insights: list[Insight]
    sections: Sections
    meta: Meta


class Health(Model):
    status: Literal["ok"]
    api_version: str
    modules: dict[str, bool]
    ai_check_mode: str
    ai_plan_mode: str
    demo_site: bool
