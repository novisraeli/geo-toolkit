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


# ------------------------------------------------------------------- platforms

# (id, name, markers in the HTML, markers in response headers). Order matters: first match wins.
PLATFORM_MARKERS = [
    ("wix", "Wix", r"static\.wixstatic\.com|Wix\.com Website Builder|wix-essential|_wixCIDX|wix-thunderbolt",
     r"x-wix-request-id"),
    ("shopify", "Shopify", r"cdn\.shopify\.com|Shopify\.theme|shopify-section|myshopify\.com",
     r"x-shopid|x-shopify-stage"),
    ("squarespace", "Squarespace", r"static1\.squarespace\.com|squarespace-cdn\.com|<!-- This is Squarespace", ""),
    ("weebly", "Weebly / Square Online", r"weebly\.com|editmysite\.com|square-online|Square Online", ""),
    ("godaddy", "GoDaddy Website Builder",
     r"img1\.wsimg\.com|Go Daddy Website Builder|GoDaddy Website Builder|Starfield Technologies", ""),
    ("webflow", "Webflow", r"data-wf-page|data-wf-site|assets\.website-files\.com|\.webflow\.io", ""),
    ("wordpress", "WordPress", r"/wp-content/|/wp-includes/|<meta[^>]+generator[^>]+WordPress", r"x-pingback"),
]
SEO_PLUGINS = [
    ("yoast", "Yoast SEO", r"yoast-schema-graph|optimized with the Yoast SEO|yoast\.com/wordpress"),
    ("rankmath", "Rank Math", r"rank-math|Search Engine Optimization by Rank Math"),
    ("aioseo", "All in One SEO", r"aioseo|All in One SEO"),
]


def detect_platform(pages) -> Platform:
    """pages: [(html, headers)]. Finds the website builder from markers in the HTML or headers."""
    pages = list(pages)
    for pid, name, html_rx, hdr_rx in PLATFORM_MARKERS:
        for markup, headers in pages:
            m = re.search(html_rx, markup or "", re.I)
            hdr = next((k for k in (headers or {}) if hdr_rx and re.fullmatch(hdr_rx, str(k), re.I)), None)
            if not (m or hdr):
                continue
            plat = Platform(pid, name, evidence=(f"'{m.group()[:40]}' in the page code" if m
                                                 else f"the {hdr} header"))
            if pid == "wordpress":
                for sid, sname, rx in SEO_PLUGINS:
                    if any(re.search(rx, mk or "", re.I) for mk, _ in pages):
                        plat.seo_plugin, plat.name = sid, f"WordPress + {sname}"
                        break
            return plat
    return Platform()


