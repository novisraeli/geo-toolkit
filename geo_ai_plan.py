#!/usr/bin/env python3
"""
GEO action plan
===============
Turns a finished website analysis (GEO audit + SEO checks + light AI-presence result) into a
short, plain-language plan for the owner: how to become easier for AI assistants (ChatGPT,
Gemini, Claude, Perplexity) to find, understand and recommend.

    generate_plan(analysis, *, lang="he", mode="demo", key=None, budget=None, post=None) -> dict
        {status: "done"|"skipped"|"error", demo, summary, steps: [{title, why, how, effort}],
         quick_wins: [str], model, cost_usd, reason?}
    PlanBudget(db_path)     SQLite cost guard: daily dollars + a 24-hour cache per domain

mode "off" -> skipped. mode "demo", or "live" with no key -> a plan built from templates and the
analysis's insights (demo: true, no network). mode "live" with a key -> one Claude Haiku call.
Env: AI_PLAN_DAILY_USD (default 1.00), AI_PLAN_EFFORT (low|medium|high, default low).
"""

from __future__ import annotations

import re

import geo_fixes as F
import geo_visibility as gv

LANGS = ("he", "en")
EFFORTS = ("easy", "medium", "hard")
MODEL = "claude-haiku-5-5"
MIN_STEPS, MAX_STEPS = 3, 5
MIN_QUICK, MAX_QUICK = 2, 3
MAX_INSIGHTS = 8                 # insights sent to the model / considered by the template plan
LIMITS = {"summary": 600, "title": 100, "why": 400, "how": 600, "quick": 200}
HEBREW = re.compile(r"[א-ת]")
SPACES = re.compile(r"\s+")

TEXT = {
    "en": {
        "reason_off": "AI-written plans are turned off.",
        "reason_refused": "The AI model declined to write a plan for this site.",
        "reason_error": "We couldn't write the plan this time. Please try again later.",
        "reason_daily_usd": "We've reached today's limit for AI-written plans. Please try again in {hours}.",
        "reason_busy": "A plan for this site is being written right now. Please try again in a minute.",
        "you": "your website", "of": "{name}'s website",
        "score": "{who} scored {geo} out of 100 for AI readiness",
        "score_seo": " and {seo} out of 100 for classic SEO",
        "no_score": "We checked how ready {who} is for AI assistants",
        "ai": "In our AI check", "ai_demo": "In the sample AI check",
        "verdict_visible": "{intro}, AI assistants recommended you in most answers.",
        "verdict_sometimes": "{intro}, AI assistants recommended you in some answers, but not in most.",
        "verdict_not_visible": "{intro}, AI assistants didn't recommend you yet.",
        "verdict_not_visible_others": "{intro}, AI assistants recommended other businesses, not you.",
        "first": "Start with the step that should help most: {title}.",
    },
    "he": {
        "reason_off": "תוכנית הפעולה שנכתבת על ידי AI כבויה כרגע.",
        "reason_refused": "מודל ה-AI סירב לכתוב תוכנית עבור האתר הזה.",
        "reason_error": "לא הצלחנו לכתוב את התוכנית הפעם. נסו שוב מאוחר יותר.",
        "reason_daily_usd": "הגענו למכסת התוכניות להיום. נסו שוב בעוד {hours}.",
        "reason_busy": "התוכנית לאתר הזה נכתבת ממש עכשיו. נסו שוב בעוד דקה.",
        "you": "האתר שלכם", "of": "האתר של {name}",
        "score": "{who} קיבל {geo} מתוך 100 במוכנות לעוזרי AI",
        "score_seo": ", ו-{seo} מתוך 100 בקידום אתרים קלאסי (SEO)",
        "no_score": "בדקנו עד כמה {who} מוכן לעוזרי AI",
        "ai": "בבדיקת ה-AI", "ai_demo": "בבדיקת ה-AI לדוגמה",
        "verdict_visible": "{intro}, עוזרי AI המליצו עליכם ברוב התשובות.",
        "verdict_sometimes": "{intro}, עוזרי AI המליצו עליכם בחלק מהתשובות, אבל לא ברובן.",
        "verdict_not_visible": "{intro}, עוזרי AI עדיין לא המליצו עליכם.",
        "verdict_not_visible_others": "{intro}, עוזרי AI המליצו על עסקים אחרים ולא עליכם.",
        "first": "כדאי להתחיל בצעד שצפוי לעזור הכי הרבה: {title}.",
    },
}

