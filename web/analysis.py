"""A v1 analysis as the API returns it: the frontend's single source of truth (see docs/API.md).

build_analysis(job, row, ai_row, lang, ...) reads the stored audit job, the analysis row (options and
the follow-up sections) and the AI-check row, and renders everything in `lang` ('he' or 'en')."""

from __future__ import annotations

import datetime as dt

from . import analysis_sections as S
from .ai_insights import ai_items
from .i18n import t
from .insights import geo_items, merge, seo_items
from .v1_text import text

API_VERSION = "1.0.0"
INCLUDE_ALL = ("geo", "seo", "ai_presence", "ai_plan")
AUDIT_STEPS = ("fetch", "geo", "seo", "speed")
FOLLOW_UPS = ("ai_presence", "ai_plan")
STEP_STATE = {"pending": "pending", "done": "done", "skipped": "skipped", "error": "error"}


def iso(ts) -> str | None:
    if not isinstance(ts, (int, float)):
        return None
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def business_view(result: dict, lang: str) -> dict:
    b = result.get("business") or {}
    geo = result.get("geo") or {}
    profile = S.profile_view(geo, lang)
    name_he, name_en = str(b.get("name_he") or ""), str(b.get("name_en") or "")
    name = (name_he if lang == "he" else name_en) or str(b.get("name") or "") or name_he or name_en
    category = (b.get("category_he") if lang == "he" else b.get("category_en")) or b.get("category") or ""
    city = b.get(f"city_{lang}") or b.get("city") or ""       # no known name in this language: as the site writes it
    return {"name": name or None, "name_he": name_he or None, "name_en": name_en or None,
            "category": str(category) or None, "city": str(city) or None,
            "country": str(b.get("country") or "") or None, "phone": str(b.get("phone") or "") or None,
            "email": str(b.get("email") or "") or None, "domain": str(result.get("domain") or b.get("domain") or "") or None,
            "profile": profile["id"], "profile_label": profile["label"], "profile_reason": profile["reason"],
            "platform": S.platform_view(geo, lang)}


def _audit_section(name: str, job: dict, include: tuple, lang: str, build) -> dict:
    if name not in include:
        return S.section("skipped", lang, "not_requested")
    if job["status"] in ("queued", "running"):
        return S.section("pending", lang)
    if job["status"] == "error":
        return S.section("error", lang, "timeout" if job.get("error") == "timeout" else "failed")
    return build(job.get("result") or {}, lang)


def _follow_up(name: str, stored: dict, job: dict, lang: str) -> dict:
    if job["status"] == "error" and str((stored or {}).get("status") or "pending") == "pending":
        return {"status": "skipped", "reason": "audit_failed"}
    return stored or {"status": "pending"}


def _mirror(section: dict) -> tuple[str, str | None]:
    """A progress step that shows its section's status: (state, reason; the reason only when skipped or error)."""
    st = STEP_STATE.get(str(section.get("status")), "pending")
    return st, (section.get("reason") if st in ("skipped", "error") else None)


def progress_view(job: dict, sections: dict, lang: str) -> list[dict]:
    """The progress bar. Once the audit is done, `seo` and `speed` mirror their sections, so a PageSpeed
    run that had no key says error / needs_key instead of done."""
    states = {s.get("id"): s.get("state") for s in job.get("steps") or [] if isinstance(s, dict)}
    seo = sections.get("seo") or {}
    out = []
    for sid in AUDIT_STEPS:
        st, reason = states.get(sid) or "pending", None
        if job["status"] == "error" and st in ("pending", "active"):
            st = "error"
        elif job["status"] == "done" and sid == "seo":
            st, reason = _mirror(seo)
        elif job["status"] == "done" and sid == "speed":
            st, reason = _mirror(seo.get("pagespeed") or seo)    # no pagespeed part: SEO wasn't run at all
        out.append({"id": sid, "state": st, "label": t(lang, "step_" + sid), "reason": reason})
    for sid in FOLLOW_UPS:
        st, reason = _mirror(sections[sid])
        out.append({"id": sid, "state": st, "label": text(lang, "step_" + sid), "reason": reason})
    return out