# Short steps per platform and kind of fix. Builders rename menus now and then; the steps name the
# section to look in rather than every click.
WHERE = {
    "wix": {
        "robots": "Wix: Dashboard → Marketing & SEO → SEO → Robots.txt Editor (under Tools and settings). "
                  "Replace the text with the suggested file and save.",
        "jsonld": "Wix: Dashboard → Settings → Custom Code (under Advanced) → + Add Custom Code. Paste the code, "
                  "choose 'All pages' and 'Head', then Apply. (Per page: the page's SEO settings → Advanced SEO "
                  "→ Structured data markup.)",
        "meta": "Wix editor: Pages & Menu → the page's ⋯ menu → SEO basics → Title tag and Meta description.",
        "llms": "Wix doesn't let you upload files to the site's root folder. Look for an llms.txt option under "
                "Marketing & SEO; otherwise skip this optional step.",
        "content": "Wix editor: click the text box (footer, header or About section) and type the text.",
        "buttons": "Wix editor: click each WhatsApp or phone button → Link (or the WhatsApp app's settings) and "
                   "correct the number; check the header, footer and every page, then the number in the text.",
        "noindex": "Wix editor: Pages & Menu → the page's ⋯ menu → SEO basics → turn on 'Let search engines "
                   "index this page'.",
        "faq": "Wix editor: add a page (Pages & Menu → + Add Page) with the Wix FAQ app, or text with each "
               "question as a heading.",
    },
    "wordpress": {
        "robots": "WordPress: edit robots.txt with your SEO plugin's file editor, or in your host's file manager "
                  "(the file is in the site's root folder).",
        "jsonld": "WordPress: paste the code with a header-code plugin (for example WPCode → Code Snippets → "
                  "Header & Footer → Header), or fill in your SEO plugin's business settings instead.",
        "meta": "WordPress: with an SEO plugin (Yoast or Rank Math), edit the page → SEO box → title and meta "
                "description.",
        "llms": "WordPress: upload llms.txt to the site's root folder with your host's file manager, or use an SEO "
                "plugin that has an llms.txt setting.",
        "content": "WordPress: Appearance → Widgets (footer), or edit the page in the block editor.",
        "noindex": "WordPress: Settings → Reading → untick 'Discourage search engines from indexing this site', "
                   "and check the page's SEO-plugin settings.",
        "faq": "WordPress: add a page with each question as a heading (the block editor's Details block works too).",
    },
    "wordpress:yoast": {
        "robots": "Yoast SEO → Tools → File editor → robots.txt. Paste the suggested file and save.",
        "jsonld": "Yoast SEO → Settings → Site representation covers the name, logo and social profiles. For the "
                  "full business details paste the code with a header-code plugin (e.g. WPCode → Header & Footer "
                  "→ Header); Yoast's Local SEO add-on can also do it.",
        "meta": "Edit the page → Yoast SEO box → SEO title and Meta description.",
        "noindex": "Edit the page → Yoast SEO box → Advanced → 'Allow search engines to show this page in search "
                   "results?' → Yes.",
    },
    "wordpress:rankmath": {
        "robots": "Rank Math → General Settings → Edit robots.txt. Paste the suggested file and save.",
        "jsonld": "Rank Math → Titles & Meta → Local SEO (business type, address, phone, hours), or paste the code "
                  "with a header-code plugin (e.g. WPCode → Header & Footer → Header).",
        "meta": "Edit the page → Rank Math box → Edit Snippet → Title and Description.",
        "noindex": "Edit the page → Rank Math box → Advanced → Robots Meta → Index.",
    },
    "shopify": {
        "robots": "Shopify: Online Store → Themes → ⋯ → Edit code → Templates → Add a new template → robots.txt. "
                  "Keep Shopify's default rules and add the new lines.",
        "jsonld": "Shopify: Online Store → Themes → ⋯ → Edit code → layout/theme.liquid, and paste the code just "
                  "before </head>.",
        "meta": "Shopify: Online Store → Preferences → Homepage title and meta description (other pages: "
                "'Search engine listing' at the bottom of each page).",
        "llms": "Shopify can't serve a file from the site's root folder directly; skip this optional step or ask a "
                "developer.",
        "content": "Shopify: Online Store → Themes → Customize, and edit the footer or a text section.",
    },
    "squarespace": {
        "robots": "Squarespace writes robots.txt for you. In Settings → Crawlers, make sure search engine and AI "
                  "crawlers aren't blocked.",
        "jsonld": "Squarespace: Settings → Advanced → Code Injection → Header.",
        "meta": "Squarespace: Marketing → SEO (site-wide), or each page's Settings → SEO.",
    },
    "weebly": {
        "robots": "Weebly / Square Online write robots.txt for you. In Settings → SEO, make sure the site isn't "
                  "hidden from search engines.",
        "jsonld": "Weebly: Settings → SEO → Header Code. Square Online: the site's SEO settings, if your plan has "
                  "header code.",
        "meta": "Weebly: Settings → SEO (site), or Pages → the page → SEO Settings.",
    },
    "godaddy": {
        "robots": "GoDaddy Website Builder manages robots.txt for you. Check Settings → SEO / search engine "
                  "visibility, or ask GoDaddy support.",
        "jsonld": "GoDaddy Website Builder: Settings → Site-wide code (head), if your plan has it; otherwise ask "
                  "GoDaddy support.",
        "meta": "GoDaddy Website Builder: Settings → SEO, or each page's settings → SEO.",
    },
    "webflow": {
        "robots": "Webflow: Site settings → SEO → robots.txt.",
        "jsonld": "Webflow: Site settings → Custom code → Head code (or the page's settings → Custom code).",
        "meta": "Webflow: the page's settings → SEO settings → Title tag and Meta description.",
    },
    "custom": {
        "robots": "Upload the file as robots.txt to the root folder of the site (it should open at "
                  "yoursite/robots.txt), or send it to your developer.",
        "jsonld": "Ask your developer to paste the code inside the <head> of the homepage (every page is fine too).",
        "meta": "Ask your developer to update the <title> and <meta name=\"description\"> tags of the homepage.",
        "llms": "Upload the file as llms.txt to the root folder of the site (it should open at yoursite/llms.txt).",
        "content": "Edit the page text in your website editor, or send the text to your developer.",
        "buttons": "In your website editor, open each WhatsApp or phone button (header, footer, contact page, "
                   "floating button) and correct the number in its link: tel:+972... or https://wa.me/972... "
                   "(country code, no leading 0, no spaces).",
        "noindex": "Remove <meta name=\"robots\" content=\"noindex\"> (or the X-Robots-Tag header) from the page.",
        "faq": "Add a page with each question as a heading and the answer as normal text below it.",
        "firewall": "In your firewall or bot-protection settings (Cloudflare, Wordfence, your host's 'bot "
                    "protection'), allow verified AI search crawlers such as OAI-SearchBot, Claude-SearchBot and "
                    "PerplexityBot.",
    },
}


# ------------------------------------------------------------------ robots.txt

def _token(agent: str) -> str:
    m = re.match(r"[A-Za-z_-]+", agent.strip())
    return m.group().lower() if m else agent.strip().lower()


def _robots_groups(lines: list[str]) -> list[dict]:
    """Groups with line numbers, using the same grouping as geo_audit.parse_robots (RFC 9309)."""
    groups, current, in_agents = [], None, False
    for i, line in enumerate(lines):
        body = line.split("#", 1)[0].strip()
        if ":" not in body:
            continue
        key, _, value = body.partition(":")
        key = re.sub(r"[\s_]", "-", key.strip().lower())
        value = value.strip()
        if key in ("user-agent", "useragent"):
            if current is None or not in_agents:
                current = {"agents": [], "rules": []}
                groups.append(current)
            current["agents"].append((i, value))
            in_agents = True
        elif key in ("allow", "disallow", "dissallow", "dissalow", "disalow"):
            if current is not None:
                current["rules"].append((i, key == "allow", value))
            in_agents = False
    return groups


