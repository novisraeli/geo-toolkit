"""Turns a stored audit result into what the report page shows, in Hebrew or English.

Everything here is plain data; the template escapes it (site text is never marked safe)."""

from __future__ import annotations

from .i18n import t
from .i18n_checks import CHECKS_HE, PROFILE_LABELS, SECTION_OF, SPEED_WORDS, WHERE_HE

STATUS_RANK = {"fail": 0, "warn": 1, "unknown": 2, "pass": 3, "info": 4}
ICONS = {"pass": "✓", "warn": "!", "fail": "✕", "info": "i", "unknown": "?"}
SECTIONS = ("crawlers", "content", "business", "speed", "seo")
MAX_FIXES = 5
# GEO checks that geo_seo covers in the SEO section (when it ran): show the finding once, there.
SEO_REPLACES = {"links": {"links"}, "meta": {"title", "meta_description"}}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def verdict(score, kind: str, lang: str) -> dict:
    score = _num(score)
    if score is None:
        return {"score": None, "band": "na", "text": t(lang, "score_na")}
    band = "good" if score >= 80 else "ok" if score >= 50 else "poor"
    return {"score": round(score), "band": band, "text": t(lang, f"{kind}_{band}")}


def _status(c: dict) -> str:
    s = str(c.get("status") or "unknown")
    return s if s in STATUS_RANK else "unknown"


def _he(c: dict) -> dict:
    he = c.get("he")
    return he if isinstance(he, dict) else {}


def check_view(c: dict, lang: str, source: str = "geo") -> dict:
    status = _status(c)
    cid = str(c.get("id") or "")
    found = str(c.get("found") or c.get("detail") or "")
    title, why, fix = str(c.get("title") or cid), str(c.get("why") or ""), str(c.get("fix") or c.get("how") or "")
    if lang == "he" and source == "geo":
        # geo_audit writes every check in Hebrew too (check["he"]). Never show its English underneath:
        # a report stored before that only gets the generic Hebrew title / why / fix, without the finding.
        he = _he(c)
        base = CHECKS_HE.get(cid, (title, "", ""))
        if he:
            title, found = he.get("title") or base[0], he.get("found") or ""
            why, fix = he.get("why") or "", he.get("fix") or he.get("how") or ""
        else:
            (title, why, fix), found = base, ""
    # A business-type profile turned a real finding into 'info' (not scored): say so plainly.
    less = status == "info" and c.get("base_status") in ("fail", "warn")
    note = ""
    if less:
        note = (str(c.get("profile_note") or "") if lang == "en" else "") or t(lang, "less_note")
    return {"id": cid, "status": status,
            "status_label": t(lang, "status_less") if less else t(lang, "status_" + status), "icon": ICONS[status],
            "title": title, "found": found, "why": why, "fix": fix, "less": less,
            "note": note, "snippet": str(c.get("snippet") or ""), "weight": _num(c.get("weight")) or 0}


def fix_view(f: dict, lang: str) -> dict:
    he = _he(f) if lang == "he" else {}
    impact = _num(f.get("impact")) or 0
    band = "high" if impact >= 6 else "medium" if impact >= 3 else "low"
    effort = str(f.get("effort") or "")
    stype = str(f.get("snippet_type") or "")
    where = he.get("where_to_put") or (WHERE_HE.get(stype, "") if lang == "he" else str(f.get("where_to_put") or ""))
    return {"id": str(f.get("id") or ""), "title": he.get("title") or str(f.get("title") or ""),
            "why": he.get("why") or str(f.get("why") or ""), "how": he.get("how") or str(f.get("how") or f.get("fix") or ""),
            "effort": effort if effort in ("easy", "medium", "hard") else "",
            "effort_label": t(lang, "effort_" + effort) if effort in ("easy", "medium", "hard") else "",
            "impact": band if f.get("impact") is not None else "", "impact_label": t(lang, "impact_" + band),
            "snippet": str(f.get("snippet") or ""), "snippet_type": stype, "where": where,
            "snippet_dir": "rtl" if f.get("snippet_lang") == "he" else "ltr",
            "status": str(f.get("status") or "")}


def _seo_part(result: dict, lang: str) -> dict:
    seo = result.get("seo") or {}
    by_lang = seo.get("by_lang") or {}
    return by_lang.get(lang) or by_lang.get("en") or by_lang.get("he") or {}


def _is_speed(cid: str) -> bool:
    return any(w in cid.lower() for w in SPEED_WORDS)


