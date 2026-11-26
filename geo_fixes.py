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