def merge_robots(existing: str, bots: list[str], key_paths: list[str], allows, sitemap: str = "",
                 training_bots: list[str] = ()) -> RobotsSuggestion:
    """A full robots.txt that lets `bots` (the AI search crawlers) read '/' and the key pages, keeping
    every other rule. `allows(rules, path)` is the RFC 9309 matcher (geo_audit.robots_allows).
      - a group that names only search crawlers: the rules that block them are commented out;
      - a group that also names other crawlers (e.g. GPTBot + OAI-SearchBot): only the search crawler's
        User-agent line is commented out, so the other crawler keeps its rules;
      - crawlers that were blocked through 'User-agent: *' get their own group at the end, with the
        '*' rules that don't block them (so private folders stay private) and 'Allow: /'.
    Training crawlers are never touched: blocking them is the owner's choice."""
    lines = re.split(r"\r\n|\r|\n", (existing or "").lstrip("﻿"))
    while lines and not lines[-1].strip():
        lines.pop()
    paths = ["/"] + [p for p in dict.fromkeys(key_paths) if p and p != "/"]
    groups = _robots_groups(lines)
    lower = {b.lower(): b for b in bots}

    def rules_for(bot: str, gs: list[dict]) -> list:
        named = [g for g in gs if any(a.strip() != "*" and _token(a) == bot.lower() for _, a in g["agents"])]
        named = named or [g for g in gs if any(a.strip() == "*" for _, a in g["agents"])]
        return [(allow, pat) for g in named for _, allow, pat in g["rules"]]

    def blocks(pattern: str) -> bool:
        return any(not allows([(False, pattern)], p) for p in paths)

    blocked = [b for b in bots if not all(allows(rules_for(b, groups), p) for p in paths)]
    out, changes, new_group = list(lines), [], []
    mark = "# [GEO audit] "
    for g in groups:
        named = [(i, a) for i, a in g["agents"] if _token(a) in lower and lower[_token(a)] in blocked]
        if not named:
            continue
        others = [a for _, a in g["agents"] if _token(a) not in lower]
        if others:
            for i, a in named:
                out[i] = mark + lines[i] + "   (moved to its own group below)"
                new_group.append(lower[_token(a)])
            changes.append(f"Took {', '.join(lower[_token(a)] for _, a in named)} out of the group it shared "
                           f"with {', '.join(others)}; " + (f"{others[0]} keeps its rules." if len(others) == 1
                                                             else f"{', '.join(others)} keep their rules."))
        else:
            for i, allow, pat in g["rules"]:
                if not allow and pat and blocks(pat):
                    out[i] = mark + lines[i] + "   (this blocked AI search tools)"
            changes.append(f"Removed the rules that blocked {', '.join(lower[_token(a)] for _, a in named)}.")
    explicit = {lower[_token(a)] for g in groups for _, a in g["agents"] if _token(a) in lower}
    new_group += [b for b in blocked if b not in explicit]
    if new_group:
        star = [(allow, pat) for g in groups if any(a.strip() == "*" for _, a in g["agents"])
                for _, allow, pat in g["rules"]]
        kept = [(allow, pat) for allow, pat in star if pat and (allow or not blocks(pat)) and (allow, pat) != (True, "/")]
        if groups and not groups[-1]["rules"]:
            out.append("Disallow:")     # close a trailing User-agent run so our group doesn't join it
        out += ["", "# AI search tools may read the site (added by the GEO audit)."]
        if training_bots:
            out.append("# Training crawlers (" + ", ".join(training_bots) + ") are left as they were: "
                       "that's your choice.")
        out += [f"User-agent: {b}" for b in dict.fromkeys(new_group)]
        out += [f"{'Allow' if allow else 'Disallow'}: {pat}" for allow, pat in kept] + ["Allow: /"]
        changes.append(f"Added a group that lets {', '.join(dict.fromkeys(new_group))} read the site"
                       + (f", keeping your other rules for them ({len(kept)})" if kept else "") + ".")
    if sitemap and blocked and not re.search(r"^\s*sitemap\s*:", existing or "", re.I | re.M):
        out += ["", f"Sitemap: {sitemap}"]
        changes.append("Added a Sitemap line.")
    text = "\n".join(out).strip("\n") + "\n"
    return RobotsSuggestion(text if blocked else (existing or ""), changes if blocked else [], blocked)


def where_to_put(platform: Platform | None, kind: str) -> str:
    """Steps for one kind of fix: robots, jsonld, meta, llms, content, noindex, faq or firewall."""
    p = platform or Platform()
    for key in ([f"{p.id}:{p.seo_plugin}"] if p.seo_plugin else []) + [p.id, "custom"]:
        if kind in WHERE.get(key, {}):
            return WHERE[key][kind]
    return ""


# ---------------------------------------------------------- schema.org JSON-LD

# What each schema.org type is called in plain words, (Hebrew, English).
CATEGORY = {
    "Dentist": ("מרפאת שיניים", "dental clinic"), "MedicalClinic": ("מרפאה", "medical clinic"),
    "BeautySalon": ("מכון יופי", "beauty salon"), "HairSalon": ("מספרה", "hair salon"),
    "NailSalon": ("סלון ציפורניים", "nail salon"), "DaySpa": ("ספא", "day spa"),
    "Physiotherapy": ("מכון פיזיותרפיה", "physiotherapy clinic"), "VeterinaryCare": ("מרפאה וטרינרית", "vet clinic"),
    "Optician": ("אופטיקה", "optician"), "Restaurant": ("מסעדה", "restaurant"), "Bakery": ("מאפייה", "bakery"),
    "CafeOrCoffeeShop": ("בית קפה", "cafe"), "BarOrPub": ("בר", "bar"),
    "LegalService": ("משרד עורכי דין", "law firm"), "AccountingService": ("משרד רואי חשבון", "accounting firm"),
    "InsuranceAgency": ("סוכנות ביטוח", "insurance agency"), "Notary": ("נוטריון", "notary"),
    "RealEstateAgent": ("משרד תיווך", "real estate agent"),
    "ProfessionalService": ("שירותים מקצועיים", "professional services"),
    "Plumber": ("אינסטלטור", "plumber"), "Electrician": ("חשמלאי", "electrician"),
    "Locksmith": ("מנעולן", "locksmith"), "RoofingContractor": ("איטום גגות", "roofing contractor"),
    "HVACBusiness": ("מיזוג אוויר", "heating and air conditioning"), "HousePainter": ("צביעת בתים", "house painter"),
    "MovingCompany": ("הובלות", "moving company"), "GeneralContractor": ("קבלן שיפוצים", "general contractor"),
    "HomeAndConstructionBusiness": ("שירותי בית ובנייה", "home services"), "Store": ("חנות", "shop"),
    "Organization": ("יצרן וספק לעסקים", "manufacturer and supplier"), "LocalBusiness": ("עסק", "local business"),
}
NO_HOURS_TYPES = {"Organization"}


def _ph(f: BusinessFacts, he: str, en: str) -> str:
    return fill(he, en, f.lang)