# Basics that help any small business; used when an analysis has (almost) no insights.
GENERAL = [
    {"id": "general_name", "effort": "easy", "en": (
        "Say clearly who you are and what you do",
        "AI assistants recommend businesses they can describe. Your name, what you offer and where you work "
        "should be written in plain text, not only in images or the logo.",
        "Put one or two sentences at the top of your homepage: your business name, what you do and the area you "
        "serve. Use the same name everywhere."), "he": (
        "לכתוב בבירור מי אתם ומה אתם עושים",
        "עוזרי AI ממליצים על עסקים שהם יודעים לתאר. שם העסק, מה אתם מציעים ואיפה אתם עובדים צריכים להופיע "
        "בטקסט רגיל, ולא רק בתמונות או בלוגו.",
        "כתבו משפט או שניים בראש עמוד הבית: שם העסק, מה אתם עושים ובאיזה אזור. השתמשו באותו שם בכל מקום.")},
    {"id": "general_faq", "effort": "medium", "en": F.FIX_TEXT["faq"][1][:2] + (
        "Write the 8-10 questions customers ask most often, and answer each in 2-3 short sentences on one page.",),
        "he": F.FIX_TEXT["faq"][2][:2] + ("כתבו את 8-10 השאלות שלקוחות שואלים הכי הרבה, וענו על כל אחת ב-2-3 "
                                          "משפטים קצרים בעמוד אחד.",)},
    {"id": "general_reviews", "effort": "medium", "en": F.FIX_TEXT["reviews"][1], "he": F.FIX_TEXT["reviews"][2]},
    {"id": "general_contact", "effort": "easy", "en": (
        "Keep your contact details the same everywhere",
        "When your phone, address and hours match on your site and on Google, AI tools trust them more.",
        "Check the footer, the contact page and your Google Business Profile, and fix any detail that differs."),
        "he": ("לשמור על פרטי קשר זהים בכל מקום",
               "כשהטלפון, הכתובת והשעות זהים באתר ובגוגל, כלי AI סומכים עליהם יותר.",
               "בדקו את הפוטר, את עמוד יצירת הקשר ואת פרופיל העסק בגוגל, ותקנו כל פרט שלא תואם.")},
]
GENERAL_QUICK = [
    ("general_name", "Write your business name and what you do in the first lines of your homepage.",
     "כתבו את שם העסק ומה אתם עושים בשורות הראשונות של עמוד הבית."),
    ("general_contact", "Check that your phone number is the same on every page.",
     "ודאו שמספר הטלפון זהה בכל עמודי האתר."),
    ("general_reviews", "Ask two or three happy customers for a Google review.",
     "בקשו משניים-שלושה לקוחות מרוצים לכתוב ביקורת בגוגל."),
]
# A general item is left out when the analysis already has an insight it repeats.
COVERS = {"general_name": {"name_in_text", "content"}, "general_faq": {"faq", "faq_unreadable", "faq_schema"},
          "general_reviews": {"reviews"},
          "general_contact": {"phone", "phone_consistency", "phone_malformed", "address", "hours"}}
REPORT_REF = [(re.compile(r"below"), "in the report"), (re.compile("שלמטה"), "שבדוח"), (re.compile("למטה"), "בדוח")]


def norm_lang(lang) -> str:
    return lang if lang in LANGS else "he"


def text(lang: str, key: str, **fields) -> str:
    entry = TEXT[norm_lang(lang)][key]
    if "hours" in fields:
        h = max(1, round((fields["hours"] or 0) / 3600))
        fields["hours"] = ({1: "כשעה", 2: "כשעתיים"}.get(h, f"כ-{h} שעות") if lang == "he"
                           else "about 1 hour" if h == 1 else f"about {h} hours")
    return entry.format(**fields)


