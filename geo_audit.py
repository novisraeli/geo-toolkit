#!/usr/bin/env python3
"""
GEO Site Auditor - proof of concept
===================================
Checks how easy it is for AI assistants (ChatGPT, Claude, Gemini, Perplexity,
Google AI Overviews, Copilot) to find, read and recommend a small business
website, then explains what to fix in plain language.

This version checks the WEBSITE only. It does not yet ask AI assistants what
they say about the business (that's the next component: the visibility checker).

Setup:
    pip install requests beautifulsoup4

Usage:
    python geo_audit.py https://your-business.com
    python geo_audit.py https://your-business.com --max-pages 8 --html report.html --json report.json

Notes:
    - Text heuristics (addresses, hours, prices, services, reviews) understand English and Hebrew.
    - AI crawler names change over time; review SEARCH_CRAWLERS / TRAINING_CRAWLERS.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from urllib import robotparser
from urllib.parse import unquote, urldefrag, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

USER_AGENT = "Mozilla/5.0 (compatible; GEO-Audit-POC/0.1)"
TIMEOUT = 15

# Crawlers that decide whether AI tools can read and cite the site right now.
SEARCH_CRAWLERS = {
    "Googlebot": "Google Search and AI Overviews",
    "Bingbot": "Bing and Microsoft Copilot",
    "OAI-SearchBot": "ChatGPT search",
    "ChatGPT-User": "ChatGPT opening a link for a user",
    "Claude-SearchBot": "Claude search",
    "Claude-User": "Claude opening a link for a user",
    "PerplexityBot": "Perplexity",
}
# Crawlers that collect AI training data. Blocking them is a business choice,
# so they're reported but not scored.
TRAINING_CRAWLERS = {
    "GPTBot": "OpenAI model training",
    "ClaudeBot": "Anthropic model training",
    "Google-Extended": "Google Gemini (training)",
    "Applebot-Extended": "Apple Intelligence (training)",
    "CCBot": "Common Crawl, used by many AI models",
}

LOCAL_BUSINESS_TYPES = {
    "LocalBusiness", "Store", "ProfessionalService", "HomeAndConstructionBusiness",
    "FoodEstablishment", "Restaurant", "CafeOrCoffeeShop", "Bakery", "BarOrPub",
    "AutoRepair", "AutomotiveBusiness", "BeautySalon", "HairSalon", "NailSalon", "DaySpa",
    "HealthAndBeautyBusiness", "Dentist", "MedicalBusiness", "Optician", "Pharmacy",
    "LegalService", "Attorney", "AccountingService", "FinancialService", "InsuranceAgency",
    "RealEstateAgent", "LodgingBusiness", "Hotel", "ExerciseGym", "SportsActivityLocation",
    "ChildCare", "DryCleaningOrLaundry", "Electrician", "Plumber", "HVACBusiness",
    "Locksmith", "MovingCompany", "RoofingContractor", "GeneralContractor", "HousePainter",
    "Florist", "PetStore", "TravelAgency", "EntertainmentBusiness", "SelfStorage",
}

# Link text / URL words that point to the pages AI assistants find most useful.
PRIORITY_WORDS = ["contact", "about", "service", "pricing", "price", "faq", "question",
                  "hours", "location", "visit", "review", "testimonial", "product", "menu",
                  # Hebrew
                  "קשר", "אודות", "שירות", "מחיר", "שאלות", "שעות", "מיקום", "הגעה",
                  "המלצות", "ביקורות", "מוצרים", "קטלוג", "תפריט"]

PHONE_RE = re.compile(r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?|\d{2,4}[\s.-])\d{3,4}[\s.-]?\d{3,4}(?!\d)")
STREET_RE = re.compile(
    r"\b\d{1,5}\s+(?:[A-Za-z0-9.'-]+\s){0,4}(?:street|st|avenue|ave|road|rd|boulevard|blvd|lane|ln|"
    r"drive|dr|way|court|ct|place|pl|square|sq|highway|hwy|parkway|pkwy)\b"
    # Hebrew: street, boulevard, road + number; or a kibbutz / moshav / industrial zone
    r"|(?:רחוב|רח['׳]|שדרות|שד['׳]|דרך)\s+[\u0590-\u05FF\"'׳״ ]{2,30}?\s?\d{1,4}"
    r"|(?:קיבוץ|מושב|אזור התעשייה|א\.ת\.?|פארק תעשיות)\s+[\u0590-\u05FF]{2,}", re.I)
HOURS_RE = re.compile(
    r"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b[^.\n]{0,60}?\b\d{1,2}(?::\d{2})?\s?(?:am|pm|a\.m\.|p\.m\.)"
    r"|\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b[^.\n]{0,60}?\b\d{1,2}:\d{2}"
    r"|\bopen 24 hours\b|\b24/7\b"
    # Hebrew: day names or day letters (א'-ה') near a time, or "שעות פעילות/פתיחה" near a time
    r"|(?:ראשון|שני|שלישי|רביעי|חמישי|שישי|שבת|[א-ו]['׳])[^.\n]{0,60}?\d{1,2}:\d{2}"
    r"|שעות (?:פעילות|פתיחה|קבלת קהל)[^.\n]{0,80}?\d{1,2}:\d{2}", re.I)
PRICE_RE = re.compile(r"[$€£₪¥]\s?\d[\d,]*(?:\.\d{1,2})?|\d[\d,]*(?:\.\d{1,2})?\s?(?:[€£₪]|(?:USD|EUR|GBP|ILS|NIS)\b"
                      r"|ש[\"״]ח|שקל(?:ים)?)")
SERVICE_RE = re.compile(r"\b(?:services?|what we do|our work|products|pricing|prices|price list|menu|treatments)\b"
                        r"|שירותים|מוצרים|קטלוג|מחירון|תפריט|טיפולים", re.I)
REVIEW_RE = re.compile(r"\b(?:reviews?|testimonials?|rated \d|\d(?:\.\d)? stars?)\b|★"
                       r"|המלצות|ביקורות|חוות דעת|ממליצים", re.I)
MAPS_RE = re.compile(r"google\.[a-z.]+/maps|maps\.app\.goo\.gl|goo\.gl/maps|waze\.com|maps\.apple\.com", re.I)


# --------------------------------------------------------------------------- data

@dataclass
class Page:
    url: str
    status: int
    headers: dict
    soup: BeautifulSoup
    text: str
    elapsed: float


@dataclass
class Check:
    id: str
    title: str            # plain-language name of the thing being checked
    status: str           # "pass" | "warn" | "fail" | "info"
    weight: int           # importance for the score; 0 = informational only
    found: str            # what we actually saw
    why: str = ""         # why it matters to AI assistants
    fix: str = ""         # what the owner should do
    snippet: str = ""     # optional ready-to-paste fix


@dataclass
class AuditResult:
    url: str
    domain: str
    scanned_at: str
    pages: list = field(default_factory=list)
    crawlers: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    score: int = 0


# ------------------------------------------------------------------------ fetching

def fetch_page(session: requests.Session, url: str) -> tuple[Page | None, str | None]:
    start = time.time()
    try:
        r = session.get(url, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException as exc:
        return None, f"{type(exc).__name__}: {exc}"
    ctype = r.headers.get("Content-Type", "")
    if "html" not in ctype.lower():
        return None, f"not an HTML page ({ctype or 'unknown type'})"
    # Parse raw bytes so BeautifulSoup reads the page's own <meta charset> (servers often omit it).
    raw = r.content if "charset" not in ctype.lower() else r.text
    soup = BeautifulSoup(raw, "html.parser")
    text_soup = BeautifulSoup(raw, "html.parser")
    for tag in text_soup(["script", "style", "noscript", "template", "svg", "iframe"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", text_soup.get_text(" ", strip=True))
    return Page(r.url, r.status_code, dict(r.headers), soup, text, time.time() - start), None


def get_text_file(session: requests.Session, url: str) -> tuple[int | None, str]:
    """Fetch robots.txt / sitemap / llms.txt. Returns (status, body) and ignores HTML 'soft 404s'."""
    try:
        r = session.get(url, timeout=TIMEOUT)
    except requests.RequestException:
        return None, ""
    if r.status_code != 200 or "text/html" in r.headers.get("Content-Type", "").lower():
        return r.status_code, ""
    return r.status_code, r.text


def same_site(a: str, b: str) -> bool:
    host = lambda u: urlparse(u).netloc.lower().removeprefix("www.")
    return host(a) == host(b)


def pick_internal_links(page: Page, limit: int) -> list[str]:
    scored: dict[str, int] = {}
    for a in page.soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urldefrag(urljoin(page.url, href))[0]
        if not url.startswith(("http://", "https://")) or not same_site(url, page.url):
            continue
        if re.search(r"\.(pdf|jpe?g|png|gif|webp|svg|zip|docx?|xlsx?)$", urlparse(url).path, re.I):
            continue
        label = (a.get_text(" ", strip=True) + " " + unquote(urlparse(url).path)).lower()
        score = sum(1 for w in PRIORITY_WORDS if w in label)
        if score and url.rstrip("/") != page.url.rstrip("/"):
            scored[url] = max(scored.get(url, 0), score)
    return [u for u, _ in sorted(scored.items(), key=lambda kv: -kv[1])][:limit]


# ------------------------------------------------------------------ structured data

def flatten_schema(data) -> list[dict]:
    out = []
    if isinstance(data, list):
        for d in data:
            out.extend(flatten_schema(d))
    elif isinstance(data, dict):
        if "@type" in data:
            out.append(data)
        for v in data.values():
            if isinstance(v, (dict, list)):
                out.extend(flatten_schema(v))
    return out


def schema_types(item: dict) -> list[str]:
    t = item.get("@type", [])
    return [x.split("/")[-1] for x in ([t] if isinstance(t, str) else t) if isinstance(x, str)]


def is_local_business(t: str) -> bool:
    return t in LOCAL_BUSINESS_TYPES or t.endswith(("Store", "Business", "Service", "Shop", "Contractor"))


def collect_schema(pages: list[Page]) -> tuple[list[dict], set[str], int]:
    items, types, invalid = [], set(), 0
    for p in pages:
        for tag in p.soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
            raw = (tag.string or tag.get_text() or "").strip()
            if not raw:
                continue
            try:
                found = flatten_schema(json.loads(raw))
            except json.JSONDecodeError:
                invalid += 1
                continue
            items.extend(found)
            for it in found:
                types.update(schema_types(it))
        for el in p.soup.find_all(attrs={"itemtype": True}):  # microdata
            types.update(x.rstrip("/").split("/")[-1] for x in str(el["itemtype"]).split())
    return items, types, invalid


def guess_business_name(home: Page) -> str:
    og = home.soup.find("meta", property="og:site_name")
    if og and og.get("content"):
        return og["content"].strip()
    title = home.soup.title.get_text(strip=True) if home.soup.title else ""
    return re.split(r"\s+[|\-–—:]\s+", title)[0] if title else ""


# ------------------------------------------------------------------------- checks

def run_checks(session, home: Page, pages: list[Page], base: str, result: AuditResult) -> list[Check]:
    checks: list[Check] = []
    all_text = " ".join(p.text for p in pages)
    items, types, invalid_schema = collect_schema(pages)
    biz_items = [it for it in items if any(is_local_business(t) for t in schema_types(it))]

    # 1. Can AI search crawlers get in?
    status, robots_txt = get_text_file(session, urljoin(base, "/robots.txt"))
    rp = robotparser.RobotFileParser()
    rp.parse(robots_txt.splitlines())
    blocked_search = []
    for bot, purpose in {**SEARCH_CRAWLERS, **TRAINING_CRAWLERS}.items():
        allowed = rp.can_fetch(bot, home.url)
        kind = "search" if bot in SEARCH_CRAWLERS else "training"
        result.crawlers.append({"bot": bot, "purpose": purpose, "kind": kind, "allowed": allowed})
        if kind == "search" and not allowed:
            blocked_search.append(bot)
    meta_robots = home.soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    noindex = "noindex" in ((meta_robots.get("content", "") if meta_robots else "")
                            + home.headers.get("X-Robots-Tag", "")).lower()
    if noindex:
        checks.append(Check("crawlers", "AI and search tools are allowed to read your site", "fail", 10,
            "Your homepage has a 'noindex' tag, which tells search engines not to list it.",
            "If search engines can't list your site, AI assistants that rely on them won't find you either.",
            "Remove the 'noindex' setting. In most website builders it's an option like "
            "'Hide this page from search engines'."))
    elif blocked_search:
        bad = "Googlebot" in blocked_search or len(blocked_search) >= 3
        checks.append(Check("crawlers", "AI and search tools are allowed to read your site",
            "fail" if bad else "warn", 10,
            f"Your robots.txt file blocks: {', '.join(blocked_search)}.",
            "Blocked tools can't read your pages, so they can't recommend or link to you.",
            "Edit robots.txt so these crawlers are allowed. Ask whoever manages your site; "
            "it's usually a one-line change per crawler."))
    else:
        checks.append(Check("crawlers", "AI and search tools are allowed to read your site", "pass", 10,
            "robots.txt allows the main AI search crawlers." if robots_txt else
            "No robots.txt restrictions found, so crawlers are allowed."))

    blocked_training = [c["bot"] for c in result.crawlers if c["kind"] == "training" and not c["allowed"]]
    checks.append(Check("training", "AI training crawlers", "info", 0,
        f"Blocked: {', '.join(blocked_training)}." if blocked_training else "All AI training crawlers are allowed.",
        fix="This is a business choice. Blocking training crawlers doesn't stop AI search tools from citing you."))

    # 2. Is the content readable without running JavaScript?
    words = len(home.text.split())
    scripts = len(home.soup.find_all("script"))
    if words >= 150:
        checks.append(Check("content", "Your homepage text is readable by AI tools", "pass", 9,
            f"{words} words of readable text on the homepage."))
    else:
        checks.append(Check("content", "Your homepage text is readable by AI tools",
            "warn" if words >= 60 else "fail", 9,
            f"Only {words} words of readable text on the homepage ({scripts} scripts on the page).",
            "Many AI crawlers don't run JavaScript. If your text only appears after scripts run, "
            "or there's very little of it, AI tools have almost nothing to work with.",
            "Add a few clear paragraphs to the homepage: what you do, who you serve, and where you are. "
            "If your site builder loads text with JavaScript, ask your developer about server-side rendering."))

    # 3. Business details in machine-readable form (schema.org)
    needed = {"name": "name", "address": "address", "telephone": "phone",
              "openingHours|openingHoursSpecification": "opening hours"}
    snippet = build_schema_snippet(home, pages, biz_items)
    invalid_note = f" {invalid_schema} block(s) of structured data have errors." if invalid_schema else ""
    if biz_items:
        merged = {k: v for it in biz_items for k, v in it.items()}
        missing = [label for keys, label in needed.items() if not any(merged.get(k) for k in keys.split("|"))]
        types_found = sorted({t for it in biz_items for t in schema_types(it)})
        checks.append(Check("schema", "Your business details are labeled for machines",
            "warn" if (missing or invalid_schema) else "pass", 8,
            f"Found {', '.join(types_found)} data." + (f" Missing: {', '.join(missing)}." if missing else "") + invalid_note,
            "Labeled data lets AI tools read your name, address, phone and hours without guessing.",
            ("Fill in the missing fields in your business data. A starter snippet is included in the HTML report."
             if missing else "Fix the errors in your structured data. Google's Rich Results Test shows what's wrong."),
            snippet if missing else ""))
    else:
        generic = "Organization" in types
        checks.append(Check("schema", "Your business details are labeled for machines", "warn" if generic else "fail", 8,
            ("Only generic 'Organization' data found, not local business data." if generic
             else "No business data found (schema.org LocalBusiness).") + invalid_note,
            "Labeled data lets AI tools read your name, address, phone and hours without guessing.",
            "Add local business data to your homepage (a starter snippet is in the HTML report). WordPress SEO plugins, "
            "Wix and Squarespace also have settings for local business info.", snippet))

    # 4. Phone number
    tel_links = {a["href"] for p in pages for a in p.soup.select('a[href^="tel:"]')}
    phone_text = PHONE_RE.search(all_text)
    if tel_links or any(it.get("telephone") for it in biz_items):
        checks.append(Check("phone", "Your phone number is easy to find", "pass", 7,
            "Phone number found" + (" as a tap-to-call link." if tel_links else " in your business data.")))
    elif phone_text:
        checks.append(Check("phone", "Your phone number is easy to find", "pass", 7,
            f"Phone number found in the text ({phone_text.group().strip()})."))
    else:
        checks.append(Check("phone", "Your phone number is easy to find", "fail", 7,
            "No phone number found on the pages we scanned.",
            "AI assistants often answer 'how do I contact them?' People also trust businesses they can call.",
            "Put your phone number in the header or footer of every page, as a tap-to-call link."))

    # 5. Address
    has_address = (any(isinstance(it.get("address"), (dict, str)) and it.get("address") for it in biz_items)
                   or any(p.soup.find("address") for p in pages)
                   or any(MAPS_RE.search(str(p.soup)) for p in pages)
                   or STREET_RE.search(all_text))
    checks.append(Check("address", "Your address and service area are clear", "pass" if has_address else "warn", 7,
        "Address or map link found." if has_address else "We couldn't detect a street address or map link.",
        "Questions like 'print shop near me' are about location. AI tools need to know where you are.",
        "Show your full address on the contact page and footer, and embed a map. "
        "If you serve customers at their location, list the towns or areas you cover."))

    # 6. Opening hours
    has_hours = any(it.get("openingHours") or it.get("openingHoursSpecification") for it in biz_items) or HOURS_RE.search(all_text)
    checks.append(Check("hours", "Your opening hours are listed", "pass" if has_hours else "fail", 7,
        "Opening hours found." if has_hours else "No opening hours found on the pages we scanned.",
        "'Is it open now?' and 'open on Saturday?' are common questions AI tools try to answer.",
        "List your hours for each day on the contact page or footer, e.g. 'Mon-Fri 9:00-18:00, Sat 10:00-14:00'. "
        "Keep them identical to your Google Business Profile."))

    # 7. Services
    service_pages = [p.url for p in pages if SERVICE_RE.search(unquote(urlparse(p.url).path).replace("-", " "))]
    service_headings = [h.get_text(" ", strip=True) for p in pages for h in p.soup.find_all(["h1", "h2", "h3"])
                        if SERVICE_RE.search(h.get_text(" ", strip=True))]
    if service_pages or service_headings:
        checks.append(Check("services", "Your services are spelled out", "pass", 6,
            f"Services described on {len(service_pages)} page(s)." if service_pages else "Services or products section found."))
    else:
        checks.append(Check("services", "Your services are spelled out", "fail", 6,
            "No clear services or products section found.",
            "AI tools match businesses to specific requests, like 'same-day poster printing'. "
            "If a service isn't written down, you won't be matched to it.",
            "Create a services page listing each service in plain words, with a sentence or two on each."))

    # 8. Prices
    prices = PRICE_RE.findall(all_text)
    checks.append(Check("prices", "Prices or price ranges are shown", "pass" if len(prices) >= 3 else "warn", 4,
        f"{len(prices)} price(s) found." if prices else "No prices found.",
        "People often ask AI tools 'how much does it cost to...'. Businesses with visible prices "
        "are easier to recommend for those questions.",
        "Add starting prices or ranges for your main services, e.g. 'B&W copies from $0.10 per page'."))

    # 9. FAQ / question-style content
    questions = {el.get_text(" ", strip=True) for p in pages
                 for el in p.soup.find_all(["h2", "h3", "h4", "h5", "summary", "dt", "button", "strong"])
                 if el.get_text(strip=True).endswith("?")}
    if "FAQPage" in types or len(questions) >= 3:
        checks.append(Check("faq", "You answer common customer questions", "pass", 6,
            f"{len(questions)} question-style headings found" + (" plus FAQ data." if "FAQPage" in types else ".")))
    else:
        checks.append(Check("faq", "You answer common customer questions", "warn" if questions else "fail", 6,
            f"Only {len(questions)} question-style heading(s) found." if questions else "No FAQ or question-style content found.",
            "AI assistants answer questions. Pages written as clear questions and answers are the easiest for them to quote.",
            "Add an FAQ page with 5-10 real questions customers ask, each answered in 2-3 sentences. "
            "For example: 'Can I print from my phone?', 'How fast can you print 100 flyers?'"))

    # 10. Reviews
    has_review_data = any(it.get("aggregateRating") or it.get("review") for it in items) or {"Review", "AggregateRating"} & types
    has_review_text = REVIEW_RE.search(all_text)
    checks.append(Check("reviews", "Customer reviews are visible", "pass" if (has_review_data or has_review_text) else "warn", 5,
        "Review data found." if has_review_data else ("Reviews or testimonials mentioned on the site." if has_review_text
                                                      else "No reviews or testimonials found on the site."),
        "AI tools lean on what customers say when deciding who to recommend.",
        "Ask happy customers for Google reviews, and show a few short testimonials on your homepage."))

    # 11. Title and description
    title = home.soup.title.get_text(strip=True) if home.soup.title else ""
    desc_tag = home.soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    desc = (desc_tag.get("content") or "").strip() if desc_tag else ""
    if title and desc and len(desc) >= 50:
        checks.append(Check("meta", "Your page title and summary describe the business", "pass", 5,
            f"Title: “{title[:70]}”"))
    else:
        missing = [n for n, v in (("page title", title), ("summary (meta description)", len(desc) >= 50)) if not v]
        checks.append(Check("meta", "Your page title and summary describe the business", "warn", 5,
            f"Missing or too short: {', '.join(missing)}.",
            "The title and summary are often the first thing a search or AI tool reads about a page.",
            f"Use a title like '{guess_business_name(home) or 'Your Business'} | What you do in Your Town', "
            "and a one- or two-sentence summary of what you offer and where."))

    # 12. Heading structure
    h1, h2 = len(home.soup.find_all("h1")), len(home.soup.find_all("h2"))
    ok = h1 == 1 and h2 >= 2
    checks.append(Check("headings", "Your homepage is organized with headings", "pass" if ok else "warn", 3,
        f"{h1} main heading(s) and {h2} section heading(s) on the homepage.",
        "Headings help AI tools understand what each part of the page is about.",
        "Use one main heading saying what you do and where, then a heading for each section (services, prices, location)."))

    # 13. HTTPS
    https = urlparse(home.url).scheme == "https"
    checks.append(Check("https", "Your site is secure (HTTPS)", "pass" if https else "fail", 4,
        "The site loads over HTTPS." if https else "The site loads over plain HTTP.",
        "Search engines and AI tools prefer secure sites, and browsers warn visitors about insecure ones.",
        "Turn on HTTPS (an SSL certificate). Most hosts and website builders offer it free."))

    # 14. Sitemap
    sitemaps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots_txt)
    if not sitemaps:
        for path in ("/sitemap.xml", "/sitemap_index.xml"):
            if get_text_file(session, urljoin(base, path))[1].lstrip().startswith("<"):
                sitemaps.append(urljoin(base, path))
                break
    checks.append(Check("sitemap", "Search tools can find all your pages", "pass" if sitemaps else "warn", 3,
        f"Sitemap found: {sitemaps[0]}" if sitemaps else "No sitemap found.",
        "A sitemap lists every page so crawlers don't miss any.",
        "Turn on the sitemap feature in your website builder or SEO plugin, and add it to Google Search Console."))

    # 15. Mobile-friendly
    viewport = home.soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)})
    checks.append(Check("mobile", "Your site works on phones", "pass" if viewport else "warn", 2,
        "Mobile viewport setting found." if viewport else "No mobile viewport setting found.",
        "Most local searches happen on phones, and search tools favor mobile-friendly pages.",
        "Use a mobile-friendly (responsive) theme or template."))

    # 16. llms.txt (experimental, not scored)
    llms = get_text_file(session, urljoin(base, "/llms.txt"))[1]
    checks.append(Check("llms", "llms.txt file", "info", 0,
        "llms.txt found." if llms else "No llms.txt file.",
        fix="An experimental standard. There's no clear evidence yet that AI tools use it, so it's optional."))
    return checks


def build_schema_snippet(home: Page, pages: list[Page], biz_items: list[dict]) -> str:
    """A starter LocalBusiness JSON-LD block, pre-filled with whatever we detected."""
    all_text = " ".join(p.text for p in pages)
    merged = {k: v for it in biz_items for k, v in it.items()}
    tel = next((a["href"][4:] for p in pages for a in p.soup.select('a[href^="tel:"]')), None)
    phone = merged.get("telephone") or tel or (m.group().strip() if (m := PHONE_RE.search(all_text)) else None)
    street = STREET_RE.search(all_text)
    data = {
        "@context": "https://schema.org",
        "@type": "LocalBusiness  (or a more specific type, e.g. Store, ProfessionalService)",
        "name": merged.get("name") or guess_business_name(home) or "FILL IN: business name",
        "url": home.url,
        "telephone": phone or "FILL IN: phone",
        "address": merged.get("address") or {
            "@type": "PostalAddress",
            "streetAddress": street.group() if street else "FILL IN",
            "addressLocality": "FILL IN: city",
            "postalCode": "FILL IN",
            "addressCountry": "FILL IN: e.g. US",
        },
        "openingHours": merged.get("openingHours") or ["Mo-Fr 09:00-18:00  (FILL IN)", "Sa 10:00-14:00  (FILL IN)"],
        "sameAs": ["FILL IN: your Google Business Profile, Facebook, Yelp links"],
    }
    return '<script type="application/ld+json">\n' + json.dumps(data, indent=2, ensure_ascii=False) + "\n</script>"


# -------------------------------------------------------------------------- audit

def audit(url: str, max_pages: int = 6) -> AuditResult:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en"})

    home, err = fetch_page(session, url)
    if home is None:
        raise SystemExit(f"Couldn't load {url}: {err}")
    if home.status >= 400:
        raise SystemExit(f"{url} returned HTTP {home.status}")

    base = f"{urlparse(home.url).scheme}://{urlparse(home.url).netloc}"
    pages = [home]
    for link in pick_internal_links(home, max_pages - 1):
        page, _ = fetch_page(session, link)
        if page and page.status < 400 and page.url not in {p.url for p in pages}:
            pages.append(page)

    result = AuditResult(url=home.url, domain=urlparse(home.url).netloc.removeprefix("www."),
                         scanned_at=dt.datetime.now().strftime("%B %d, %Y"))
    result.pages = [{"url": p.url, "status": p.status, "seconds": round(p.elapsed, 2),
                     "words": len(p.text.split())} for p in pages]
    result.checks = run_checks(session, home, pages, base, result)
    scored = [c for c in result.checks if c.weight]
    points = {"pass": 1.0, "warn": 0.5, "fail": 0.0}
    result.score = round(100 * sum(points[c.status] * c.weight for c in scored) / sum(c.weight for c in scored))
    return result


# ------------------------------------------------------------------------- output

STATUS_WORDS = {"pass": "Found", "warn": "Partly there", "fail": "Missing", "info": "For information"}
STATUS_RANK = {"fail": 0, "warn": 1, "pass": 2}


def to_fix(result: AuditResult) -> list[Check]:
    """Non-passing checks, most important first (missing before partly there, then by weight)."""
    return sorted([c for c in result.checks if c.weight and c.status != "pass"],
                  key=lambda c: (-c.weight, STATUS_RANK[c.status]))


def print_report(result: AuditResult) -> None:
    import textwrap
    tty = sys.stdout.isatty()
    style = lambda code, s: f"\033[{code}m{s}\033[0m" if tty else s
    marks = {"pass": style("32", "✔"), "warn": style("33", "!"), "fail": style("31", "✘")}
    wrap = lambda label, s: textwrap.fill(s, 88, initial_indent=f"    {label}", subsequent_indent=" " * (4 + len(label)))
    scored = [c for c in result.checks if c.weight]
    found = sum(c.status == "pass" for c in scored)

    print(f"\nGEO audit: {result.domain}  ({len(result.pages)} pages scanned, {result.scanned_at})")
    print(style("1", f"AI assistants can clearly find {found} of {len(scored)} things they look for. "
                     f"Score: {result.score}/100\n"))
    todo = to_fix(result)
    if todo:
        print(style("1", "Fix these first"))
        for i, c in enumerate(todo, 1):
            print(f" {i:>2}. {marks[c.status]} {c.title}")
            print(wrap("Found: ", c.found))
            print(wrap("Fix:   ", c.fix))
        print()
    print(style("1", "Already working"))
    for c in scored:
        if c.status == "pass":
            print(f"  {marks['pass']} {c.title}: {c.found}")
    for c in result.checks:
        if c.status == "info":
            print(f"\n  i {c.title}: {c.found} {c.fix}")
    print()


def typo(s: str) -> str:
    """Curly apostrophes and quotes for prose shown in the HTML report."""
    s = re.sub(r"(\w)'(\w)", "\\1\u2019\\2", s)
    s = re.sub(r"'([^']+)'", "\u2018\\1\u2019", s)
    return re.sub(r'"([^"]+)"', "\u201c\\1\u201d", s)


HEBREW_RUN = re.compile(r"([\u0590-\u05FF][\u0590-\u05FF\s'׳״|.,:\-–]*[\u0590-\u05FF])")


def render_html(result: AuditResult) -> str:
    # Wrap Hebrew fragments in <bdi> so they read correctly inside English sentences.
    e = lambda s: HEBREW_RUN.sub(r"<bdi>\1</bdi>", html.escape(typo(str(s)), quote=False))
    scored = [c for c in result.checks if c.weight]
    counts = {s: sum(c.status == s for c in scored) for s in ("pass", "warn", "fail")}
    bar_order = sorted(scored, key=lambda c: (-STATUS_RANK[c.status], -c.weight))
    segments = "".join(
        f'<span class="seg {c.status}" style="flex-grow:{c.weight}" title="{e(c.title)}: {STATUS_WORDS[c.status]}"></span>'
        for c in bar_order)

    fixes = []
    for c in to_fix(result):
        snippet = (f'<details><summary>Starter code to paste</summary><p class="small">Replace every '
                   f'“FILL IN” before adding this to your homepage.</p><pre><code>{html.escape(c.snippet)}</code></pre></details>'
                   if c.snippet else "")
        fixes.append(f"""
      <li>
        <div class="fix-head"><h3>{e(c.title)}</h3><span class="tag {c.status}">{STATUS_WORDS[c.status]}</span></div>
        <p class="seen">{e(c.found)}</p>
        <p><strong>Why it matters.</strong> {e(c.why)}</p>
        <p><strong>What to do.</strong> {e(c.fix)}</p>{snippet}
      </li>""")

    working = "".join(f"<li><strong>{e(c.title)}.</strong> <span class=\"muted\">{e(c.found)}</span></li>"
                      for c in scored if c.status == "pass")
    info = "".join(f"<p><strong>{e(c.title)}.</strong> {e(c.found)} {e(c.fix)}</p>"
                   for c in result.checks if c.status == "info")
    crawler_rows = "".join(
        f"<tr><td>{e(c['bot'])}</td><td>{e(c['purpose'])}</td>"
        f"<td class=\"{'ok' if c['allowed'] else 'no'}\">{'Allowed' if c['allowed'] else 'Blocked'}</td></tr>"
        for c in result.crawlers)
    page_rows = "".join(f"<li><a href=\"{html.escape(p['url'])}\">{html.escape(p['url'])}</a> "
                        f"<span class=\"muted\">{p['words']} words</span></li>" for p in result.pages)
    found = counts["pass"]

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>AI visibility report for {html.escape(result.domain)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg: #EEF2F3; --surface: #FFFFFF; --ink: #18232E; --muted: #56636F; --line: #D3DCE1;
    --found: #1F7A5A; --partial: #B7791F; --missing: #B5432F;
    --found-soft: #E2F0EA; --partial-soft: #F7ECD9; --missing-soft: #F6E2DE; --partial-ink: #85560F;
    color-scheme: light;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0F161C; --surface: #172129; --ink: #E5ECEF; --muted: #9BA9B4; --line: #2B3843;
      --found: #52C49C; --partial: #E3AC50; --missing: #F07D66;
      --found-soft: #17332A; --partial-soft: #352A16; --missing-soft: #3A201B; --partial-ink: #E3AC50;
      color-scheme: dark;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: var(--bg); color: var(--ink);
    font: 17px/1.55 "Atkinson Hyperlegible", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    padding: env(safe-area-inset-top, 0px) 0 env(safe-area-inset-bottom, 0px); }}
  main {{ max-width: 44rem; margin: 0 auto; padding: 2.5rem 1.25rem 4rem; }}
  a {{ color: inherit; }}
  .site {{ display: flex; flex-wrap: wrap; justify-content: space-between; gap: .25rem 1rem; color: var(--muted); font-size: .95rem; }}
  h1 {{ font-size: clamp(1.75rem, 5.5vw, 2.5rem); line-height: 1.15; letter-spacing: -0.01em;
    margin: 1.25rem 0 1.75rem; max-width: 20ch; }}
  .meter {{ display: flex; gap: 4px; height: 36px; }}
  .seg {{ border-radius: 4px; min-width: 8px; }}
  .seg.pass {{ background: var(--found); }}
  .seg.warn {{ background: repeating-linear-gradient(135deg, var(--partial) 0 6px, var(--partial-soft) 6px 10px);
    box-shadow: inset 0 0 0 2px var(--partial); }}
  .seg.fail {{ background: var(--missing-soft); box-shadow: inset 0 0 0 2px var(--missing); }}
  .legend {{ display: flex; flex-wrap: wrap; gap: .5rem 1.25rem; margin-top: .9rem; font-size: .95rem; }}
  .legend span {{ display: inline-flex; align-items: center; gap: .45rem; }}
  .legend i {{ width: 14px; height: 14px; border-radius: 3px; display: inline-block; }}
  .legend .score {{ margin-left: auto; color: var(--muted); }}
  h2 {{ font-size: 1.35rem; margin: 3rem 0 .75rem; }}
  ol.fixes {{ padding-left: 1.6rem; margin: 0; }}
  ol.fixes > li {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px;
    padding: 1.1rem 1.25rem; margin-bottom: .9rem; }}
  ol.fixes > li::marker {{ font-weight: 700; color: var(--muted); }}
  .fix-head {{ display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .4rem 1rem; }}
  h3 {{ font-size: 1.08rem; margin: 0; }}
  .tag {{ font-size: .85rem; font-weight: 700; padding: .1rem .6rem; border-radius: 999px; white-space: nowrap; }}
  .tag.fail {{ background: var(--missing-soft); color: var(--missing); }}
  .tag.warn {{ background: var(--partial-soft); color: var(--partial-ink); }}
  .seen {{ color: var(--muted); margin: .35rem 0 .75rem; }}
  ol.fixes p {{ margin: .4rem 0; }}
  ul.working {{ list-style: none; padding: 0; margin: 0; }}
  ul.working li {{ padding: .55rem 0 .55rem 1.9rem; border-top: 1px solid var(--line); position: relative; }}
  ul.working li::before {{ content: "✓"; position: absolute; left: .3rem; color: var(--found); font-weight: 700; }}
  .muted, .small {{ color: var(--muted); }}
  .small {{ font-size: .9rem; }}
  details {{ margin-top: .75rem; }}
  summary {{ cursor: pointer; font-weight: 700; }}
  summary:focus-visible, a:focus-visible {{ outline: 3px solid var(--found); outline-offset: 2px; border-radius: 4px; }}
  pre {{ background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: .9rem;
    overflow-x: auto; font-size: .8rem; line-height: 1.45; }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ border-collapse: collapse; width: 100%; font-size: .93rem; margin: .5rem 0 1.25rem; }}
  th, td {{ text-align: left; padding: .45rem .6rem; border-bottom: 1px solid var(--line); }}
  td.ok {{ color: var(--found); font-weight: 700; }}
  td.no {{ color: var(--missing); font-weight: 700; }}
  .tech {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 1rem 1.25rem; margin-top: 3rem; }}
  .tech ul {{ padding-left: 1.2rem; word-break: break-all; }}
  footer {{ margin-top: 2.5rem; color: var(--muted); font-size: .92rem; }}
</style>
</head>
<body>
<main>
  <div class="site"><span>{html.escape(result.domain)}</span><span>Checked {result.scanned_at}</span></div>
  <h1>AI assistants can clearly find {found} of {len(scored)} things they look for on your website.</h1>
  <div class="meter" role="img" aria-label="{found} found, {counts['warn']} partly there, {counts['fail']} missing. Wider blocks matter more.">{segments}</div>
  <div class="legend">
    <span><i class="seg pass"></i>{counts['pass']} found</span>
    <span><i class="seg warn"></i>{counts['warn']} partly there</span>
    <span><i class="seg fail"></i>{counts['fail']} missing</span>
    <span class="score">Score {result.score} out of 100</span>
  </div>

  {'<h2>Fix these first</h2><ol class="fixes">' + ''.join(fixes) + '</ol>' if fixes else '<h2>Nothing urgent to fix</h2>'}

  <h2>Already working</h2>
  <ul class="working">{working or '<li>Nothing yet. Start with the first fix above.</li>'}</ul>

  <details class="tech">
    <summary>Technical details</summary>
    <h3 style="margin-top:1rem">AI crawler access</h3>
    <div class="table-wrap"><table>
      <thead><tr><th>Crawler</th><th>Used for</th><th>Access</th></tr></thead>
      <tbody>{crawler_rows}</tbody>
    </table></div>
    {info}
    <h3>Pages scanned</h3>
    <ul>{page_rows}</ul>
  </details>

  <footer>This report checks your website. It doesn’t yet check what AI assistants actually say about your business.</footer>
</main>
</body>
</html>
"""


# --------------------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description="Check how ready a business website is for AI assistants (GEO).")
    ap.add_argument("url", help="the business website, e.g. https://example.com")
    ap.add_argument("--max-pages", type=int, default=6, help="pages to scan, including the homepage (default 6)")
    ap.add_argument("--html", default="geo_report.html", help="where to save the HTML report ('' to skip)")
    ap.add_argument("--json", default="", help="also save the raw results as JSON")
    args = ap.parse_args()

    result = audit(args.url, args.max_pages)
    print_report(result)
    if args.html:
        with open(args.html, "w", encoding="utf-8") as f:
            f.write(render_html(result))
        print(f"HTML report saved to {args.html}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(asdict(result), f, indent=2, ensure_ascii=False)
        print(f"JSON results saved to {args.json}")


if __name__ == "__main__":
    main()