def business_data(f: BusinessFacts) -> dict:
    """schema.org data for the business, prefilled with what we found; [FILL IN: ...] for the rest.
    B2B uses Organization (schema.org has no 'Manufacturer' type) with brands and a sales contact."""
    stype = f.schema_type or "LocalBusiness"
    d: dict = {"@context": "https://schema.org", "@type": stype,
               "name": f.name or _ph(f, "שם העסק", "business name")}
    if f.alt_name:
        d["alternateName"] = f.alt_name
    d["url"] = f.url
    if f.logo:
        d["logo"] = f.logo
    if stype not in NO_HOURS_TYPES:
        d["image"] = f.image or _ph(f, "קישור לתמונה של העסק", "link to a photo of the business")
    if f.description:
        d["description"] = shorten(f.description, 300)
    d["telephone"] = f.phone_intl or f.phone or _ph(f, "טלפון, למשל +972-3-1234567", "phone, e.g. +1-555-201-3344")
    if f.email:
        d["email"] = f.email
    address = {"@type": "PostalAddress"}
    if f.profile != "home_service" or f.street:
        address["streetAddress"] = f.street or _ph(f, "רחוב ומספר", "street and number")
    address["addressLocality"] = f.city or _ph(f, "עיר או יישוב", "city")
    if f.profile != "home_service":
        address["postalCode"] = f.postal_code or _ph(f, "מיקוד", "postal code")
    address["addressCountry"] = f.country or _ph(f, "קוד מדינה, למשל IL", "country code, e.g. US")
    d["address"] = address
    if f.profile == "home_service":
        d["areaServed"] = [{"@type": "City", "name": t} for t in f.area_served] or [
            _ph(f, "הערים והאזורים שאתם משרתים", "towns and areas you serve")]
    if stype not in NO_HOURS_TYPES and f.profile != "b2b":
        seen = f" ({t(f.lang, 'באתר כתוב', 'your site says')}: {f.hours_seen})" if f.hours_seen else ""
        d["openingHours"] = f.opening_hours or [_ph(f, "שעות פתיחה בפורמט Su-Th 09:00-18:00" + seen,
                                                    "opening hours as Mo-Fr 09:00-18:00" + seen)]
    if f.profile == "restaurant":
        d["servesCuisine"] = _ph(f, "סוג המטבח, למשל ים תיכוני", "cuisine, e.g. Mediterranean")
        d["menu"] = f.menu_url or _ph(f, "קישור לתפריט", "link to your menu")
        d["acceptsReservations"] = _ph(f, "true או false", "true or false")
    if f.profile == "b2b":
        d["brand"] = [{"@type": "Brand", "name": b} for b in f.brands[:12]] or [
            {"@type": "Brand", "name": _ph(f, "שם מותג", "brand name")}]
        contact = {"@type": "ContactPoint", "contactType": "sales",
                   "telephone": d["telephone"]}
        if f.email:
            contact["email"] = f.email
        contact["availableLanguage"] = ["Hebrew", "English"] if f.lang == "he" else ["English"]
        d["contactPoint"] = contact
    d["sameAs"] = f.same_as[:8] or [_ph(f, "קישורים לפרופיל העסק בגוגל, פייסבוק, אינסטגרם, לינקדאין",
                                        "links to your Google Business Profile, Facebook, Instagram, LinkedIn")]
    return d


def business_jsonld(f: BusinessFacts) -> str:
    return jsonld_script(business_data(f))


def faq_data(pairs: list) -> dict:
    return {"@context": "https://schema.org", "@type": "FAQPage",
            "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
                           for q, a in pairs[:20] if q and a]}


def faq_jsonld(pairs: list) -> str:
    """FAQPage JSON-LD from the questions and answers already on the site."""
    return jsonld_script(faq_data(pairs))


SUGGESTED_QUESTIONS = {
    "general": (
        ["מה בדיוק אתם עושים, ולמי?", "באילו אזורים אתם נותנים שירות?", "איך יוצרים איתכם קשר, ותוך כמה זמן עונים?",
         "כמה זה עולה, בערך?", "מה שעות הפעילות שלכם?", "מה מייחד אתכם מעסקים דומים?"],
        ["What exactly do you do, and for whom?", "Which areas do you serve?",
         "How do I contact you, and how fast do you reply?", "Roughly how much does it cost?",
         "What are your opening hours?", "What makes you different from similar businesses?"]),
    "local_shop": (
        ["אילו מוצרים ומותגים יש אצלכם?", "יש משלוחים? לאן ותוך כמה זמן?", "אפשר להחזיר או להחליף מוצר?",
         "איפה החנות ומה שעות הפתיחה?", "אפשר להזמין באתר או בטלפון?", "יש אחריות על המוצרים?"],
        ["Which products and brands do you carry?", "Do you deliver? Where, and how fast?",
         "Can I return or exchange an item?", "Where is the shop and when are you open?",
         "Can I order online or by phone?", "Do your products come with a warranty?"]),
    "restaurant": (
        ["צריך להזמין מקום מראש?", "יש מנות צמחוניות, טבעוניות או ללא גלוטן?", "האם המקום כשר?",
         "יש חניה קרובה?", "אפשר להזמין משלוח או טייק אוויי?", "אפשר לערוך אצלכם אירוע פרטי?"],
        ["Do I need to book a table?", "Do you have vegetarian, vegan or gluten-free dishes?",
         "Is there parking nearby?", "Do you offer takeout or delivery?", "Can I book a private event?",
         "Are children welcome?"]),
    "clinic": (
        ["איך קובעים תור, ותוך כמה זמן אפשר להגיע?", "יש הסדר עם קופות החולים או עם חברות ביטוח?",
         "מה כולל הביקור הראשון?", "אתם מטפלים גם בילדים?", "מה עושים במקרה חירום או כאב חזק?",
         "המרפאה נגישה ויש חניה?"],
        ["How do I book an appointment, and how soon can I come in?", "Do you work with my insurance?",
         "What happens at the first visit?", "Do you treat children?", "What should I do in an emergency?",
         "Is the clinic accessible, and is there parking?"]),
    "professional_service": (
        ["באילו תחומים אתם מתמחים?", "כמה עולה פגישת ייעוץ ראשונה?", "איך נראה התהליך מהפנייה הראשונה ועד הסוף?",
         "אפשר להיפגש בזום, או רק במשרד?", "כמה זמן לוקח טיפול בתיק כמו שלי?", "אילו מסמכים כדאי להביא לפגישה?"],
        ["Which areas do you specialise in?", "How much does a first consultation cost?",
         "What does the process look like from first call to finish?", "Can we meet online, or only at the office?",
         "How long does a case like mine usually take?", "What documents should I bring to the first meeting?"]),
    "home_service": (
        ["באילו ערים ואזורים אתם עובדים?", "תוך כמה זמן אפשר להגיע? יש שירות חירום?", "כמה עולה ביקור או הצעת מחיר?",
         "יש אחריות על העבודה?", "אתם עובדים גם בערבים ובשישי?", "יש לכם רישיון וביטוח?"],
        ["Which towns and areas do you cover?", "How fast can you come out? Do you offer emergency service?",
         "How much does a call-out or a quote cost?", "Is your work guaranteed?",
         "Do you work evenings and weekends?", "Are you licensed and insured?"]),
    "b2b": (
        ["אתם יצרנים, יבואנים או משווקים?", "מה כמות המינימום להזמנה?", "אתם מוכרים גם ללקוחות פרטיים, או רק לעסקים?",
         "אפשר לקבל מוצרים במיתוג או בהתאמה אישית?", "איך מקבלים קטלוג והצעת מחיר?",
         "תוך כמה זמן מגיעה הזמנה, ולאן אתם שולחים?"],
        ["Are you the manufacturer, the importer or a distributor?", "What is the minimum order quantity?",
         "Do you sell to private customers, or only to businesses?", "Can you make custom or private-label products?",
         "How do I get a catalog and a price quote?", "How long does delivery take, and where do you ship?"]),
}


