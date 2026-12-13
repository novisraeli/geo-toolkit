"""One ranked list of insights for the v1 API, merged from three sources:

- geo:          geo_audit's ranked fixes (with snippets and where-to-put steps)
- seo:          geo_seo checks that failed or warned (the speed checks become one item)
- ai_presence:  takeaways from the light AI check (who got recommended instead, which sites the
                assistants cite, whether they cite your site, whether they know your name)

Ranking (documented in docs/API.md):
    rank_score = IMPACT[impact] x EASE[effort] x SOURCE[source]
    IMPACT: high 3, medium 2, low 1    EASE: easy 1.0, medium 0.6, hard 0.35 (as geo_fixes.EASE)
    SOURCE: geo 1.0, ai_presence 0.9, seo 0.7 (this product is about AI visibility first)
Sorted by rank_score, except that items built from sample data (demo: true) come after every real
item and optional items after the others; ties: higher impact, then geo > ai_presence > seo, then the
source's own order. priority = position, 1 = do first.
Dedupe: when a GEO fix and an SEO check report the same problem (OVERLAPS), the GEO item stays (it
has the snippet and the steps), takes the higher impact, and lists the SEO check in `related`.
Placeholder homepage ('Launching Soon'): geo:publish_site comes first, and the SEO items are left out
(they'd be about the placeholder page, not the business); geo_audit already keeps only the GEO fixes
that will still matter after launch.
Unreadable site (bot wall, block page): no 'add readable text' item (older stored results have one); the text
is behind the wall, and letting the crawlers through is the fix."""

from __future__ import annotations

from .i18n_checks import CHECKS_HE
from .v1_text import SEO_ACTIONS
from .where_he import platform_steps, where_steps

IMPACT = {"high": 3, "medium": 2, "low": 1}
EASE = {"easy": 1.0, "medium": 0.6, "hard": 0.35}
SOURCE = {"geo": 1.0, "ai_presence": 0.9, "seo": 0.7}
SOURCE_ORDER = {"geo": 0, "ai_presence": 1, "seo": 2}
# GEO fix id (or its check id) -> SEO check ids that report the same problem.
OVERLAPS = {"meta": ("title", "meta_description"), "links": ("links",), "headings": ("headings",),
            "schema": ("structured_data",), "content": ("thin_content",), "noindex": ("robots_meta",)}
SEO_WHERE = {"title": "meta", "meta_description": "meta", "robots_meta": "noindex"}
MAX_EVIDENCE = 300
LEAD = {"geo:publish_site"}          # always first: nothing else helps until it's done