def clip(value, limit: int) -> str:
    """One line of text, at most `limit` characters, cut at a word boundary."""
    s = SPACES.sub(" ", str(value or "")).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit - 1].rsplit(" ", 1)[0] if " " in s[:limit - 1] else s[:limit - 1]
    return cut.rstrip(" ,;:-") + "…"


def cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def safe_fact(value, limit: int, guard: dict | None = None) -> str:
    """Text from the analysis, made safe to show or send (strengthened by the safety section below)."""
    return clip(value, limit)


# ------------------------------------------------------------- reading the analysis

def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _score(value):
    if isinstance(value, dict):
        value = value.get("score", value.get("value"))
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return int(round(max(0.0, min(100.0, float(value)))))


def fits_lang(s: str, lang: str) -> bool:
    """Is this text written in `lang`? Hebrew needs Hebrew letters; English must be mostly Latin."""
    letters = [c for c in s if c.isalpha()]
    hebrew = sum(bool(HEBREW.match(c)) for c in letters)
    return hebrew > 0 if lang == "he" else hebrew <= len(letters) * 0.3


def _localized(item: dict, key: str, lang: str) -> str:
    for src in (_dict(item.get(lang)), _dict(_dict(item.get("by_lang")).get(lang)), item):
        value = src.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _evidence(value) -> str:
    if isinstance(value, dict):
        value = "; ".join(f"{k}: {v}" for k, v in value.items() if isinstance(v, (str, int, float)))
    elif isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value if isinstance(v, (str, int, float)))
    return value if isinstance(value, (str, int, float)) else ""


def ai_section(analysis: dict) -> dict:
    return _dict(_dict(analysis.get("sections")).get("ai_presence")) or _dict(analysis.get("ai_presence"))


def own_domain(analysis: dict) -> str:
    b, ai = _dict(analysis.get("business")), ai_section(analysis)
    for value in (b.get("domain"), analysis.get("domain"), analysis.get("url"), b.get("url"), ai.get("domain")):
        host = gv.parse_site(value)[0] if isinstance(value, str) else ""
        if host and gv.looks_like_domain(host):
            return host
    return ""


def read_business(analysis: dict, lang: str, guard: dict | None = None) -> dict:
    b = _dict(analysis.get("business"))

    def pick(*keys, limit=80):
        for k in keys:
            v = b.get(k)
            v = _dict(v).get(lang) or _dict(v).get("en") if isinstance(v, dict) else v
            if isinstance(v, str) and safe_fact(v, limit, guard):
                return safe_fact(v, limit, guard)
        return ""
    name = pick("name_he", "name", "name_en") if lang == "he" else pick("name_en", "name", "name_he")
    return {"name": name, "name_he": pick("name_he"), "name_en": pick("name_en"),
            "category": pick(f"category_{lang}", "category"), "city": pick(f"city_{lang}", "city", limit=60),
            "country": pick("country", limit=10), "profile": pick("profile", limit=30),
            "platform": pick("platform", limit=30), "domain": own_domain(analysis)}


def read_insights(analysis: dict, lang: str, guard: dict | None = None) -> list[dict]:
    """The analysis's ranked insights, normalized; text in `lang` (catalogue text when a known
    audit check came in the other language)."""
    out, seen = [], set()
    for item in analysis.get("insights") or []:
        if not isinstance(item, dict):
            continue
        iid = re.sub(r"[^a-z0-9_.-]", "", str(item.get("id") or "").lower())[:40] or f"insight_{len(out) + 1}"
        if iid in seen:
            continue
        fields = {k: _localized(item, k, lang) for k in ("title", "why", "how")}
        fields["how"] = fields["how"] or _localized(item, "fix", lang)
        entry = F.FIX_TEXT.get(iid)
        if entry and not all(fits_lang(v, lang) for v in fields.values() if v):
            fields = dict(zip(("title", "why", "how"), entry[2 if lang == "he" else 1]))
        fields = {k: safe_fact(v, 160 if k == "title" else LIMITS[k], guard) for k, v in fields.items()}
        if not fields["title"]:
            continue
        effort = str(item.get("effort") or "").lower()
        impact = item.get("impact")
        seen.add(iid)
        out.append({"id": iid, "source": safe_fact(item.get("source"), 20, guard), **fields,
                    "impact": round(impact, 1) if isinstance(impact, (int, float)) and not isinstance(impact, bool)
                    else safe_fact(impact, 12, guard) if isinstance(impact, str) else None,
                    "effort": effort if effort in EFFORTS else entry[0] if entry else "",
                    "evidence": safe_fact(_evidence(item.get("evidence")), 200, guard)})
    return out[:MAX_INSIGHTS]