def suggested_questions(profile: str, lang: str) -> list[str]:
    he, en = SUGGESTED_QUESTIONS.get(profile, SUGGESTED_QUESTIONS["general"])
    return he if lang == "he" else en


TITLE_MAX, DESC_MAX = 60, 155


def category_text(f: BusinessFacts) -> str:
    """What the business is, in the site's language."""
    if f.category:
        return f.category
    he, en = CATEGORY.get(f.schema_type, CATEGORY["LocalBusiness"])
    return t(f.lang, he, en)


def _in_city(f: BusinessFacts) -> str:
    if not f.city or f.profile == "b2b":
        return ""
    return t(f.lang, f" ב{f.city}", f" in {f.city}")


def suggest_title_meta(f: BusinessFacts) -> dict:
    """A page title (max 60 characters) and meta description (max 155) built from the name, what the
    business is and its town. A good existing description is shortened, not replaced."""
    name, cat, city = f.name or fill("שם העסק", "business name", f.lang), category_text(f), _in_city(f)
    both = f"{name} {f.alt_name}" if f.alt_name else name
    title = next((x for x in (f"{both} | {cat}{city}", f"{name} | {cat}{city}", f"{both} | {cat}",
                              f"{name} | {cat}", name) if len(x) <= TITLE_MAX), shorten(name, TITLE_MAX))
    phone = t(f.lang, f" טלפון: {f.phone}.", f" Call {f.phone}.") if f.phone else ""
    if f.description and len(f.description) >= 50:
        desc = shorten(f.description, DESC_MAX)
        if f.alt_name and f.alt_name.lower() not in desc.lower() and len(desc) + len(f.alt_name) + 3 <= DESC_MAX:
            desc = desc.replace(name, f"{name} ({f.alt_name})", 1) if name in desc else desc
    else:
        usp = fill("מה מייחד אתכם, במשפט אחד", "what makes you special, in one sentence", f.lang)
        desc = f"{name}{f' ({f.alt_name})' if f.alt_name else ''} – {cat}{city}. {usp}.{phone}"
        if len(desc) > DESC_MAX:
            desc = f"{name} – {cat}{city}. {usp}."
    return {"title": title, "description": shorten(desc, DESC_MAX)}


def title_meta_text(f: BusinessFacts) -> str:
    s = suggest_title_meta(f)
    return (t(f.lang, "כותרת העמוד (title):", "Page title:") + f"\n{s['title']}\n\n"
            + t(f.lang, "תיאור העמוד (meta description):", "Meta description:") + f"\n{s['description']}\n")


def llms_txt(f: BusinessFacts) -> str:
    """A short llms.txt draft: name, what the business does, location, contact, key pages."""
    name = f.name or fill("שם העסק", "business name", f.lang)
    title = f"# {name}" + (f" ({f.alt_name})" if f.alt_name else "")
    summary = shorten(f.description, 250) if f.description else f"{name} – {category_text(f)}{_in_city(f)}."
    lines = [title, "", f"> {summary}", "", "## " + t(f.lang, "פרטי קשר", "Contact")]
    address = ", ".join(x for x in (f.street, f.city) if x) or f.address_text
    for label_he, label_en, value in (("טלפון", "Phone", f.phone), ("וואטסאפ", "WhatsApp", f.whatsapp),
                                      ("אימייל", "Email", f.email), ("כתובת", "Address", address),
                                      ("שעות פתיחה", "Opening hours", f.hours_seen),
                                      ("אזורי שירות", "Areas served", ", ".join(f.area_served))):
        if value:
            lines.append(f"- {t(f.lang, label_he, label_en)}: {value}")
    if f.key_pages:
        lines += ["", "## " + t(f.lang, "עמודים חשובים", "Key pages")]
        lines += [f"- [{label}]({url})" for label, url in f.key_pages[:10]]
    return "\n".join(lines) + "\n"


def name_text(f: BusinessFacts, missing: str = "") -> str:
    """A sentence with the business name in every language it uses (for the footer or About page),
    and alt text for the logo."""
    name = f.name or fill("שם העסק", "business name", f.lang)
    both = f"{name} ({f.alt_name})" if f.alt_name else name
    city = _in_city(f)
    return (t(f.lang, "משפט לפוטר או לעמוד אודות:", "A sentence for the footer or About page:") + "\n"
            + f"{both} – {category_text(f)}{city}.\n\n"
            + t(f.lang, "טקסט חלופי (alt) ללוגו:", "Alt text for the logo:") + "\n"
            + (f"{name} {f.alt_name}" if f.alt_name else name) + "\n")


