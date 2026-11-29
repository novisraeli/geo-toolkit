"""The `sections` of a v1 analysis: geo, seo (+ pagespeed), ai_presence and ai_plan, in Hebrew or English.

Every section has {"status": pending|done|error|skipped, "reason": code|null, "message": text|null}
and, when done, its data. Built from stored data, so any language can be rendered at any time."""

from __future__ import annotations

from .i18n_checks import PROFILE_LABELS
from .report import check_view
from .v1_text import CRAWLER_PURPOSE_HE, PLATFORM_HE, crawler_note, profile_reason, text

REFUSAL_REASON = {"daily_limit": "budget", "daily_usd": "budget", "domain_recent": "recent", "email_recent": "recent"}


def section(status: str, lang: str, reason: str | None = None, /, **data) -> dict:
    return {"status": status, "reason": reason, "message": text(lang, f"reason_{reason}") if reason else None, **data}


def _check(c: dict, lang: str, source: str) -> dict:
    v = check_view(c, lang, source)
    out = {k: v[k] for k in ("id", "status", "status_label", "title", "found", "why", "fix", "weight", "snippet")}
    out.update(less_relevant=v["less"], note=v["note"] or None, snippet=v["snippet"] or None)
    return out


def profile_view(geo: dict, lang: str) -> dict:
    p = geo.get("profile") if isinstance(geo.get("profile"), dict) else {}
    pid = str(p.get("id") or "general")
    labels = PROFILE_LABELS.get(pid, (pid, pid))
    label = labels[0] if lang == "he" else labels[1]
    source = str(p.get("source") or "detected")
    return {"id": pid, "label": label, "source": source,
            "reason": profile_reason(str(p.get("reason") or ""), lang, label, source)}


def platform_view(geo: dict, lang: str) -> dict:
    p = geo.get("platform") if isinstance(geo.get("platform"), dict) else {}
    pid = str(p.get("id") or "custom")
    name = str(p.get("name") or "")
    return {"id": pid, "name": PLATFORM_HE.get(pid, name) if lang == "he" else name,
            "seo_plugin": str(p.get("seo_plugin") or "") or None}


def geo_section(result: dict, lang: str) -> dict:
    geo = result.get("geo") or {}
    problem = geo.get("problem") if isinstance(geo.get("problem"), dict) else None
    crawlers = [{"bot": str(c.get("bot") or ""), "kind": str(c.get("kind") or ""), "allowed": c.get("allowed"),
                 "purpose": CRAWLER_PURPOSE_HE.get(str(c.get("bot")), "") if lang == "he" else str(c.get("purpose") or ""),
                 "note": crawler_note(c.get("note"), lang) or None}
                for c in geo.get("crawlers") or [] if isinstance(c, dict)]
    checks = [_check(c, lang, "geo") for c in geo.get("checks") or [] if isinstance(c, dict)]
    return section("done", lang, score=geo.get("score"), profile=profile_view(geo, lang),
                   platform=platform_view(geo, lang), checks=checks, crawlers=crawlers,
                   problem={"kind": str(problem.get("kind") or ""),
                            "message": str(problem.get("message_he" if lang == "he" else "message") or "")}
                   if problem else None,
                   notes=[str(n) for n in (geo.get("notes_he") if lang == "he" else geo.get("notes")) or []][:5])


def seo_part(result: dict, lang: str) -> dict:
    by_lang = (result.get("seo") or {}).get("by_lang") or {}
    return by_lang.get(lang) or by_lang.get("en") or by_lang.get("he") or {}


def pagespeed_view(result: dict, lang: str) -> dict:
    ps = result.get("pagespeed") or {}
    data = ps.get("data") if isinstance(ps.get("data"), dict) else None
    if not ps.get("available") or data is None:
        return section("skipped", lang, "disabled")
    if data.get("status") == "ok":
        opps = [{"id": str(o.get("id") or ""), "kind": str(o.get("kind") or ""), "savings_ms": o.get("savings_ms")}
                for o in data.get("opportunities") or [] if isinstance(o, dict)]
        return section("done", lang, strategy=data.get("strategy") or "mobile", performance=data.get("performance"),
                       lab=data.get("lab") or {}, field=data.get("field"), opportunities=opps)
    err = str(data.get("error") or "")
    reason = "needs_key" if err in ("quota", "bad_key") and not ps.get("has_key") else \
        "quota" if err == "quota" else "needs_key" if err == "bad_key" else "pagespeed_failed"
    return section("error", lang, reason)