def top_fixes(result: dict, lang: str) -> list[dict]:
    geo = result.get("geo") or {}
    fixes = [fix_view(f, lang) for f in geo.get("fixes") or [] if isinstance(f, dict)]
    fixes = [f for f in fixes if f["status"] != "optional" and f["title"]] or fixes
    if not geo.get("has_fixes"):        # older audit without ranked fixes: worst checks first
        checks = [check_view(c, lang) for c in geo.get("checks") or []]
        checks = [c for c in checks if c["weight"] and c["status"] in ("fail", "warn")]
        checks.sort(key=lambda c: (STATUS_RANK[c["status"]], -c["weight"]))
        fixes = [{"id": c["id"], "title": c["title"], "why": c["why"], "how": c["fix"], "effort": "",
                  "effort_label": "", "impact": "", "impact_label": "", "snippet": c["snippet"],
                  "snippet_type": "", "where": "", "status": c["status"]} for c in checks]
    seo_fails = [check_view(c, lang, "seo") for c in _seo_part(result, lang).get("checks") or [] if isinstance(c, dict)]
    covered = {str(f.get("check_id") or f.get("id") or "") for f in geo.get("fixes") or [] if isinstance(f, dict)}
    covered |= {s for cid in covered for s in SEO_REPLACES.get(cid, ())}
    seo_fails = sorted([c for c in seo_fails if c["status"] == "fail" and c["id"] not in covered],
                       key=lambda c: -c["weight"])
    if len(fixes) < 3:
        fixes += [{"id": c["id"], "title": c["title"], "why": c["why"], "how": c["fix"], "effort": "",
                   "effort_label": "", "impact": "", "impact_label": "", "snippet": c["snippet"],
                   "snippet_type": "", "where": "", "status": c["status"]} for c in seo_fails[:3 - len(fixes)]]
    return fixes[:MAX_FIXES]


def speed_view(result: dict, lang: str) -> dict:
    ps = result.get("pagespeed") or {}
    data = ps.get("data") if isinstance(ps.get("data"), dict) else {}
    out = {"available": bool(ps.get("available")), "error": bool(data.get("error")), "perf": None, "metrics": [],
           "message": ""}
    if data.get("error") in ("quota", "bad_key"):      # Google's anonymous quota is 0: without a key it always fails
        out["message"] = t(lang, "speed_quota" if ps.get("has_key") and data["error"] == "quota" else "speed_needs_key")
    lh = data.get("lighthouseResult") or {}
    perf = _num(((lh.get("categories") or {}).get("performance") or {}).get("score"))
    perf = perf if perf is not None else _num(data.get("performance") if not isinstance(data.get("performance"), dict)
                                              else data["performance"].get("score"))
    perf = perf if perf is not None else _num(data.get("score"))
    if perf is not None:
        out["perf"] = round(perf * 100) if perf <= 1 else round(perf)
    audits = lh.get("audits") or {}
    for key, label in (("largest-contentful-paint", "metric_lcp"), ("cumulative-layout-shift", "metric_cls"),
                       ("total-blocking-time", "metric_tbt"), ("first-contentful-paint", "metric_fcp")):
        a = audits.get(key) or {}
        if a.get("displayValue"):
            s = _num(a.get("score"))
            out["metrics"].append({"label": t(lang, label), "value": str(a["displayValue"]),
                                   "band": "na" if s is None else "good" if s >= 0.9 else "ok" if s >= 0.5 else "poor"})
    inp = ((data.get("loadingExperience") or {}).get("metrics") or {}).get("INTERACTION_TO_NEXT_PAINT") or {}
    if _num(inp.get("percentile")) is not None:
        cat = str(inp.get("category") or "")
        out["metrics"].append({"label": t(lang, "metric_inp"), "value": f"{inp['percentile']} ms",
                               "band": {"FAST": "good", "AVERAGE": "ok", "SLOW": "poor"}.get(cat, "na")})
    return out