def competitor_names(analysis: dict) -> list[str]:
    """Names of other businesses the AI answers mentioned (third-party text: never sent to the model)."""
    ai, names = ai_section(analysis), []
    for c in ai.get("competitors_named") or []:
        names.append(c.get("name") if isinstance(c, dict) else c)
    for a in ai.get("answers") or []:
        names += list(_dict(a).get("others") or [])
    names += list(analysis.get("competitors") or [])
    return list(dict.fromkeys(SPACES.sub(" ", n).strip() for n in names if isinstance(n, str) and n.strip()))


def read_ai_presence(analysis: dict, lang: str, guard: dict | None = None) -> dict | None:
    """Only counts and our own sentences: competitor names and cited domains are left out."""
    ai = ai_section(analysis)
    if not ai or ai.get("refused") or ai.get("ok") is False:
        return None
    overall = _dict(ai.get("overall"))
    verdict = str(overall.get("verdict") or ai.get("verdict") or "")
    rate, answers = overall.get("mention_rate"), overall.get("answers")
    sources = [s for s in ai.get("sources") or [] if isinstance(s, dict)]
    notes = _dict(_dict(ai.get("by_lang")).get(lang)).get("insights") or ai.get("insights") or []
    return {"sample_data": bool(ai.get("demo")),
            "verdict": verdict if verdict in ("visible", "sometimes", "not_visible", "no_category") else "",
            "mention_rate": round(float(rate), 2) if isinstance(rate, (int, float)) and not isinstance(rate, bool)
            else None,
            "answers": answers if isinstance(answers, int) and not isinstance(answers, bool) else 0,
            "other_businesses_named": len(competitor_names(analysis)),
            "other_sites_cited": sum(1 for s in sources if not s.get("own")),
            "own_site_cited": any(bool(s.get("own")) for s in sources),
            "notes": [n for n in (safe_fact(x, 240, guard) for x in notes[:4] if isinstance(x, str)) if n]}


def make_guard(analysis: dict) -> dict:
    """What safe_fact needs to know about this analysis: its own domain and the third-party names."""
    return {"own": own_domain(analysis), "names": competitor_names(analysis)}


def plan_facts(analysis: dict, lang: str) -> dict:
    """Everything the plan is built from: structured, clipped, safe facts (no HTML, no third-party names)."""
    analysis = _dict(analysis)
    lang = norm_lang(lang)
    guard = make_guard(analysis)
    scores = _dict(analysis.get("scores"))
    return {"language": lang, "business": read_business(analysis, lang, guard),
            "scores": {k: _score(scores.get(k)) for k in ("geo", "seo", "ai_presence")},
            "insights": read_insights(analysis, lang, guard),
            "ai_presence": read_ai_presence(analysis, lang, guard)}


# ------------------------------------------------------------------- template plan

def _general(lang: str) -> list[dict]:
    return [{"id": g["id"], "effort": g["effort"], **dict(zip(("title", "why", "how"), g[lang]))} for g in GENERAL]


def _report_ref(s: str) -> str:
    """Audit fixes say 'the code below'; in the plan, the code is in the report."""
    for pat, repl in REPORT_REF:
        s = pat.sub(repl, s)
    return s


def _step(item: dict) -> dict:
    return {"title": clip(item["title"], LIMITS["title"]), "why": clip(_report_ref(item["why"]), LIMITS["why"]),
            "how": clip(_report_ref(item["how"]), LIMITS["how"]),
            "effort": item["effort"] if item["effort"] in EFFORTS else "medium"}


