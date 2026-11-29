"""AI-presence takeaways as ranked insights, built from the light AI check's numbers (not its sentences),
so each one has a title / why / how / evidence in either language. Sample (demo) results give
items with demo=True: the frontend must label them as sample data."""

from __future__ import annotations

from .v1_text import text

GENERIC = {"google.com", "maps.google.com", "youtube.com", "wikipedia.org", "en.wikipedia.org",
           "he.wikipedia.org", "reddit.com"}


def _generic_domains() -> set:
    try:
        from geo_ai_light import GENERIC_DOMAINS
        return set(GENERIC_DOMAINS) | GENERIC
    except Exception:  # noqa: BLE001
        return GENERIC


def _item(key: str, lang: str, impact: str, effort: str, evidence: str, demo: bool, order: int, **fields) -> dict:
    return {"id": f"ai_presence:{key}", "source": "ai_presence",
            "title": text(lang, f"ai_{key}_title"), "why": text(lang, f"ai_{key}_why", **fields),
            "how": text(lang, f"ai_{key}_how", **fields), "impact": impact, "effort": effort, "snippet": None,
            "where_to_put": None, "evidence": evidence, "status": "fail" if impact == "high" else "warn",
            "related": [], "demo": demo, "_order": order}


def ai_items(res: dict | None, lang: str, business: dict | None = None) -> list[dict]:
    """[] unless the check finished with answers."""
    if not isinstance(res, dict) or res.get("refused") or res.get("ok") is False:
        return []
    answers = [a for a in res.get("answers") or [] if isinstance(a, dict) and not a.get("error")]
    if not answers:
        return []
    demo = bool(res.get("demo"))
    overall = res.get("overall") or {}
    per = res.get("per_engine") or {}
    b = business or {}
    category = (b.get("category_he") if lang == "he" else b.get("category_en")) or b.get("category") \
        or text(lang, "ai_category_fallback")
    out = []

    disc = [a for a in answers if a.get("type") == "discovery"]
    missed = [a for a in disc if not a.get("mentioned") and a.get("others")]
    names = list(dict.fromkeys(n for a in missed for n in a.get("others") or []))[:5]
    verdict = str(overall.get("verdict") or "")
    if names and verdict in ("not_visible", "sometimes"):
        k = sum(bool(a.get("mentioned")) for a in disc)
        out.append(_item("comp", lang, "high" if verdict == "not_visible" else "medium", "hard",
                         text(lang, "ai_comp_ev", k=k, n=len(disc), names=", ".join(names)), demo, 0,
                         category=category))

    skip = _generic_domains()
    sites = [s for s in res.get("sources") or [] if isinstance(s, dict) and not s.get("own")
             and str(s.get("domain") or "") not in skip][:4]
    if sites:
        listed = ", ".join(str(s["domain"]) for s in sites)
        with_counts = ", ".join(f"{s['domain']} ({s.get('count', 0)})" for s in sites)
        out.append(_item("src", lang, "medium", "medium", text(lang, "ai_src_ev", sites=with_counts), demo, 1,
                         sites=listed))

    own = sum(bool(a.get("own_cited")) for a in answers)
    if 2 * own < len(answers):
        out.append(_item("own", lang, "medium" if own == 0 else "low", "medium",
                         text(lang, "ai_own_ev", k=own, n=len(answers)), demo, 2))

    unknown = [str(p.get("label") or e) for e, p in per.items() if isinstance(p, dict) and p.get("brand_known") is False]
    if unknown:
        out.append(_item("brand", lang, "medium", "hard", text(lang, "ai_brand_ev", engines=", ".join(unknown)),
                         demo, 3))
    return out