def sections(result: dict, lang: str) -> list[dict]:
    geo = result.get("geo") or {}
    buckets: dict[str, list] = {s: [] for s in SECTIONS}
    seo_checks = [check_view(c, lang, "seo") for c in _seo_part(result, lang).get("checks") or [] if isinstance(c, dict)]
    seo_ids = {c["id"] for c in seo_checks}
    for c in geo.get("checks") or []:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id"))
        sec = SECTION_OF.get(cid, "content")
        if seo_ids & SEO_REPLACES.get(cid, {cid} if sec == "seo" else set()):
            continue                                    # the SEO module's version wins: one finding, shown once
        buckets[sec].append(check_view(c, lang))
    speed_note = speed_view(result, lang)["message"]
    for c in seo_checks:
        if _is_speed(c["id"]) and speed_note and c["status"] == "unknown":
            continue                                    # the speed section says it plainly instead
        buckets["speed" if _is_speed(c["id"]) else "seo"].append(c)
    out = []
    for sec in SECTIONS:
        items = sorted(buckets[sec], key=lambda c: (STATUS_RANK[c["status"]], -c["weight"]))
        out.append({"id": sec, "title": t(lang, "sec_" + sec), "intro": t(lang, f"sec_{sec}_intro"), "checks": items})
    return out


def ai_view(row: dict | None, lang: str) -> dict:
    if not row:
        return {"state": "form"}
    res = row.get("result") or {}
    status = row["status"]
    if status != "done":
        return {"state": status, "recent": str(res.get("refused") or "").endswith("_recent")}
    overall = res.get("overall") or {}
    words = (res.get("by_lang") or {}).get(lang) or {}       # both languages are stored; older rows: as asked
    rate = _num(overall.get("mention_rate"))
    per = res.get("per_engine") or {}
    engines = per.values() if isinstance(per, dict) else per
    return {"state": "done", "demo": bool(res.get("demo")),
            "rate": None if rate is None else round(rate * 100 if rate <= 1 else rate),
            "verdict": str(words.get("verdict_text") or overall.get("verdict_text") or ""),
            "engines": [{"label": str(e.get("label") or ""), "mentioned": e.get("mentioned_count", 0),
                         "asked": e.get("asked", 0)} for e in engines if isinstance(e, dict)],
            "competitors": [str(c.get("name")) for c in res.get("competitors_named") or [] if isinstance(c, dict)][:6],
            "sources": [{"domain": str(s.get("domain")), "own": bool(s.get("own"))}
                        for s in res.get("sources") or [] if isinstance(s, dict)][:8],
            "insights": [str(i) for i in words.get("insights") or res.get("insights") or []][:6],
            "questions": [str(q.get("text") or q.get("prompt") or "") if isinstance(q, dict) else str(q)
                          for q in res.get("questions") or []][:4]}


def _problem(geo: dict, lang: str) -> dict | None:
    """The site-wide problem ({"kind", "message"}) in the page's language; None in Hebrew when an
    older stored result has it only in English (the page then shows its own Hebrew 'blocked' text)."""
    p = geo.get("problem")
    if not isinstance(p, dict):
        return None
    message = p.get("message_he") if lang == "he" else p.get("message")
    return {"kind": str(p.get("kind") or ""), "message": str(message)} if message else None


def build_report(job: dict, lang: str) -> dict:
    r = job.get("result") or {}
    geo, seo = r.get("geo") or {}, r.get("seo") or {}
    profile = geo.get("profile") if isinstance(geo.get("profile"), dict) else {}
    labels = PROFILE_LABELS.get(str(profile.get("id") or ""))
    seo_part = _seo_part(r, lang)
    url = str(r.get("url") or job.get("url") or "")
    problem = _problem(geo, lang)
    out = {
        "domain": str(r.get("domain") or ""), "url": url if url.startswith(("http://", "https://")) else "",
        "date": str(r.get("scanned_at") or ""), "business": str((r.get("business") or {}).get("name") or ""),
        "profile": (labels[0] if lang == "he" else labels[1]) if labels else "",
        "profile_reason": str(profile.get("reason") or geo.get("profile_reason") or "") if lang == "en" else "",
        "geo": verdict(geo.get("score"), "geo", lang),
        "seo": verdict(seo_part.get("score"), "seo", lang) if seo.get("available") and not seo.get("error")
        else {"score": None, "band": "soon" if not seo.get("available") else "na",
              "text": t(lang, "seo_soon" if not seo.get("available") else "score_na")},
        "fixes": top_fixes(r, lang), "sections": sections(r, lang), "speed": speed_view(r, lang),
        "problem": problem,
        "blocked": bool(r.get("blocked")),
        "notes": [str(n) for n in (geo.get("notes_he") if lang == "he" else geo.get("notes")) or []][:5],
        "modules": r.get("modules") or {},
    }
    if problem and problem["kind"] == "placeholder":     # no scores for a 'coming soon' page: say why
        for key in ("geo", "seo"):
            if out[key]["score"] is None and out[key]["band"] == "na":
                out[key]["text"] = t(lang, "score_na_placeholder")
    return out