def template_summary(facts: dict, steps: list[dict], lang: str) -> str:
    name, scores, ai = facts["business"]["name"], facts["scores"], facts.get("ai_presence")
    who = text(lang, "of", name=name) if name else text(lang, "you")
    if scores.get("geo") is not None:
        first = text(lang, "score", who=cap(who), geo=scores["geo"])
        if scores.get("seo") is not None:
            first += text(lang, "score_seo", seo=scores["seo"])
    else:
        first = text(lang, "no_score", who=who)
    parts = [first + "."]
    if ai and ai["verdict"] in ("visible", "sometimes", "not_visible"):
        others = ai["verdict"] == "not_visible" and ai["other_businesses_named"]
        parts.append(text(lang, "verdict_" + ai["verdict"] + ("_others" if others else ""),
                          intro=text(lang, "ai_demo" if ai["sample_data"] else "ai")))
    if steps:
        parts.append(text(lang, "first", title=steps[0]["title"].rstrip(".")))
    return clip(" ".join(parts), LIMITS["summary"])


def template_plan(facts: dict, lang: str) -> dict:
    """A realistic plan with no model: the top insights as steps, the other easy ones as quick wins."""
    lang = norm_lang(lang)
    pool = facts.get("insights") or []
    steps = [_step(i) for i in pool[:MAX_STEPS]]
    used = {i["id"] for i in pool[:MAX_STEPS]}
    seen = {i["id"] for i in pool}
    for g in _general(lang):
        if len(steps) < MIN_STEPS and not COVERS.get(g["id"], set()) & seen:
            steps.append(_step(g))
            seen |= {g["id"]} | COVERS.get(g["id"], set())
    quick = [clip(i["title"].rstrip(".") + ".", LIMITS["quick"])
             for i in pool if i["effort"] == "easy" and i["id"] not in used][:MAX_QUICK]
    general = [(gid, he if lang == "he" else en) for gid, en, he in GENERAL_QUICK]
    for q in [q for gid, q in general if not ({gid} | COVERS.get(gid, set())) & seen] + [q for _, q in general]:
        if len(quick) < MIN_QUICK and q not in quick:
            quick.append(q)
    return {"summary": template_summary(facts, steps, lang), "steps": steps, "quick_wins": quick}


# ------------------------------------------------------------------------ the entry

def result(status: str, *, demo: bool = False, plan: dict | None = None, model: str | None = None,
           cost: float = 0.0, reason: str | None = None) -> dict:
    out = {"status": status, "demo": demo, "summary": "", "steps": [], "quick_wins": [], "model": model,
           "cost_usd": round(float(cost or 0.0), 6)}
    if plan:
        out.update(summary=plan["summary"], steps=[dict(s) for s in plan["steps"]], quick_wins=list(plan["quick_wins"]))
    if reason:
        out["reason"] = reason
    return out


def generate_plan(analysis: dict, *, lang: str = "he", mode: str = "demo", key: str | None = None,
                  budget: "PlanBudget | None" = None, post=None) -> dict:
    """The owner's GEO plan. See the module docstring for the result shape.

    mode:   "off" -> skipped; "demo" -> template plan (demo: true, free); "live" -> Claude Haiku, needs `key`
            (without one it falls back to the template plan).
    budget: a PlanBudget: live plans are capped per day in dollars and cached per domain for 24 hours.
    post:   post(url, headers, body) -> decoded JSON (tests inject a fake); default post_json, with retries."""
    if mode not in ("off", "demo", "live"):
        raise ValueError(f"mode must be 'off', 'demo' or 'live', got {mode!r}")
    lang = norm_lang(lang)
    if mode == "off":
        return result("skipped", reason=text(lang, "reason_off"))
    facts = plan_facts(analysis, lang)
    if mode == "demo" or not key:
        return result("done", demo=True, plan=template_plan(facts, lang))
    return live_plan(facts, lang, key=key, budget=budget, post=post)


def live_plan(facts: dict, lang: str, *, key: str, budget=None, post=None) -> dict:
    raise NotImplementedError("live plans come in the next part")