def seo_section(result: dict, lang: str) -> dict:
    seo = result.get("seo") or {}
    if not seo.get("available"):
        return section("skipped", lang, "not_available", pagespeed=section("skipped", lang, "not_available"))
    if seo.get("error"):
        return section("error", lang, "module_error", pagespeed=pagespeed_view(result, lang))
    part = seo_part(result, lang)
    checks = []
    for c in part.get("checks") or []:
        if isinstance(c, dict):
            v = _check(c, lang, "seo")
            v["group"] = "speed" if str(c.get("id") or "").startswith("speed_") else "page"
            checks.append(v)
    return section("done", lang, score=part.get("score"), checks=checks, pagespeed=pagespeed_view(result, lang))


def ai_presence_section(stored: dict, row: dict | None, lang: str) -> dict:
    """stored: the analysis row's ai_presence entry; row: the ai_checks row (the result lives there)."""
    st = str((stored or {}).get("status") or "pending")
    if st in ("skipped", "error") or row is None:
        return section(st if st != "done" else "pending", lang, (stored or {}).get("reason"))
    res = row.get("result") or {}
    if row["status"] == "running":
        return section("pending", lang)
    if row["status"] == "refused":
        return section("skipped", lang, REFUSAL_REASON.get(str(res.get("refused") or ""), "budget"))
    if row["status"] != "done":
        return section("error" if row["status"] == "error" else "skipped", lang,
                       "failed" if row["status"] == "error" else "not_available")
    words = (res.get("by_lang") or {}).get(lang) or {}
    overall = res.get("overall") or {}
    per = res.get("per_engine") or {}
    engines = [{"id": e, "label": str(p.get("label") or e), "asked": p.get("asked", 0),
                "mentioned": p.get("mentioned_count", 0), "recommended": p.get("recommended_count", 0),
                "discovery_asked": p.get("discovery_asked", 0), "cited_own_site": p.get("cited_own_site", 0),
                "best_rank": p.get("best_rank"), "brand_known": p.get("brand_known"), "errors": p.get("errors", 0)}
               for e, p in per.items() if isinstance(p, dict)]
    return section("done", lang, demo=bool(res.get("demo")), questions_lang=res.get("lang") or lang,
                   mention_rate=overall.get("mention_rate"), verdict=overall.get("verdict"),
                   verdict_text=str(words.get("verdict_text") or overall.get("verdict_text") or ""),
                   summary=[str(i) for i in words.get("insights") or res.get("insights") or []],
                   engines=engines, competitors=res.get("competitors_named") or [], sources=res.get("sources") or [],
                   questions=res.get("questions") or [], answers=res.get("answers") or [],
                   cost_estimate_usd=res.get("cost_estimate_usd") or 0.0)


def ai_plan_section(stored: dict, lang: str) -> dict:
    stored = stored or {}
    st = str(stored.get("status") or "pending")
    if st != "done":
        reason = stored.get("reason")
        known = bool(reason) and f"reason_{reason}" in _reason_keys()
        out = section(st, lang, reason if known else None)
        if reason and not known:
            out["reason"] = str(reason)[:80]
        if stored.get("message"):                    # geo_ai_plan's own words (in the plan's language)
            out["message"] = str(stored["message"])
        return out
    p = stored.get("result") or {}
    steps = [{"title": str(s.get("title") or ""), "why": str(s.get("why") or ""), "how": str(s.get("how") or ""),
              "effort": str(s.get("effort") or "") or None} for s in p.get("steps") or [] if isinstance(s, dict)]
    return section("done", lang, demo=bool(p.get("demo")), lang=stored.get("lang") or lang,
                   summary=str(p.get("summary") or ""), steps=steps,
                   quick_wins=[str(q) for q in p.get("quick_wins") or []], model=p.get("model"),
                   cost_usd=float(p.get("cost_usd") or 0.0))


def _reason_keys() -> set:
    from .v1_text import T
    return set(T["en"])
