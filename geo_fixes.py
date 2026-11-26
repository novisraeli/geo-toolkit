"""
GEO fixes - ready-to-paste fixes for what geo_audit.py finds
============================================================
Pure functions: no network access and no import of geo_audit.py, so a future "we fix it for you"
service can reuse them. geo_audit.py collects the facts (BusinessFacts) and calls these.

    detect_platform(pages)            -> Platform           Wix, WordPress (+ Yoast / Rank Math), Shopify ...
    where_to_put(platform, kind)      -> str                short platform-specific steps
    merge_robots(existing, bots, ...) -> RobotsSuggestion   full robots.txt that lets AI search crawlers in
    business_jsonld(facts)            -> str                schema.org JSON-LD for the business
    faq_jsonld(pairs)                 -> str                FAQPage JSON-LD from the site's own Q&As
    suggested_questions(profile, lang)-> list[str]
    suggest_title_meta(facts)         -> dict               {"title", "description"}
    llms_txt(facts)                   -> str
    name_text(facts, ...)             -> str                a sentence with the business name, for the footer
    rank_fixes(fixes)                 -> list[Fix]          impact x ease

Text that goes ON the site follows the site's language (Hebrew or English); code stays code.
Every Fix also carries its title / why / how in both English and Hebrew (FIX_TEXT).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

FILL = "[FILL IN: {}]"
HEB_RE = re.compile(r"[\u05d0-\u05ea]")

# ------------------------------------------------------------------------ data


@dataclass
class BusinessFacts:
    """What the audit detected about the business. Empty strings mean 'not found'."""
    lang: str = "en"                 # the site's main language: "he" or "en"
    profile: str = "general"
    schema_type: str = "LocalBusiness"
    name: str = ""                   # the name in the site's main language
    alt_name: str = ""               # the name in the other language / script, if any
    url: str = ""
    phone: str = ""                  # as people read it, e.g. 09-765-4321
    phone_intl: str = ""             # +972-9-765-4321
    whatsapp: str = ""               # https://wa.me/972...
    email: str = ""
    street: str = ""
    city: str = ""
    postal_code: str = ""
    country: str = ""                # "IL", "US" or ""
    address_text: str = ""           # the address as written on the site, when we couldn't split it
    hours_seen: str = ""             # visible opening hours as written on the site
    opening_hours: list = field(default_factory=list)    # schema.org openingHours already on the site
    logo: str = ""
    image: str = ""
    same_as: list = field(default_factory=list)          # social / profile links
    title: str = ""                  # the homepage <title> now
    description: str = ""            # the homepage meta description now
    category: str = ""               # what the business is, in the site's language
    area_served: list = field(default_factory=list)      # towns a trades business serves
    brands: list = field(default_factory=list)
    menu_url: str = ""
    key_pages: list = field(default_factory=list)        # [(label, url)]
    faq: list = field(default_factory=list)              # [(question, answer)]


@dataclass
class Platform:
    id: str = "custom"               # wix | wordpress | shopify | squarespace | weebly | godaddy | webflow | custom
    name: str = "Custom or unknown"
    seo_plugin: str = ""             # yoast | rankmath | aioseo (WordPress only)
    evidence: str = ""


@dataclass
class Fix:
    id: str
    check_id: str
    title: str
    why: str                         # why it matters for AI assistants, 1-2 sentences
    how: str                         # what to do, pointing at the snippet
    effort: str                      # easy | medium | hard
    impact: float                    # score points the fix is worth (0-100 scale)
    status: str                      # the check's status (fail / warn), "optional" for extras
    snippet: str = ""
    snippet_type: str = ""           # robots.txt | json-ld | meta | llms.txt | text
    snippet_lang: str = ""           # he | en | code
    where_to_put: str = ""
    priority: float = 0.0
    he: dict = field(default_factory=dict)   # {"title", "why", "how"} in Hebrew


@dataclass
class RobotsSuggestion:
    text: str                        # the full suggested robots.txt
    changes: list                    # plain-language list of what changed
    unblocked: list                  # search crawlers the new file lets in


# --------------------------------------------------------------------- helpers

def fill(what_he: str, what_en: str, lang: str) -> str:
    """A clear placeholder in the site's language: [FILL IN: city] / [FILL IN: עיר]."""
    return FILL.format(what_he if lang == "he" else what_en)


def t(lang: str, he: str, en: str) -> str:
    return he if lang == "he" else en


def shorten(text: str, limit: int) -> str:
    """Cut at the last sentence end that fits, else at the last word boundary. Never mid-word."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", cut)]
    if ends and ends[-1] >= limit * 0.4:
        return cut[:ends[-1]].strip()
    space = cut.rfind(" ", 0, limit)
    return (cut[:space] if space > 0 else text[:limit]).rstrip(" ,;:-–")


def safe_json(obj) -> str:
    """JSON that can sit inside <script type="application/ld+json"> without breaking out of it.
    '</' becomes '<\\/', and '<!--' / '<script' get a \\u003c, all valid JSON escapes inside strings
    (json.dumps only ever puts '<' inside strings)."""
    s = json.dumps(obj, ensure_ascii=False, indent=2)
    s = s.replace("<!--", "\\u003c!--")
    s = re.sub(r"<(?=script)", r"\\u003c", s, flags=re.I)
    s = s.replace("</", "<\\/")
    return s.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def jsonld_script(obj) -> str:
    return '<script type="application/ld+json">\n' + safe_json(obj) + "\n</script>"


def jsonld_body(snippet: str) -> str:
    """The JSON inside a jsonld_script() snippet (for checking it parses)."""
    m = re.search(r"<script[^>]*>\s*(.*?)\s*</script>\s*$", snippet, re.S | re.I)
    return m.group(1) if m else snippet
