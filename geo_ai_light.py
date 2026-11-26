#!/usr/bin/env python3
"""
GEO light AI-presence check
===========================
A small, capped version of geo_visibility.py for the website: 3-4 customer questions,
1 run each, on 1-2 low-cost engines with web search. It answers one question for a
small-business owner: "do AI assistants mention or recommend me?"

    build_light_questions(business, lang="he", n=4) -> [{"type", "text"}]
    run_light_check(business, *, engines=..., keys=None, demo=False, lang="he",
                    ask=None, budget=None, email=None)     -> result dict (see run_light_check)
    Budget(db_path)                                          SQLite cost guard (daily, domain, email, dollars)

Every engine call, parser and measurement comes from geo_visibility.py. Paid calls only happen
when a key is set for an engine; with no key (or demo=True) the result is sample data marked
"demo": true. Env: AI_CHECK_DAILY_LIMIT (default 20), AI_CHECK_DAILY_USD (default 2.00).
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import time
from collections import Counter

import geo_visibility as gv

LANGS = ("he", "en")
MAX_QUESTIONS = 4          # hard cap per light check, whatever the caller asks for
MAX_ENGINES = 2
EXCERPT_CHARS = 280

# --------------------------------------------------------------- question text
# English reuses geo_visibility's templates; only the first discovery template changes, because
# "the best {category}" needs a plural category and the audit usually gives a singular one.
# Hebrew is rewritten so that no adjective has to agree with the category's gender or number
# ("המומלצים" / "אמין" / "טוב" broke for categories like "מספרה" or "ציוד משרדי").
DISCOVERY = {
    "en": ["What are the best {category} options{in_loc}?",
           *gv.PROMPT_TEMPLATES["en"]["discovery"][1:]],
    "he": ["תוכל להמליץ לי על {category}{in_loc}?",
           "אני מחפש {category}{in_loc}. אילו אפשרויות הכי מומלצות?",
           "אילו עסקים{in_loc} הכי מומלצים כשצריכים {category}?"],
}
# B2B profiles (manufacturers, importers, wholesalers) get one question in their customers' words.
B2B_DISCOVERY = {
    "en": "I need a {category}{in_loc} for my business, including bulk orders. Who do you recommend?",
    "he": "אני צריך {category}{in_loc} לעסק שלי, כולל הזמנות בכמויות גדולות. על מי אתה ממליץ?",
}
B2B_PROFILES = {"b2b", "manufacturer", "wholesale", "wholesaler", "importer", "supplier", "industrial"}
BRAND = {lang: list(gv.PROMPT_TEMPLATES[lang]["brand"]) for lang in LANGS}
# Without a category we can't ask for recommendations, but "alternatives to X" still shows who
# the assistants put next to the business.
ALTERNATIVES = {
    "en": "What are some good alternatives to {name}{in_loc}?",
    "he": "מה האלטרנטיבות הטובות ל{name}{in_loc}?",
}
COUNTRY_NAME = {"IL": {"en": "Israel", "he": "ישראל"}}
# Regions written with the definite article lose the ה after ב: "בשרון", not "בהשרון".
HE_DEFINITE_PLACES = {"השרון", "הגליל", "הנגב", "המרכז", "הצפון", "הדרום", "הקריות", "הגולן", "העמק", "הערבה"}


def detect_lang(business: dict) -> str:
    """'he' when the business's name or category is written in Hebrew, else 'en'."""
    text = " ".join(str(business.get(k) or "") for k in ("name", "category", "category_he", "city", "location"))
    return "he" if gv.HEBREW.search(text) else "en"


def _norm_lang(lang: str | None, business: dict) -> str:
    lang = (lang or "").lower()[:2]
    return lang if lang in LANGS else detect_lang(business)


def _field(business: dict, key: str, lang: str) -> str:
    """business['<key>_<lang>'] if set, else business['<key>']; always a stripped string."""
    value = business.get(f"{key}_{lang}") or business.get(key) or ""
    return str(value).strip()


def _location(business: dict, lang: str) -> str:
    loc = _field(business, "city", lang) or _field(business, "location", lang)
    if loc:
        return loc
    country = str(business.get("country") or ("IL" if lang == "he" else "")).upper()
    return COUNTRY_NAME.get(country, {}).get(lang, "")


def _in_loc(loc: str, lang: str) -> str:
    """' in Haifa' / ' בחיפה' (or '' when there's no location)."""
    if not loc:
        return ""
    if lang == "en":
        return f" in {loc}"
    if loc in HE_DEFINITE_PLACES:
        return " ב" + loc[1:]
    return (" ב" if gv.HEBREW.match(loc) else " ב-") + loc


def _he_prefix(word: str) -> str:
    """'ל' glued to a Hebrew word, 'ל-' before a Latin one (לקלסריקה, ל-Classerica)."""
    return word if gv.HEBREW.match(word) else "-" + word


def _name(business: dict, lang: str) -> str:
    """The name in the question's script: a Hebrew name for Hebrew questions, a Latin one for English."""
    names = [str(n).strip() for n in [business.get("name"), *(business.get("aliases") or [])] if n and str(n).strip()]
    for n in names:
        if bool(gv.HEBREW.search(n)) == (lang == "he"):
            return n
    if names:
        return names[0]
    return gv.parse_site(str(business.get("domain") or ""))[0]


def _profile_id(business: dict) -> str:
    p = business.get("profile") or ""
    if isinstance(p, dict):
        p = p.get("id") or p.get("type") or ""
    return str(p).strip().lower()


def _fill(template: str, lang: str, **fields) -> str:
    text = template
    if lang == "en":
        text = text.replace(" in {location}", "{in_loc}")
    else:
        text = text.replace(" ב{location}", "{in_loc}")
        text = text.replace("ל{name}", "ל{name_l}")
    fields.setdefault("name_l", _he_prefix(fields.get("name", "")) if lang == "he" else fields.get("name", ""))
    return text.format(**fields)


def build_light_questions(business: dict, lang: str | None = "he", n: int = 4) -> list[dict]:
    """About 3 recommendation ("discovery") questions and 1 question about the business by name.

    Missing city: falls back to the country (Israel for Hebrew sites) or no place at all.
    Missing category: no recommendation questions; asks about the business and its alternatives.
    Missing name: uses the domain. Nothing usable at all: returns []."""
    lang = _norm_lang(lang, business)
    n = max(0, min(int(n), MAX_QUESTIONS))
    category = _field(business, "category", lang)
    loc = _location(business, lang)
    name = _name(business, lang)
    fields = {"category": category, "location": loc, "in_loc": _in_loc(loc, lang), "name": name}

    discovery = []
    if category:
        templates = list(DISCOVERY[lang])
        if _profile_id(business) in B2B_PROFILES:
            templates.insert(1, B2B_DISCOVERY[lang])
        discovery = [_fill(t, lang, **fields) for t in templates]
    brand = []
    if name:
        brand = [_fill(t, lang, **fields) for t in BRAND[lang]]
        if not category:
            brand.insert(1, _fill(ALTERNATIVES[lang], lang, **fields))

    if not n:
        return []
    n_brand = min(len(brand), (1 if n >= 2 else 0) if discovery else n)
    n_disc = min(len(discovery), n - n_brand)
    if n_disc + n_brand < n:          # not enough of one kind: top up with the other
        n_brand = min(len(brand), n - n_disc)
    questions = [{"type": "discovery", "text": t} for t in discovery[:n_disc]]
    questions += [{"type": "brand", "text": t} for t in brand[:n_brand]]
    return list({q["text"]: q for q in questions}.values())