# ------------------------------------------------------------- fix catalogue

# id -> (effort, (English title, why, how), (Hebrew title, why, how)). The report UI is English for
# now; the Hebrew text is carried in every Fix (fix.he) for Hebrew reports and the fix-it service.
FIX_TEXT = {
    "crawlers": ("easy",
        ("Let AI search tools read your site (robots.txt)",
         "Your robots.txt file tells the crawlers of ChatGPT, Claude, Perplexity or Google to stay out, so they "
         "can't read, cite or recommend you.",
         "Replace robots.txt with the suggested file below. It keeps all your current rules and only lets the AI "
         "search crawlers in."),
        ("לאפשר לכלי חיפוש של בינה מלאכותית לקרוא את האתר (robots.txt)",
         "קובץ robots.txt שלכם חוסם את הסורקים של ChatGPT, Claude, Perplexity או גוגל, ולכן הם לא יכולים לקרוא את "
         "האתר, לצטט אותו או להמליץ עליכם.",
         "החליפו את robots.txt בקובץ המוצע למטה. הוא שומר את כל הכללים הקיימים ורק מכניס את סורקי החיפוש של הבינה "
         "המלאכותית.")),
    "noindex": ("easy",
        ("Remove the 'noindex' setting that hides your site",
         "Your site tells search engines not to list it, so AI assistants that search the web won't find you.",
         "Turn off the 'hide from search engines' setting for the page."),
        ("להסיר את ההגדרה noindex שמסתירה את האתר",
         "האתר מבקש ממנועי החיפוש לא להציג אותו, ולכן גם עוזרי בינה מלאכותית שמחפשים ברשת לא ימצאו אתכם.",
         "בטלו את ההגדרה 'הסתר ממנועי חיפוש' בעמוד.")),
    "crawler_view": ("medium",
        ("Let AI search crawlers through your firewall",
         "Your firewall or bot protection turns AI search crawlers away, even though robots.txt lets them in.",
         "Allow verified AI search crawlers in your firewall or bot-protection settings."),
        ("לאפשר לסורקי חיפוש של בינה מלאכותית לעבור את חומת האש",
         "חומת האש או מערכת ההגנה מבוטים חוסמת את סורקי החיפוש של הבינה המלאכותית, גם כש-robots.txt מתיר להם.",
         "התירו בהגדרות חומת האש או ההגנה מבוטים את סורקי החיפוש המאומתים של הבינה המלאכותית.")),
    "content": ("hard",
        ("Add readable text to your homepage",
         "Many AI crawlers don't run JavaScript. With little readable text they have almost nothing to say about you.",
         "Add a few paragraphs: what you do, for whom, and where."),
        ("להוסיף טקסט קריא לעמוד הבית",
         "רוב סורקי הבינה המלאכותית לא מריצים JavaScript. בלי טקסט קריא אין להם כמעט מה לומר עליכם.",
         "הוסיפו כמה פסקאות: מה אתם עושים, למי ואיפה.")),
    "publish_site": ("hard",
        ("Publish your real website",
         "Your homepage is still a 'coming soon' placeholder. AI assistants can only describe and recommend what's "
         "written on your site, so for now they have nothing to go on.",
         "Replace the placeholder with a real homepage; even a simple one-page site is a good start. Write: your "
         "business name; what you do, in plain words; the services or products you offer; the city or area you "
         "serve; your phone number (as a tap-to-call link) and address; your opening hours; and a few questions "
         "customers often ask, with short answers. Run this check again once it's live, and we'll check the details."),
        ("לפרסם את האתר האמיתי שלכם",
         "דף הבית שלכם הוא עדיין דף זמני ('בקרוב'). עוזרי AI יכולים לתאר ולהמליץ רק על מה שכתוב באתר, ולכן כרגע "
         "אין להם על מה להתבסס.",
         "החליפו את הדף הזמני בדף בית אמיתי; גם אתר פשוט של עמוד אחד הוא התחלה טובה. כתבו: את שם העסק; מה אתם "
         "עושים, במילים פשוטות; השירותים או המוצרים שאתם מציעים; העיר או האזור שבו אתם עובדים; מספר טלפון "
         "(כקישור חיוג) וכתובת; שעות פתיחה; וכמה שאלות שלקוחות שואלים הרבה, עם תשובות קצרות. הריצו את הבדיקה "
         "שוב אחרי שהאתר עולה, ואז נבדוק את הפרטים.")),
    "schema": ("easy",
        ("Describe your business in code AI tools read (schema.org)",
         "Structured data gives AI tools your name, address, phone and hours without guessing.",
         "Paste the ready-made code below into your site's head. Replace every [FILL IN: ...] first."),
        ("לתאר את העסק בקוד שכלי בינה מלאכותית קוראים (schema.org)",
         "נתונים מובנים מוסרים לכלי הבינה המלאכותית את השם, הכתובת, הטלפון והשעות בלי לנחש.",
         "הדביקו את הקוד המוכן שלמטה ב-head של האתר. קודם החליפו כל [FILL IN: ...].")),
    "name_in_text": ("easy",
        ("Write your business name in the page text",
         "AI assistants match you by name. A name that's only in your logo, web address or email is invisible to them.",
         "Add the sentence below to your footer or About page, and use the suggested alt text for your logo."),
        ("לכתוב את שם העסק בטקסט של האתר",
         "עוזרי בינה מלאכותית מזהים אתכם לפי השם. שם שמופיע רק בלוגו, בכתובת האתר או במייל לא נראה להם.",
         "הוסיפו את המשפט שלמטה לפוטר או לעמוד אודות, והשתמשו בטקסט החלופי המוצע ללוגו.")),
    "phone": ("easy",
        ("Show your phone number as a tap-to-call link",
         "'How do I contact them?' is one of the most common questions AI assistants answer.",
         "Put the number in the header or footer of every page as a tap-to-call link."),
        ("להציג את מספר הטלפון כקישור לחיוג",
         "'איך יוצרים איתם קשר?' היא אחת השאלות הנפוצות ביותר שעוזרי בינה מלאכותית עונים עליהן.",
         "שימו את המספר בראש או בתחתית כל עמוד, כקישור לחיוג.")),
    "phone_consistency": ("easy",
        ("Use the same phone and WhatsApp number everywhere",
         "AI assistants quote whatever number they find. When your pages disagree, customers may get a number "
         "nobody answers.",
         "Pick one main number and one WhatsApp number, and update every button, the text, the page description "
         "and your business data."),
        ("להשתמש באותו מספר טלפון ווואטסאפ בכל מקום",
         "עוזרי בינה מלאכותית מצטטים את המספר שהם מוצאים. כשהעמודים סותרים זה את זה, לקוחות עלולים לקבל מספר שאף "
         "אחד לא עונה בו.",
         "בחרו מספר ראשי אחד ומספר וואטסאפ אחד, ועדכנו כל כפתור, את הטקסט, את תיאור העמוד ואת נתוני העסק.")),
    "phone_malformed": ("easy",
        ("Fix the broken WhatsApp or phone link",
         "A link with a wrong number opens a chat or call with a number that doesn't exist, so the customer gives up.",
         "Correct the number in the link (details below)."),
        ("לתקן את קישור הוואטסאפ או הטלפון השבור",
         "קישור עם מספר שגוי פותח שיחה או צ'אט למספר שלא קיים, והלקוח מוותר.",
         "תקנו את המספר בקישור (הפרטים למטה).")),
    "address": ("easy",
        ("Show your address (or the towns you serve)",
         "'Near me' questions are about location, so AI tools need to know where you are.",
         "Add your full address to the contact page and footer, with a map. If you go to the customer, list the "
         "towns you serve."),
        ("להציג כתובת (או את הערים שאתם משרתים)",
         "שאלות כמו 'ליד הבית' עוסקות במיקום, וכלי בינה מלאכותית צריכים לדעת איפה אתם.",
         "הוסיפו כתובת מלאה לעמוד יצירת הקשר ולפוטר, עם מפה. אם אתם מגיעים ללקוח, פרטו את הערים שבהן אתם עובדים.")),
    "hours": ("easy",
        ("List your opening hours on the site",
         "'Are they open now?' is a common question, and AI tools answer it from your site.",
         "Write your hours for each day in the footer or on the contact page, the same as on Google."),
        ("לפרסם שעות פתיחה באתר",
         "'האם הם פתוחים עכשיו?' היא שאלה נפוצה, וכלי בינה מלאכותית עונים עליה מתוך האתר שלכם.",
         "כתבו את השעות לכל יום בפוטר או בעמוד יצירת הקשר, זהות לשעות בגוגל.")),
    "services": ("medium",
        ("Describe each service in plain words",
         "AI tools match businesses to specific requests. A service that isn't written down won't be matched.",
         "Create a services page with a heading and a short paragraph for each service."),
        ("לתאר כל שירות במילים פשוטות",
         "כלי בינה מלאכותית מתאימים עסקים לבקשות ספציפיות. שירות שלא כתוב באתר לא יותאם.",
         "צרו עמוד שירותים עם כותרת ופסקה קצרה לכל שירות.")),
    "products": ("medium",
        ("List your products or product categories in text",
         "AI tools can only recommend products they can read about; pictures alone don't count.",
         "Give each product category a page with a heading and a few sentences."),
        ("לפרט את המוצרים או קטגוריות המוצרים בטקסט",
         "כלי בינה מלאכותית ממליצים רק על מוצרים שהם יכולים לקרוא עליהם. תמונות לבד לא מספיקות.",
         "תנו לכל קטגוריית מוצרים עמוד עם כותרת וכמה משפטים.")),
    "prices": ("medium",
        ("Show starting prices or price ranges",
         "People ask AI tools 'how much does it cost?'. Businesses with visible prices are easier to recommend.",
         "Add 'from' prices or price ranges for your main services."),
        ("להציג מחירים התחלתיים או טווחי מחירים",
         "אנשים שואלים כלי בינה מלאכותית 'כמה זה עולה?'. קל יותר להמליץ על עסק שהמחירים שלו גלויים.",
         "הוסיפו מחירי 'החל מ-' או טווחי מחירים לשירותים העיקריים.")),
    "faq": ("medium",
        ("Add an FAQ page with real customer questions",
         "AI assistants answer questions; clear Q&As on your site are the easiest thing for them to quote.",
         "Answer the suggested questions below, 2-3 sentences each, on one FAQ page."),
        ("להוסיף עמוד שאלות נפוצות עם שאלות אמיתיות של לקוחות",
         "עוזרי בינה מלאכותית עונים על שאלות, ושאלות ותשובות ברורות באתר הן הדבר הקל ביותר עבורם לצטט.",
         "ענו על השאלות המוצעות למטה, 2-3 משפטים לכל אחת, בעמוד שאלות נפוצות אחד.")),
    "faq_unreadable": ("medium",
        ("Make your FAQ readable without JavaScript",
         "Your FAQ page exists, but its questions only appear after scripts run, which many AI crawlers don't do.",
         "Put the questions and answers in the page itself, and add FAQPage code."),
        ("לדאוג שהשאלות הנפוצות ייקראו גם בלי JavaScript",
         "עמוד השאלות קיים, אבל השאלות מופיעות רק אחרי שסקריפטים רצים, ורוב סורקי הבינה המלאכותית לא מריצים אותם.",
         "שימו את השאלות והתשובות בתוך העמוד עצמו, והוסיפו קוד FAQPage.")),
    "faq_schema": ("easy",
        ("Label your FAQ for machines (FAQPage code)",
         "Your FAQ is readable; labeling each question and answer in code makes it unambiguous for AI tools.",
         "Paste the FAQPage code below on your FAQ page. It's built from your own questions and answers."),
        ("לסמן את השאלות הנפוצות בקוד (FAQPage)",
         "השאלות הנפוצות קריאות, אבל סימון של כל שאלה ותשובה בקוד הופך אותן לחד-משמעיות עבור כלי בינה מלאכותית.",
         "הדביקו את קוד FAQPage שלמטה בעמוד השאלות. הוא בנוי מהשאלות והתשובות שכבר באתר.")),
    "reviews": ("medium",
        ("Show customer reviews on your site",
         "AI tools lean on what customers say when deciding whom to recommend.",
         "Ask happy customers for Google reviews, and show a few short testimonials on the homepage."),
        ("להציג המלצות לקוחות באתר",
         "כלי בינה מלאכותית נשענים על מה שלקוחות אומרים כשהם מחליטים על מי להמליץ.",
         "בקשו מלקוחות מרוצים ביקורות בגוגל, והציגו כמה המלצות קצרות בעמוד הבית.")),
    "meta": ("easy",
        ("Rewrite your page title and description",
         "The title and description are often the first thing search and AI tools read about a page.",
         "Use the suggested title and description below."),
        ("לשכתב את כותרת העמוד והתיאור שלו",
         "הכותרת והתיאור הם לרוב הדבר הראשון שכלי חיפוש ובינה מלאכותית קוראים בעמוד.",
         "השתמשו בכותרת ובתיאור המוצעים למטה.")),
    "headings": ("easy",
        ("Organize your homepage with clear headings",
         "Headings tell AI tools what each part of the page is about.",
         "Use one main heading saying what you do and where, then a heading for each section."),
        ("לארגן את עמוד הבית עם כותרות ברורות",
         "כותרות מסבירות לכלי בינה מלאכותית במה עוסק כל חלק בעמוד.",
         "כותרת ראשית אחת שאומרת מה אתם עושים ואיפה, ואז כותרת לכל חלק.")),
    "https": ("medium",
        ("Turn on HTTPS",
         "Browsers and AI crawlers distrust sites without a working security certificate.",
         "Turn on the free SSL certificate in your hosting or website builder."),
        ("להפעיל HTTPS",
         "דפדפנים וסורקי בינה מלאכותית לא סומכים על אתרים בלי תעודת אבטחה תקינה.",
         "הפעילו את תעודת ה-SSL החינמית אצל ספק האחסון או בבונה האתרים.")),
    "sitemap": ("easy",
        ("Turn on your sitemap",
         "A sitemap lists every page so crawlers don't miss any.",
         "Turn on the sitemap in your website builder or SEO plugin, and submit it in Google Search Console."),
        ("להפעיל מפת אתר (sitemap)",
         "מפת אתר מונה את כל העמודים כדי שסורקים לא יפספסו אף אחד.",
         "הפעילו את מפת האתר בבונה האתרים או בתוסף ה-SEO, והגישו אותה ב-Google Search Console.")),
    "mobile": ("hard",
        ("Make your site work on phones",
         "Most local searches happen on phones, and search tools favor mobile-friendly pages.",
         "Use a mobile-friendly (responsive) theme or template."),
        ("להתאים את האתר לטלפונים",
         "רוב החיפושים המקומיים נעשים בטלפון, וכלי חיפוש מעדיפים עמודים שמותאמים לנייד.",
         "השתמשו בתבנית רספונסיבית שמותאמת לנייד.")),
    "links": ("easy",
        ("Fix broken menu links",
         "A menu link to a missing page is a dead end, and the page it should lead to never gets read.",
         "Fix or remove the broken links listed below."),
        ("לתקן קישורים שבורים בתפריט",
         "קישור בתפריט לעמוד שלא קיים הוא מבוי סתום, והעמוד שהוא אמור להוביל אליו לא נקרא.",
         "תקנו או הסירו את הקישורים השבורים שמופיעים למטה.")),
    "llms": ("easy",
        ("Add an llms.txt file (optional)",
         "llms.txt is a short summary of your site for AI tools. It's experimental: there's no clear evidence yet "
         "that they use it.",
         "Upload the draft below as llms.txt in the site's root folder, if your platform allows it."),
        ("להוסיף קובץ llms.txt (לא חובה)",
         "llms.txt הוא תקציר קצר של האתר עבור כלי בינה מלאכותית. זה תקן ניסיוני, ועדיין אין הוכחה ברורה שהם "
         "משתמשים בו.",
         "העלו את הטיוטה שלמטה כקובץ llms.txt לתיקייה הראשית של האתר, אם הפלטפורמה מאפשרת.")),
}
EASE = {"easy": 1.0, "medium": 0.6, "hard": 0.35}