def build_analysis(job: dict, row: dict | None, ai_row: dict | None, lang: str, *, demo_site: bool = False,
                   modules: dict | None = None, with_plan: bool = True) -> dict:
    """with_plan=False leaves the ai_plan section out (that's the dict geo_ai_plan is given)."""
    row = row or {"options": {}, "sections": {}, "timings": {}}
    opts, stored = row.get("options") or {}, row.get("sections") or {}
    include = tuple(opts.get("include") or INCLUDE_ALL)
    result = job.get("result") or {} if job["status"] == "done" else {}
    sections = {"geo": _audit_section("geo", job, include, lang, S.geo_section),
                "seo": _audit_section("seo", job, include, lang, S.seo_section),
                "ai_presence": S.ai_presence_section(_follow_up("ai_presence", stored.get("ai_presence"), job, lang),
                                                     ai_row, lang)}
    if with_plan:
        sections["ai_plan"] = S.ai_plan_section(_follow_up("ai_plan", stored.get("ai_plan"), job, lang), lang)
    if job["status"] in ("queued", "running"):
        status = job["status"]
    elif job["status"] == "error":
        status = "error"
    else:
        status = "running" if any(s["status"] == "pending" for s in sections.values()) else "done"

    geo_ok, seo_ok, ai_ok = (sections[k]["status"] == "done" for k in ("geo", "seo", "ai_presence"))
    ai_res = (ai_row or {}).get("result") if ai_ok else None
    problem = (result.get("geo") or {}).get("problem")
    insights = merge(geo_items(result.get("geo") or {}, lang) if geo_ok else [],
                     seo_items(S.seo_part(result, lang).get("checks") or [], lang,
                               (result.get("geo") or {}).get("platform")) if seo_ok else [],
                     ai_items(ai_res, lang, result.get("business")) if ai_ok else [],
                     placeholder=isinstance(problem, dict) and problem.get("kind") == "placeholder",
                     unreadable=isinstance(problem, dict) and problem.get("kind") in ("challenge", "blocked",
                                                                                      "unreachable"))
    ai = sections["ai_presence"]
    out = {
        "id": job["id"], "status": status, "lang": lang,
        "url": job.get("url"), "final_url": result.get("url") or None,
        "created_at": iso(job.get("created")), "updated_at": iso(max(job.get("updated") or 0, row.get("updated") or 0)),
        "progress": progress_view(job, {**sections, "ai_plan": sections.get("ai_plan") or {"status": "pending"}}, lang),
        "error": None,
        "business": business_view(result, lang) if result else None,
        "scores": {"geo": sections["geo"].get("score") if geo_ok else None,
                   "seo": sections["seo"].get("score") if seo_ok else None,
                   "ai_presence": {"mention_rate": ai.get("mention_rate"), "verdict": ai.get("verdict"),
                                   "demo": ai.get("demo")} if ai_ok else None},
        "insights": insights,
        "sections": sections,
        "meta": meta_view(job, row, result, sections, demo_site, modules, include),
    }
    if status == "error":
        code = "timeout" if job.get("error") == "timeout" else "failed"
        out["error"] = {"code": code, "message": t(lang, "job_" + ("timeout" if code == "timeout" else "failed"))}
    return out


def meta_view(job: dict, row: dict, result: dict, sections: dict, demo_site: bool, modules: dict | None,
              include: tuple) -> dict:
    timings = {**(result.get("timings") or {}), **(row.get("timings") or {})}
    plan = sections.get("ai_plan") or {}
    ps = (sections["seo"].get("pagespeed") or {}) if sections["seo"]["status"] == "done" else {}
    return {"api_version": API_VERSION, "result_version": result.get("version"),
            "include": list(include), "profile_requested": (row.get("options") or {}).get("profile"),
            "timings_ms": timings, "modules": modules or result.get("modules") or {},
            "demo_flags": {"site": bool(demo_site),
                           "pagespeed": bool(demo_site and ps.get("status") == "done"),
                           "ai_presence": bool(sections["ai_presence"].get("demo")),
                           "ai_plan": bool(plan.get("demo"))}}