def _num(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _short(s, n: int = MAX_EVIDENCE) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def geo_band(points) -> str:
    """A GEO fix's impact (score points it's worth) as a band, the same cut-offs as the HTML report."""
    p = _num(points)
    return "high" if p >= 6 else "medium" if p >= 3 else "low"


def seo_band(weight, status: str) -> str:
    severity = _num(weight) * (1.0 if status == "fail" else 0.5)
    return "high" if severity >= 3 else "medium" if severity >= 1.5 else "low"


def _snippet(f: dict) -> dict | None:
    code = str(f.get("snippet") or "")
    if not code:
        return None
    language = str(f.get("snippet_lang") or "code")
    return {"type": str(f.get("snippet_type") or "text"), "language": language,
            "dir": "rtl" if language == "he" else "ltr", "code": code}


def geo_items(geo: dict, lang: str) -> list[dict]:
    checks = {str(c.get("id")): c for c in geo.get("checks") or [] if isinstance(c, dict)}
    out = []
    for f in geo.get("fixes") or []:
        if not isinstance(f, dict) or not f.get("id"):
            continue
        cid = str(f.get("check_id") or f["id"])
        check = checks.get(cid, {})
        title, why, how = str(f.get("title") or ""), str(f.get("why") or ""), str(f.get("how") or "")
        evidence = check.get("found") or ""
        if lang == "he":
            he, che = f.get("he") or {}, check.get("he") or {}
            base = CHECKS_HE.get(cid, ("", "", ""))
            title, why, how = he.get("title") or base[0], he.get("why") or base[1], he.get("how") or base[2]
            evidence = che.get("found") or ""
        effort = str(f.get("effort") or "")
        out.append({"id": f"geo:{f['id']}", "source": "geo", "title": title, "why": why, "how": how,
                    "impact": geo_band(f.get("impact")), "effort": effort if effort in EASE else "medium",
                    "snippet": _snippet(f),
                    "where_to_put": where_steps(f.get("where_to_put"), lang, str(f.get("snippet_type") or "")),
                    "evidence": _short(evidence), "status": str(f.get("status") or "fail"),
                    "related": [], "demo": False, "_overlaps": OVERLAPS.get(str(f["id"])) or OVERLAPS.get(cid, ()),
                    "_order": -_num(f.get("priority"))})
    return out


def seo_items(checks: list[dict], lang: str, platform: dict | None) -> list[dict]:
    out, speed = [], []
    for c in checks:
        if not isinstance(c, dict) or c.get("status") not in ("fail", "warn") or not _num(c.get("weight")):
            continue
        cid = str(c.get("id") or "")
        if cid.startswith("speed_"):
            speed.append(c)
            continue
        effort, he_title, en_title = SEO_ACTIONS.get(cid, ("medium", "", ""))
        kind = SEO_WHERE.get(cid)
        out.append({"id": f"seo:{cid}", "source": "seo", "title": (he_title if lang == "he" else en_title)
                    or str(c.get("title") or cid), "why": str(c.get("why") or ""), "how": str(c.get("fix") or ""),
                    "impact": seo_band(c.get("weight"), c["status"]), "effort": effort, "snippet": None,
                    "where_to_put": platform_steps(platform, kind, lang) if kind else None,
                    "evidence": _short(c.get("detail") or c.get("found")), "status": c["status"],
                    "related": [], "demo": False, "_order": -_num(c.get("weight"))})
    if speed:
        main = next((c for c in speed if c.get("id") == "speed_score"), speed[0])
        worst = "fail" if any(c["status"] == "fail" for c in speed) else "warn"
        effort, he_title, en_title = SEO_ACTIONS["speed"]
        out.append({"id": "seo:speed", "source": "seo", "title": he_title if lang == "he" else en_title,
                    "why": str(main.get("why") or ""), "how": str(main.get("fix") or ""),
                    "impact": seo_band(max(_num(c.get("weight")) for c in speed), worst), "effort": effort,
                    "snippet": None, "where_to_put": None,
                    "evidence": _short(" ".join(str(c.get("detail") or "") for c in speed)), "status": worst,
                    "related": [f"seo:{c['id']}" for c in speed if c is not main], "demo": False,
                    "_order": -_num(main.get("weight"))})
    return out


def dedupe(geo: list[dict], seo: list[dict]) -> list[dict]:
    """Drop SEO items a GEO item already covers; the GEO item keeps the higher impact."""
    by_id = {i["id"]: i for i in seo}
    for g in geo:
        for sid in g.get("_overlaps") or ():
            s = by_id.pop(f"seo:{sid}", None)
            if s is None:
                continue
            g["related"].append(s["id"])
            if IMPACT[s["impact"]] > IMPACT[g["impact"]]:
                g["impact"] = s["impact"]
    return list(by_id.values())


def rank(items: list[dict]) -> list[dict]:
    for i in items:
        i["rank_score"] = round(IMPACT[i["impact"]] * EASE[i["effort"]] * SOURCE[i["source"]], 3)
    items.sort(key=lambda i: (i["id"] not in LEAD, bool(i.get("demo")), i["status"] == "optional", -i["rank_score"],
                              -IMPACT[i["impact"]], SOURCE_ORDER[i["source"]], i.get("_order", 0), i["id"]))
    for n, i in enumerate(items, 1):
        i["priority"] = n
        i.pop("_order", None)
        i.pop("_overlaps", None)
    return items


def merge(geo: list[dict], seo: list[dict], ai: list[dict], *, placeholder: bool = False,
          unreadable: bool = False) -> list[dict]:
    if unreadable:
        geo = [g for g in geo if g.get("id") != "geo:content"]
    seo = [] if placeholder else dedupe(geo, seo)
    return rank(geo + seo + ai)