def make_fix(fid: str, check_id: str, impact: float, status: str, effort: str = "", **kw) -> Fix:
    """A Fix with the catalogue's English and Hebrew text; kw overrides fields (snippet, how, ...)."""
    eff, (title, why, how), (he_title, he_why, he_how) = FIX_TEXT[fid]
    fix = Fix(id=fid, check_id=check_id, title=title, why=why, how=how, effort=effort or eff,
              impact=round(impact, 1), status=status, he={"title": he_title, "why": he_why, "how": he_how})
    for k, v in kw.items():
        setattr(fix, k, v)
    return fix


def rank_fixes(fixes: list[Fix]) -> list[Fix]:
    """Highest impact x ease first: impact is the score points the fix is worth, ease discounts work
    that takes longer (easy 1.0, medium 0.6, hard 0.35)."""
    for f in fixes:
        f.priority = round(f.impact * EASE.get(f.effort, 0.5), 2)
    return sorted(fixes, key=lambda f: (-f.priority, -f.impact, f.id))


def faq_suggestions_text(profile: str, lang: str) -> str:
    head = t(lang, "שאלות שכדאי לענות עליהן בעמוד שאלות נפוצות (2-3 משפטים לכל תשובה):",
             "Questions worth answering on an FAQ page (2-3 sentences each):")
    return head + "\n" + "\n".join(f"- {q}" for q in suggested_questions(profile, lang)) + "\n"
