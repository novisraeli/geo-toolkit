"""Offline tests for geo_audit.py.

Every network call goes through FakeSession, a dict-backed stand-in for requests.Session that serves
the small synthetic sites in tests/fixtures/audit/<site>/site.json:

    {"default": {...optional route for unknown URLs...},
     "routes": {"https://example.test/": {"status": 200, "headers": {...}, "file": "home.html",
                                         "bot": {...overrides when the UA simulates a crawler...}},
                "https://example.test/old": {"status": 301, "location": "https://example.test/new"},
                "https://example.test/robots.txt": {"body": "User-agent: *\\nAllow: /"},
                "https://dead.test/": {"error": "ssl" | "timeout" | "connection"}}}

Unknown URLs get a 404 HTML page unless the site has a "default" route.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urljoin

import pytest
import requests
from requests.structures import CaseInsensitiveDict
from requests.utils import requote_uri

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import geo_audit as G  # noqa: E402

SITES = ROOT / "tests" / "fixtures" / "audit"
NOW = dt.datetime(2026, 11, 22, 12, 0)


# ------------------------------------------------------------------ fake network

ERRORS = {
    "ssl": requests.exceptions.SSLError,
    "timeout": requests.exceptions.ConnectTimeout,
    "connection": requests.exceptions.ConnectionError,
}


class FakeSession:
    """requests.Session stand-in backed by a site.json route table. Records every call."""

    def __init__(self, site: str | None = None, routes: dict | None = None, bot_variants: bool = True,
                 overrides: dict | None = None):
        self.dir = SITES / site if site else None
        cfg = json.loads((self.dir / "site.json").read_text(encoding="utf-8")) if site else {}
        table = {**cfg.get("routes", {}), **(routes or {}), **(overrides or {})}
        self.routes = {requote_uri(k): v for k, v in table.items()}
        self.default = cfg.get("default")
        self.bot_variants = bot_variants
        self.calls: list[tuple[str, str]] = []

    def _route(self, url: str, ua: str) -> dict:
        route = self.routes.get(requote_uri(url))
        if route is None:
            route = self.default or {"status": 404, "body": "<html><head><title>Not found</title></head>"
                                                            "<body>Not found</body></html>"}
        if self.bot_variants and "simulating" in ua and "bot" in route:
            route = {**route, **route["bot"]}
        for bot, variant in route.get("bots", {}).items():      # per-crawler variants
            if f"simulating {bot}" in ua:
                if {"file", "bytes", "body"} & set(variant):
                    route = {k: v for k, v in route.items() if k not in ("file", "bytes", "body")}
                route = {**route, **variant}
        return route

    def _response(self, url: str, route: dict) -> requests.Response:
        r = requests.models.Response()
        r.status_code = route.get("status", 200)
        r.url = url
        headers = {"Content-Type": "text/html; charset=utf-8"}
        headers.update(route.get("headers", {}))
        if "location" in route:
            headers["Location"] = route["location"]
        r.headers = CaseInsensitiveDict(headers)
        if "file" in route:
            body = (self.dir / route["file"]).read_bytes()
        elif "bytes" in route:
            body = route["bytes"]
        else:
            body = route.get("body", "").encode("utf-8")
        r.raw = io.BytesIO(body)
        r.encoding = requests.utils.get_encoding_from_headers(r.headers)
        return r

    def get(self, url, headers=None, timeout=None, allow_redirects=True, stream=False, **kwargs):
        ua = (headers or {}).get("User-Agent", "")
        self.calls.append((url, ua))
        history = []
        for _ in range(10):
            route = self._route(url, ua)
            if "error" in route:
                raise ERRORS[route["error"]](f"fake {route['error']} error for {url}")
            resp = self._response(url, route)
            if allow_redirects and resp.status_code in (301, 302, 303, 307, 308):
                history.append(resp)
                url = urljoin(url, resp.headers["Location"])
                continue
            resp.history = history
            return resp
        raise requests.exceptions.TooManyRedirects(url)

    def urls(self) -> list[str]:
        return [u for u, _ in self.calls]


def run(site: str, url: str | None = None, **kw) -> tuple[G.AuditResult, FakeSession]:
    session = FakeSession(site, **{k: kw.pop(k) for k in ("routes", "bot_variants", "overrides") if k in kw})
    if url is None:
        url = next(iter(json.loads((SITES / site / "site.json").read_text(encoding="utf-8"))["routes"]))
    return G.audit(url, session=session, now=NOW, **kw), session


def statuses(result: G.AuditResult) -> dict[str, str]:
    return {c.id: c.status for c in result.checks}


def check(result: G.AuditResult, cid: str) -> G.Check:
    return next(c for c in result.checks if c.id == cid)


def page(html: str, url: str = "https://ex.test/", headers: dict | None = None, status: int = 200) -> G.Page:
    return G.parse_page(url, status, headers or {"Content-Type": "text/html; charset=utf-8"},
                        html.encode("utf-8"), "text/html; charset=utf-8")


# --------------------------------------------------------------- text patterns

HOURS_YES = [
    "Mon-Fri 9am-5pm", "Monday - Friday: 9:00 - 18:00", "Sat 10am-2pm", "Mon-Fri 8.30-5", "Hours: 9:00-17:00",
    "Open 24 hours", "יום ה 8.30 – 18.30", "8.30 – 18.30 :יום א", "שעות פתיחה יום א 8.30 – 19.00",
    "א'-ה' 8-17", "א׳-ה׳ 8:30-18:30", "שעות הפעילות: 9:00-18:00", "שעות פעילות: א׳-ה׳ 9:00-17:00",
    "ימים א-ה 9:00", "יום שישי 8:30 – 12.30", "ראשון-חמישי 09:00-18:00", "שני 9:00-17:00",
]
HOURS_NO = [
    "לייעוץ 24/7 072-336-0962", "We're available 24/7", "Hours: 24/7 support",
    "ניסיון של 20 שנים, הזמנות עד 14:00 נשלחות היום", "שני סוגי קלסרים במחיר מיוחד עד 12:00",
    "Satisfaction guaranteed, order by 10:00", "Wedding packages from 9am", "monthly plans from 10 amazing",
    "ג'ינס חדשים, מבצע עד 23:59", "משלוח תוך 3-5 ימי עסקים", "Since 2019-2020", "open 3-5 days a week",
    "שני סוגים 10-20 ש\"ח", "שעות פתיחה: לשעות העדכניות בדקו את פרטי הסניף במפות", "חלה לבנה ₪16.00 שבת שלום",
]


@pytest.mark.parametrize("text", HOURS_YES)
def test_hours_found(text):
    assert G.find_hours(text), text


@pytest.mark.parametrize("text", HOURS_NO)
def test_hours_not_found(text):
    assert G.find_hours(text) is None, G.find_hours(text)


PRICES_YES = [
    ("מ250 שח ועד ל7,500 שח", 2), ("250 ש''ח", 1), ('250 ש"ח', 1), ("250 ש״ח", 1), ("מ-50 ש'ח", 1),
    ("₪250", 1), ("250 שקלים", 1), ("החל מ-99 ₪", 1), ("100 nis", 1), ("100 NIS", 1), ("$19.99", 1),
    ("€5 and 5 EUR", 1), ("₪16.00 ₪16 ₪17.00", 2),
]
PRICES_NO = ["$25 OFF PLUMBING REPAIR", "50 ₪ הנחה לחברי מועדון", "20% off everything", "שחור 100", "100 שחורים",
             "קופון 30 ₪"]


@pytest.mark.parametrize("text,n", PRICES_YES)
def test_prices_found(text, n):
    assert len(G.find_prices(text)) == n, G.find_prices(text)


@pytest.mark.parametrize("text", PRICES_NO)
def test_prices_not_found(text):
    assert G.find_prices(text) == []


def test_price_range():
    assert G.has_price_range("מ250 שח ועד ל7,500 שח")
    assert G.has_price_range("Repairs $80-$150")
    assert not G.has_price_range("₪250 and ₪300")


PHONES_YES = [
    "0541234567", "054-1234567", "054-123-4567", "054-123-45-67", "03-1234567", "(04) 123-4567",
    "072-336-0962", "+972-54-123-4567", "+972 4 123 4567", "00972-3-1234567", "*2700 שירות לקוחות",
    "שירות לקוחות 2700*", "1-700-70-70-70", "1-800-123-456", "(555) 201-3344", "+1 555-201-3344",
    "+44 20 7946 0958",
]
PHONES_NO = [
    "since 2019 2020 2021 awards", "גדלים 100 200 300 מ\"מ", "05 10 15 20 25", "כמות 100 500 1000 יחידות",
    "Since 1998 1200 1500", "מק\"ט 0123456789", "Order #12345678", "Batch sizes 100 200 500 1000 pieces",
]


@pytest.mark.parametrize("text", PHONES_YES)
def test_phone_found(text):
    assert G.find_phones(text), text


@pytest.mark.parametrize("text", PHONES_NO)
def test_phone_not_found(text):
    assert G.find_phones(text) == [], G.find_phones(text)


@pytest.mark.parametrize("href", ["https://wa.me/972501234567", "https://api.whatsapp.com/send?phone=972501234567",
                                  "whatsapp://send?phone=972501234567"])
def test_whatsapp_links(href):
    assert G.WHATSAPP_RE.search(href)


ADDRESS_YES = [
    "הרצל 15, תל אביב", "כתובת: ההגנה 2, עכו", "ירמיהו 43, ירושלים", "רח׳ היצירה 5, רעננה", "רחוב הרצל 12",
    "שדרות רוטשילד 1", "קיבוץ עין השלושה", "ירמיהו 43, סנטר 1, קומה ב' ירושלים",
    "דרך מנחם בגין 144, מגדל מידטאון, תל אביב", "120 Main Street, Springfield", "4100 Industrial Parkway",
    "55 Elm St.",
]
ADDRESS_NO = [
    "ניתן להזמין דרך האתר 24 שעות ביממה", "5 star rated by Dr. Cohen", "Just 10 minutes drive from the beach",
    "Office of 120 sq m", "Since 1998 we've led the way", "מושב בטיחות לילדים", 'מחיר 15, כולל מע"מ',
]


@pytest.mark.parametrize("text", ADDRESS_YES)
def test_address_found(text):
    assert G.STREET_RE.search(text), text


@pytest.mark.parametrize("text", ADDRESS_NO)
def test_address_not_found(text):
    assert G.STREET_RE.search(text) is None, G.STREET_RE.search(text).group()


@pytest.mark.parametrize("href,ok", [
    ("https://maps.google.com/?cid=123", True), ("https://www.google.com/maps/place/Example", True),
    ("https://maps.app.goo.gl/abc", True), ("https://waze.com/ul?ll=1,2", True), ("https://www.waze.com/he/live-map/x", True),
    ("https://www.google.com/maps/contrib/11223344/reviews", False), ("https://www.waze.com/", False),
])
def test_map_links(href, ok):
    assert bool(G.MAPS_RE.search(href)) is ok


SERVICES_YES = ["Our Services", "Practice Areas", "Menu", "השירותים שלנו", "השרותים שלנו", "שירותינו", "מוצרינו",
                "המוצרים שלנו", "תחומי עיסוק", "תחומי התמחות מנצחים בשבילך", "התמחות", "מחירון", "הטיפולים שלנו",
                "שירותי הדפסה", "מוצרים ושירותים"]
SERVICES_NO = ["תפריט ניווט", "Main menu", "Terms of Service", "terms of service", "service areas", "Service Areas",
               "שירות לקוחות", "Pastry", "Customer service hours", "תפריט נגישות", "דלת הזזה לשירותים",
               "שירותי לקוחות"]


@pytest.mark.parametrize("text", SERVICES_YES)
def test_services_label(text):
    assert G.is_service_label(text)


@pytest.mark.parametrize("text", SERVICES_NO)
def test_not_services_label(text):
    assert not G.is_service_label(text)


@pytest.mark.parametrize("url,ok", [
    ("https://ex.test/services/", True), ("https://ex.test/our-services", True), ("https://ex.test/menu", True),
    ("https://ex.test/practice-areas/family", True), ("https://ex.test/שירותים", True),
    ("https://ex.test/השירותים-שלנו/", True), ("https://ex.test/תחומי-עיסוק/", True), ("https://ex.test/products/x", True),
    ("https://ex.test/service-areas", False), ("https://ex.test/terms-of-service", False),
    ("https://ex.test/דלתות-פנים/דלת-הזזה-לשירותים/", False), ("https://ex.test/blog/how-to-choose-services", False),
    ("https://ex.test/main-menu", False),
])
def test_service_path(url, ok):
    assert G.is_service_path(url) is ok


REVIEW_HEADINGS_YES = ["Testimonials", "What our customers say", "Customer Reviews", "המלצות", "המלצות לקוחות",
                       "המלצות מטופלים", "לקוחות משתפים", "מה אומרים עלינו", "ביקורות"]
REVIEW_HEADINGS_NO = ["חוות דעת משפטית בדיני משפחה", "חוות דעת שנייה לפני ניתוח", "המלצות לשימוש במוצר",
                      "Our services"]


@pytest.mark.parametrize("text", REVIEW_HEADINGS_YES)
def test_review_heading(text):
    assert G.REVIEW_HEADING_RE.search(text)


@pytest.mark.parametrize("text", REVIEW_HEADINGS_NO)
def test_not_review_heading(text):
    assert not G.REVIEW_HEADING_RE.search(text)


@pytest.mark.parametrize("text,ok", [
    ("4.9 מבוסס על 40 ביקורות", True), ("Rated 4.8 out of 5", True), ("based on 120 reviews", True), ("★★★★★", True),
    ("please review our Privacy Policy", False), ("We review every order", False), ("0 reviews", False),
    ("חוות דעת משפטית", False), ("המלצות לשימוש במוצר", False),
])
def test_review_text(text, ok):
    assert bool(G.REVIEW_TEXT_RE.search(text)) is ok


@pytest.mark.parametrize("text,ok", [
    ("האם אתם מקבלים ילדים?", True), ("How long does delivery take?", True),
    ("רוצים להתעדכן בקטלוג שלנו?", False), ("Want to subscribe to our newsletter?", False),
    ("Questions?", False), ("Have questions?", False), ("יש לכם שאלות?", False), ("זקוקים להכוונה?", False),
    ("Welcome", False),
])
def test_question_text(text, ok):
    assert G._is_question_text(text) is ok


# ------------------------------------------------------------------ robots.txt

def allowed(robots: str, bot: str, path: str = "/") -> bool:
    groups, _ = G.parse_robots(robots)
    return G.robots_allows(G.robots_rules_for(groups, bot), path)


@pytest.mark.parametrize("robots,bot,path,ok", [
    ("User-agent: *\nDisallow: /*\n", "Googlebot", "/", False),
    ("User-agent: *\nDisallow: *\n", "Googlebot", "/", False),
    ("User-agent: *\nDisallow: /\nAllow: /$\n", "GPTBot", "/", True),
    ("User-agent: *\nDisallow: /\nAllow: /$\n", "GPTBot", "/about", False),
    ("User-agent: *\nDisallow: /*.pdf$\n", "Googlebot", "/file.pdf", False),
    ("User-agent: *\nDisallow: /*.pdf$\n", "Googlebot", "/file.pdf?x=1", True),
    ("User-agent: *\nDisallow: /shop/\nAllow: /shop/catalog\n", "Googlebot", "/shop/catalog/a", True),
    ("User-agent: *\nDisallow: /shop/\nAllow: /shop/catalog\n", "Googlebot", "/shop/cart", False),
    ("User-agent: *\nDisallow: /page\nAllow: /page\n", "Googlebot", "/page", True),            # tie -> allow
    ("User-agent: *\nDisallow: /wp-admin/\nAllow: /wp-admin/admin-ajax.php\n", "Googlebot", "/", True),
    ("User-agent: *\nDisallow:\n", "Googlebot", "/", True),                                      # empty = allow
    ("", "Googlebot", "/", True),
    ("﻿User-agent: *\nDisallow: /\n", "Googlebot", "/", False),                              # BOM
    ("User-agent: *\r\nDisallow: /\r\n", "Googlebot", "/", False),                                # CRLF
    ("User-agent: *  # everyone\nDisallow: /private # comment\n", "Googlebot", "/private/x", False),
    ("Disallow: /\nUser-agent: *\nAllow: /\n", "Googlebot", "/", True),                           # rule before any UA
    ("User-agent: *\nDisallow: /%D7%A6%D7%95%D7%A8\n", "Googlebot", "/צור", False),              # encoded vs raw
    ("User-agent: *\nDisallow: /צור\n", "Googlebot", "/%D7%A6%D7%95%D7%A8-%D7%A7%D7%A9%D7%A8", False),
])
def test_robots_matching(robots, bot, path, ok):
    assert allowed(robots, bot, path) is ok


@pytest.mark.parametrize("robots,bot,ok", [
    ("User-agent: Applebot\nDisallow: /\n\nUser-agent: *\nAllow: /\n", "Applebot-Extended", True),
    ("User-agent: Applebot-Extended\nDisallow: /\n\nUser-agent: *\nAllow: /\n", "Applebot", True),
    ("User-agent: Applebot-Extended\nDisallow: /\n", "Applebot-Extended", False),
    ("User-agent: Google\nDisallow: /\n\nUser-agent: *\nAllow: /\n", "Googlebot", True),
    ("user-agent:  claude-searchbot\ndisallow: /\n", "Claude-SearchBot", False),
    ("User-agent: Googlebot/2.1\nDisallow: /\n", "Googlebot", False),
    ("User-agent: GPTBot\nUser-agent: OAI-SearchBot\nDisallow: /*\n\nUser-agent: *\nAllow: /\n", "OAI-SearchBot", False),
    ("User-agent: GPTBot\nUser-agent: OAI-SearchBot\nDisallow: /*\n\nUser-agent: *\nAllow: /\n", "ChatGPT-User", True),
    # a specific group replaces '*' entirely, even if it allows less specifically
    ("User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /\n", "Googlebot", True),
    ("User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /\n", "Bingbot", False),
    # two groups for the same bot are merged
    ("User-agent: CCBot\nDisallow: /a\n\nUser-agent: CCBot\nDisallow: /\n", "CCBot", False),
])
def test_robots_user_agent_matching(robots, bot, ok):
    assert allowed(robots, bot) is ok


def test_robots_sitemaps_parsed():
    _, sitemaps = G.parse_robots("User-agent: *\nAllow: /\nSitemap: https://ex.test/a.xml\nsitemap:https://ex.test/b.xml")
    assert sitemaps == ["https://ex.test/a.xml", "https://ex.test/b.xml"]


@pytest.mark.parametrize("status,error,state", [
    (200, "", "ok"), (404, "", "missing"), (403, "", "missing"), (500, "", "server_error"), (503, "", "server_error"),
    (None, "timeout", "unknown"),
])
def test_robots_state(status, error, state):
    assert G.robots_state(G.TextFile("https://ex.test/robots.txt", status=status, error=error)) == state


def _robots_run(route: dict) -> G.AuditResult:
    return run("hebrew_clinic", overrides={"https://www.clinic.test/robots.txt": route})[0]


def test_robots_5xx_is_full_disallow():
    r = _robots_run({"status": 503, "headers": {"Content-Type": "text/plain"}, "body": "busy"})
    c = check(r, "crawlers")
    assert c.status == "fail" and "server error" in c.found
    assert all(x["allowed"] is False for x in r.crawlers)


def test_robots_timeout_is_unknown_not_allowed():
    r = _robots_run({"error": "timeout"})
    assert check(r, "crawlers").status == "unknown"
    assert all(x["allowed"] is None for x in r.crawlers)


def test_robots_served_as_html_is_still_read():
    r = _robots_run({"headers": {"Content-Type": "text/html"}, "body": "User-agent: *\nDisallow: /\n"})
    assert check(r, "crawlers").status == "fail"


def test_robots_with_bom_is_read():
    r = _robots_run({"headers": {"Content-Type": "text/plain"}, "body": "﻿User-agent: *\nDisallow: /\n"})
    assert check(r, "crawlers").status == "fail"


def test_robots_html_soft_404_means_no_rules():
    r = _robots_run({"headers": {"Content-Type": "text/html"}, "body": "<html><body>Page not found</body></html>"})
    assert check(r, "crawlers").status == "pass"


def test_robots_homepage_only_allowed_is_a_warning():
    r = _robots_run({"headers": {"Content-Type": "text/plain"}, "body": "User-agent: *\nDisallow: /\nAllow: /$\n"})
    c = check(r, "crawlers")
    assert c.status == "warn" and "some of your key pages" in c.found


# ------------------------------------------------------------------- noindex

@pytest.mark.parametrize("html,headers,hit", [
    ('<meta name="robots" content="noindex">', {}, True),
    ('<meta name="robots" content="none">', {}, True),
    ('<meta name="googlebot" content="noindex, nofollow">', {}, True),
    ('<meta name="ROBOTS" content="NOINDEX">', {}, True),
    ('<meta name="robots" content="index, follow">', {}, False),
    ('<meta name="description" content="noindex">', {}, False),
    ("", {"x-robots-tag": "noindex"}, True),
    ("", {"X-Robots-Tag": "googlebot: noindex"}, True),
    ("", {"x-robots-tag": "max-snippet:-1"}, False),
])
def test_noindex(html, headers, hit):
    p = page(f"<html><head>{html}</head><body>x</body></html>", headers=headers)
    assert bool(G.find_noindex(p)) is hit


def test_lowercase_x_robots_tag_end_to_end():
    r = run("hebrew_clinic", overrides={"https://www.clinic.test/": {
        "file": "home.html", "headers": {"Content-Type": "text/html; charset=utf-8", "x-robots-tag": "noindex"}}})[0]
    c = check(r, "crawlers")
    assert c.status == "fail" and "X-Robots-Tag" in c.found


# -------------------------------------------------------------------- schema

def schema_of(html: str) -> G.SchemaData:
    return G.collect_schema([page(f"<html><head>{html}</head><body></body></html>")])


def ld(obj_or_text) -> str:
    text = obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text, ensure_ascii=False)
    return f'<script type="application/ld+json">{text}</script>'


def test_schema_graph_and_type_list():
    sd = schema_of(ld({"@context": "https://schema.org", "@graph": [
        {"@type": ["HomeAndConstructionBusiness", "Organization"], "name": "A", "telephone": "03-1234567"},
        {"@type": "WebSite", "name": "A"}]}))
    assert {"HomeAndConstructionBusiness", "Organization", "WebSite"} <= sd.types
    assert sd.merged["telephone"] == "03-1234567"


def test_schema_array_at_top_level():
    sd = schema_of(ld([{"@type": "Dentist", "name": "A"}, {"@type": "BreadcrumbList"}]))
    assert [schema for schema in sd.biz_items if schema["name"] == "A"]


def test_schema_null_type_does_not_crash():
    sd = schema_of(ld({"@type": None, "name": "x", "brand": {"@type": None}, "author": {"@type": [None, 3]}}))
    assert sd.items == [] and sd.invalid == 0


def test_schema_prefixed_types():
    sd = schema_of(ld({"@type": "schema:LocalBusiness", "name": "A"}) + ld({"@type": "http://schema.org/Bakery"}))
    assert {"LocalBusiness", "Bakery"} <= sd.types and len(sd.biz_items) == 2


def test_schema_strict_false_and_comment_wrapper():
    sd = schema_of(ld('{"@type": "LocalBusiness", "name": "Line one\nline two"}')
                   + ld('<!--{"@type": "Store", "name": "B"}-->'))
    assert sd.invalid == 0 and {"LocalBusiness", "Store"} <= sd.types


def test_schema_invalid_block_counted():
    assert schema_of(ld('{"@type": "LocalBusiness", "name": }')).invalid == 1


def test_schema_list_address_counts():
    sd = schema_of(ld({"@type": "LocalBusiness", "name": "A", "address": [
        {"@type": "PostalAddress", "streetAddress": "הרצל 1", "addressLocality": "חיפה"}]}))
    assert G._has_address_value(sd.merged["address"])
    assert not G._has_address_value([{"@type": "PostalAddress"}])


def test_microdata_local_business():
    sd = G.collect_schema([page("""<html><body>
      <div itemscope itemtype="https://schema.org/LocalBusiness">
        <h1 itemprop="name">Example Print</h1>
        <span itemprop="telephone">04-1234567</span>
        <div itemprop="address" itemscope itemtype="https://schema.org/PostalAddress">
          <span itemprop="streetAddress">הנביאים 5</span><span itemprop="addressLocality">חיפה</span></div>
        <meta itemprop="openingHours" content="Su-Th 09:00-18:00">
      </div></body></html>""")])
    assert sd.biz_items and sd.merged["name"] == "Example Print"
    assert sd.merged["telephone"] == "04-1234567"
    assert sd.merged["address"]["streetAddress"] == "הנביאים 5"
    assert sd.merged["openingHours"] == "Su-Th 09:00-18:00"
    assert "PostalAddress" in sd.types


@pytest.mark.parametrize("t,ok", [
    ("LocalBusiness", True), ("MedicalClinic", True), ("Physician", True), ("Winery", True), ("Dentist", True),
    ("HomeAndConstructionBusiness", True), ("Bakery", True), ("Attorney", True),
    ("Service", False), ("TaxiService", False), ("FoodService", False), ("OnlineBusiness", False),
    ("OnlineStore", False), ("Organization", False), ("WebSite", False), ("BroadcastService", False),
])
def test_is_local_business(t, ok):
    assert G.is_local_business(t) is ok


# ------------------------------------------------------------- pages and links

def test_parse_page_drops_nul_and_hidden_text():
    p = page("<html><head><title>T</title><style>.a{}</style></head><body><p>a\x00b</p>"
             "<script>var hidden = 1</script><noscript>ns</noscript><!-- c --><p>visible</p></body></html>")
    assert "\x00" not in p.text and p.text == "ab visible"


def test_parse_page_uses_meta_charset_when_header_has_none():
    html = '<html><head><meta charset="windows-1255"><title>שלום</title></head><body>שעות פעילות</body></html>'
    p = G.parse_page("https://ex.test/", 200, {"Content-Type": "text/html"}, html.encode("cp1255"), "text/html")
    assert p.title == "שלום" and "שעות פעילות" in p.text


@pytest.mark.parametrize("href,expected", [
    ("/contact", "https://ex.test/contact"),
    ("contact?utm_source=x#top", "https://ex.test/contact"),
    ("http://[ex.test/contact", None),
    ("https://ex.test:99999/", None),
    ("mailto:a@b.c", None), ("tel:031234567", None), ("javascript:void(0)", None), ("#top", None),
    ("ftp://ex.test/file", None),
])
def test_clean_link(href, expected):
    assert G.clean_link("https://ex.test/", href) == expected


def test_url_key_variants_are_equal():
    keys = {G.url_key(u) for u in ["https://www.ex.test/contact", "http://ex.test/contact/", "https://EX.test/Contact",
                                   "https://ex.test/contact?utm_source=x", "https://ex.test/contact#form"]}
    assert len(keys) == 1


def test_pick_key_pages_types_exclusions_and_hebrew():
    home = page("""<html><body>
      <a href="/terms">Terms</a><a href="/privacy-policy">Privacy</a><a href="/הצהרת-נגישות">הצהרת נגישות</a>
      <a href="/cart">Cart</a><a href="/brochure.pdf">Price list</a><a href="https://other.test/contact">Contact</a>
      <a href="/a">צור קשר</a><a href="/b">אודותינו</a><a href="/c">השרותים שלנו</a><a href="/d">תחומי עיסוק</a>
      <a href="/e">סניפים</a><a href="/f">המוצרים</a><a href="/g">Blog</a></body></html>""", url="https://www.ex.test/")
    picked = G.pick_key_pages(home, 10)
    paths = [u.split("ex.test")[1] for u, _, _ in picked]
    assert set(paths) == {"/a", "/b", "/c", "/d", "/e", "/f"}
    assert paths[:2] == ["/a", "/b"]     # contact first, then about
    assert G.pick_key_pages(home, 0) == []
    assert len(G.pick_key_pages(home, 2)) == 2


def test_kosher_page_is_not_a_services_page():
    """Live: tellerbakery.co.il's 'כשרות ואלרגנים' (kashrut) link matched 'שרות' and took the services slot,
    so its products page ('כל המוצרים' -> /order) wasn't read and 'Describe each service' came out wrong."""
    assert G._link_types("כשרות ואלרגנים") == set() and G._link_types("התקשרו אלינו") == set()
    assert G._link_types("השירותים שלנו") == {"services"} and G._link_types("שרותי ניקיון") == {"services"}
    assert G._link_types("כל המוצרים") == {"products"} and G._link_types("Our Services") == {"services"}
    home = page("<html><body><a href='/contact'>יצירת קשר</a><a href='/about'>אודות</a>"
                "<a href='/kosher'>כשרות ואלרגנים</a><a href='/branches'>סניפים</a><a href='/order'>כל המוצרים</a>"
                "</body></html>", url="https://bakery.test/")
    urls = [u for u, _, _ in G.pick_key_pages(home, 4)]
    assert urls == ["https://bakery.test/contact", "https://bakery.test/about", "https://bakery.test/branches",
                    "https://bakery.test/order"]


def test_pick_key_pages_fills_from_sitemap():
    home = page('<html><body><a href="/contact">Contact</a></body></html>', url="https://ex.test/")
    picked = G.pick_key_pages(home, 3, ["https://ex.test/", "https://ex.test/blog/2020/post", "https://ex.test/faq",
                                        "https://other.test/x", "https://ex.test/terms", "https://ex.test/team"])
    assert [u for u, _, _ in picked] == ["https://ex.test/contact", "https://ex.test/faq", "https://ex.test/team"]
    assert picked[1][2] == "sitemap"


def test_http_get_skips_non_html_and_caps_size():
    s = FakeSession(routes={
        "https://ex.test/file.pdf": {"headers": {"Content-Type": "application/pdf"}, "bytes": b"%PDF-1.4" * 1000},
        "https://ex.test/big": {"body": "<p>" + "x" * 5000 + "</p>"}})
    f = G.http_get(s, "https://ex.test/file.pdf", html_only=True)
    assert f.skipped and f.body == b""
    f = G.http_get(s, "https://ex.test/big", max_bytes=1000)
    assert f.truncated and len(f.body) == 1000
    assert s.calls[0][1] == G.USER_AGENT


def test_http_get_reports_errors_instead_of_raising():
    s = FakeSession(routes={"https://ex.test/": {"error": "ssl"}, "https://t.test/": {"error": "timeout"}})
    assert G.http_get(s, "https://ex.test/").error_kind == "ssl"
    assert G.http_get(s, "https://t.test/").error_kind == "timeout"


def test_crawler_user_agent_is_honest():
    ua = G.crawler_ua("ClaudeBot")
    assert "GEO-Audit-POC" in ua and "simulating ClaudeBot" in ua
    assert not ua.startswith("Mozilla/5.0 AppleWebKit")


@pytest.mark.parametrize("html,expected", [
    ("<title>Just a moment...</title><body>Checking</body>", "bot check"),
    ("<title>Attention Required! | Cloudflare</title><body>Cloudflare Ray ID: 1</body>", "Cloudflare"),
    ("<title>Oh noes!</title><link href='/.within.website/x.css'><body>Access Denied</body>", "Anubis"),
    ("<title>Home</title><body>Please verify you are human</body>", "bot check"),
    ("<title>Home</title><body>We use reCAPTCHA on our contact form. " + "word " * 300 + "</body>", None),
    ("<title>Anubis tours</title><body>" + "Egypt anubis " * 200 + "</body>", None),
])
def test_detect_challenge(html, expected):
    assert G.detect_challenge(page(f"<html><head>{html}</html>")) == expected


@pytest.mark.parametrize("html,hit", [
    ("<title>example.com</title><body>Launching Soon</body>", True),
    ("<title>Coming Soon</title><body>x</body>", True),
    ("<title>בית</title><body>האתר בבנייה</body>", True),
    ("<title>Cafe</title><body>New winter menu coming soon! " + "coffee " * 300 + "</body>", False),
])
def test_detect_placeholder(html, hit):
    assert bool(G.detect_placeholder(page(f"<html><head>{html}</html>"))) is hit


def test_faq_pairs_need_real_answers():
    p = page("""<html><body>
      <h2>מה נאפה לכם?</h2><h3>חלות</h3><h3>לחמים</h3>
      <h2>Do you deliver?</h2><p>Yes, we deliver to the whole city every weekday morning, and on Fridays until noon too.</p>
      <form><label>What is your question?</label><textarea></textarea></form>
      <h4>Want to subscribe to our newsletter?</h4><p>Get our weekly news, recipes, discounts and new products right in your inbox now.</p>
      <div class="faq-item"><button class="accordion">Can I pay by card?</button>
        <div class="panel"><p>Yes. We accept all major cards, bank transfers and digital wallets at the counter and online.</p></div></div>
    </body></html>""")
    assert G.faq_pairs(p) == ["Do you deliver?", "Can I pay by card?"]


# ------------------------------------------------------------- scoring, output

def test_score_ignores_unknown_and_info():
    checks = [G.Check("a", "A", "pass", 10, ""), G.Check("b", "B", "fail", 10, ""),
              G.Check("c", "C", "unknown", 10, ""), G.Check("d", "D", "info", 0, "")]
    assert G.score(checks) == 50
    assert G.score([G.Check("c", "C", "unknown", 10, "")]) is None


def test_to_fix_puts_missing_before_partly_there():
    r = G.AuditResult("u", "d", "t", checks=[G.Check("a", "A", "warn", 10, ""), G.Check("b", "B", "fail", 3, ""),
                                             G.Check("c", "C", "fail", 9, ""), G.Check("x", "X", "unknown", 10, "")])
    assert [c.id for c in G.to_fix(r)] == ["c", "b", "a"]


def test_html_escapes_quotes_and_markup():
    r = G.AuditResult(url="https://ex.test/", domain="ex.test", scanned_at="today")
    r.checks = [G.Check("meta", 'T"><script>', "warn", 5, 'Found <img src=x onerror=alert(1)> "q', "w", "f", "</script>")]
    out = G.render_html(r)
    assert "<img src" not in out and "<script>alert" not in out and 'T"><script>' not in out


def test_weights_can_be_overridden_per_business_type():
    snap = G.crawl("https://www.wix-like.test/", session=FakeSession("wix_like"))
    default = {c.id: c.weight for c in G.run_checks(snap)}
    b2b = {c.id: c.weight for c in G.run_checks(snap, weights={"hours": 0, "prices": 0})}
    assert default["hours"] == 7 and b2b["hours"] == 0 and b2b["phone"] == default["phone"]


def test_run_checks_is_pure_and_repeatable():
    snap = G.crawl("https://www.clinic.test/", session=FakeSession("hebrew_clinic"))
    first = [(c.id, c.status, c.found) for c in G.run_checks(snap)]
    second = [(c.id, c.status, c.found) for c in G.run_checks(snap)]
    assert first == second


# ------------------------------------------------------------ phone numbers

@pytest.mark.parametrize("raw,wa,key,display,problem", [
    ("+972-52-434-6148", False, "0524346148", "052-434-6148", ""),
    ("972524346148", True, "0524346148", "052-434-6148", ""),
    ("tel:052 434 6148", False, "0524346148", "052-434-6148", ""),
    ("00972-3-1234567", False, "031234567", "03-123-4567", ""),
    ("+972 (0) 4 123 4567", False, "041234567", "04-123-4567", ""),
    ("97297440724", True, "097440724", "09-744-0724", ""),
    ("9720722828882", True, "0722828882", "072-282-8882", "972722828882"),     # 972 + leading 0
    ("0501234567", True, "0501234567", "050-123-4567", "972501234567"),        # WhatsApp without country code
    ("tel:*2700", False, "*2700", "*2700", ""),
    ("1-700-70-70-70", False, "1700707070", "1-700-707-070", ""),
    ("+1 (555) 201-3344", False, "+15552013344", "(555) 201-3344", ""),
    ("tel:5552013344", False, "+15552013344", "(555) 201-3344", ""),
    ("+44 20 7946 0958", False, "+442079460958", "+442079460958", ""),
    ("972 52 12", True, "05212", "05212", "wrong number of digits"),
])
def test_normalize_phone(raw, wa, key, display, problem):
    k, d, p = G.normalize_phone(raw, whatsapp=wa)
    assert (k, d) == (key, display)
    assert (problem in p) if problem else p == ""


@pytest.mark.parametrize("href,num", [
    ("https://wa.me/972501234567", "972501234567"), ("https://wa.me/+972-50-123-4567?text=hi", "972501234567"),
    ("https://api.whatsapp.com/send?phone=972524346148", "972524346148"),
    ("https://api.whatsapp.com/send?text=x&phone=9720722828882", "9720722828882"),
    ("whatsapp://send?phone=972501234567", "972501234567"), ("https://chat.whatsapp.com/AbCdEf", ""),
])
def test_whatsapp_number(href, num):
    assert G.whatsapp_number(href) == num


def test_intl_phone():
    assert G.intl_phone("0524346148") == "+972-52-434-6148"
    assert G.intl_phone("097440724") == "+972-9-744-0724"
    assert G.intl_phone("+15552013344") == "+1-555-201-3344"


def test_phone_mismatch_between_pages_warns():
    r, _ = run("b2b_manufacturer_he")
    c = check(r, "phone_consistency")
    assert c.status == "warn"
    assert ("Different WhatsApp numbers on different pages: the homepage uses 052-111-2233, but /contact uses "
            "050-999-8877.") in c.found
    assert "050-999-8877: WhatsApp button on /contact, /faq" in c.found     # where each number appears
    assert "04-999-0000" not in c.found                                     # the fax number is skipped


def test_malformed_whatsapp_number_fails():
    r, _ = run("lawyer_malformed")
    c = check(r, "phone_consistency")
    assert c.status == "fail"
    assert "The WhatsApp button on the homepage has an extra 0 after the country code (9720722828882)" in c.found
    assert "it should be 972722828882" in c.found


def test_meta_description_phone_differs_from_call_link():
    c = check(run("plumber_area")[0], "phone_consistency")
    assert c.status == "warn"
    assert "Your page description (meta description) gives (555) 300-1234, which isn't on the pages" in c.found


def test_one_number_per_branch_is_info():
    r, _ = run("restaurant_branches")
    c = check(r, "phone_consistency")
    assert c.status == "info" and c.weight == 0
    assert "one number per branch" in c.found and "(תל אביב and חיפה)" in c.found


def test_landline_plus_whatsapp_mobile_is_fine():
    c = check(run("hebrew_clinic")[0], "phone_consistency")
    assert c.status == "pass" and c.found.startswith("2 numbers, each used consistently.")


def test_no_phone_numbers_is_info():
    c = check(run("doors_shop")[0], "phone_consistency")
    assert (c.status, c.weight) == ("info", 0)


# ------------------------------------------------------------ business name

def test_english_name_only_in_domain_and_email():
    r, _ = run("b2b_manufacturer_he")
    c = check(r, "name_in_text")
    assert c.status == "warn"
    assert ("Your English name “Papira” appears only in your web address, email address (sales@papira.test)"
            in c.found)
    assert "השם באנגלית “Papira” מופיע רק בכתובת האתר" in c.he["found"]
    assert "Your Hebrew name “פפירה” is in your page titles, headings and page text." in c.found
    assert "file name ('logo-papira1.jpg')" in c.found
    assert "3 brand images have no meaningful alt text (e.g. /brands/alpha)" in c.found


@pytest.mark.parametrize("site,name", [("hebrew_clinic", "מרפאת שיניים לדוגמה"), ("b2b_no_hours", "Example Precision Parts"),
                                       ("plumber_area", "Example Plumbing")])
def test_name_in_readable_text_passes(site, name):
    c = check(run(site)[0], "name_in_text")
    assert c.status == "pass" and f"“{name}”" in c.found


def test_name_only_in_logo_fails():
    r, _ = run("hebrew_clinic", overrides={"https://www.clinic.test/": {"bytes": (
        '<html><head><title>Home</title><meta property="og:site_name" content="Smile Studio"></head><body>'
        '<img class="logo" src="/logo.png" alt="Smile Studio"><h1>Welcome</h1><p>We fix teeth.</p></body></html>'
    ).encode()}})
    c = check(r, "name_in_text")
    assert c.status == "fail" and "“Smile Studio” appears only in your logo" in c.found


@pytest.mark.parametrize("url,label", [("https://www.classerica.com/", "classerica"), ("pearldental.co.il", "pearldental"),
                                       ("https://shop.example.org.il/x", "example"), ("https://clinic.test/", "clinic")])
def test_domain_label(url, label):
    assert G.domain_label(url if "://" in url else "https://" + url) == label


# ------------------------------------------------------------------ profiles

@pytest.mark.parametrize("site,profile,reason", [
    ("hebrew_clinic", "clinic", "schema type Dentist"),
    ("bakery_sections", "restaurant", "schema type Bakery"),
    ("restaurant_branches", "restaurant", "from schema type Restaurant"),
    ("broken_about", "professional_service", "“עורכת דין”"),
    ("lawyer_malformed", "professional_service", "“עורכי דין”"),
    ("plumber_area", "home_service", "“plumbing”"),
    ("offsite_redirect", "home_service", "“plumbing”"),
    ("b2b_no_hours", "b2b", "“machining”"),
    ("b2b_manufacturer_he", "b2b", "“יצרנית”"),
    ("wix_like", "b2b", "“יצרן”"),
    ("doors_shop", "local_shop", "5 prices"),
    ("duplicate_urls", "general", "general profile"),
    ("placeholder", "general", "general profile"),
])
def test_profile_detection(site, profile, reason):
    r, _ = run(site)
    assert r.profile["id"] == profile, r.profile
    assert reason in r.profile["reason"]
    assert r.profile["reason"].startswith("Detected: " + profile) or profile == "general"


def test_profile_chosen_overrides_detection():
    r, _ = run("hebrew_clinic", profile="b2b")
    assert r.profile == {"id": "b2b", "label": G.PROFILES["b2b"].label, "source": "chosen",
                         "reason": "Chosen with --type b2b."}
    assert check(r, "hours").status == "info"


def test_unknown_profile_is_an_audit_error():
    with pytest.raises(G.AuditError, match="Unknown business type"):
        G.audit("https://ex.test/", session=FakeSession(routes={}), profile="bakery")


@pytest.mark.parametrize("pid", list(G.PROFILES))
def test_profile_weights_and_less_checks(pid):
    prof = G.PROFILES[pid]
    snap = G.crawl("https://www.clinic.test/", session=FakeSession("hebrew_clinic"))
    checks = {c.id: c for c in G.run_checks(snap, profile=pid)}
    for cid, c in checks.items():
        if cid in prof.less:
            assert c.status == "info" and c.weight == 0 and c.profile_note.startswith("Matters less for")
        elif c.status in G.POINTS:
            assert c.weight == prof.weights.get(cid, G.WEIGHTS[cid])


def test_profile_info_checks_are_left_out_of_the_score():
    snap = G.crawl("https://b2b-parts.test/", session=FakeSession("b2b_no_hours"))
    general = G.run_checks(snap, profile="general")
    b2b = G.run_checks(snap, profile="b2b")
    assert {c.id: c.status for c in general}["hours"] == "fail"
    assert G.score(b2b) > G.score(general)
    # the score is exactly the weighted share of the checks that still count
    counted = [c for c in b2b if c.weight and c.status in G.POINTS]
    assert G.score(b2b) == round(100 * sum(G.POINTS[c.status] * c.weight for c in counted)
                                 / sum(c.weight for c in counted))
    assert not any(c.id in ("hours", "prices", "reviews") for c in counted)


def test_products_count_as_services_only_for_shops_and_b2b():
    snap = G.crawl("https://www.papira.test/", session=FakeSession("b2b_manufacturer_he", overrides={
        "https://www.papira.test/": {"bytes": G.decode_html(
            (SITES / "b2b_manufacturer_he" / "home.html").read_bytes()).replace("המותגים שלנו", "מותגים").encode()}}))
    st = {p: {c.id: c for c in G.run_checks(snap, profile=p)}["services"] for p in ("b2b", "local_shop", "clinic")}
    assert st["b2b"].status == st["local_shop"].status == "pass"
    assert "catalog sections" in st["b2b"].found and "/brands/" in st["b2b"].found
    assert st["clinic"].status == "fail"


def test_service_area_counts_as_address_for_trades():
    snap = G.crawl("https://plumber-example.test/", session=FakeSession("plumber_area"))
    trades = {c.id: c for c in G.run_checks(snap, profile="home_service")}["address"]
    general = {c.id: c for c in G.run_checks(snap, profile="general")}["address"]
    assert trades.status == "pass" and "Springfield, Shelbyville, Ogden, Capital City" in trades.found
    assert "P.O. Box 123" in trades.found
    assert general.status == "warn"


# ------------------------------------------------------- ready-to-paste fixes

import geo_fixes as F  # noqa: E402

HOSTILE = "</script><script>alert(1)</script> <!-- </SCRIPT >  "


def facts(**kw) -> F.BusinessFacts:
    base = dict(lang="he", profile="clinic", schema_type="Dentist", name="מרפאה", url="https://ex.test/",
                phone="09-765-4321", phone_intl="+972-9-765-4321", city="רעננה", country="IL")
    return F.BusinessFacts(**{**base, **kw})


def assert_safe_jsonld(snippet: str) -> dict:
    assert snippet.startswith('<script type="application/ld+json">') and snippet.endswith("</script>")
    body = F.jsonld_body(snippet)
    low = body.lower()
    assert "</script" not in low and "<script" not in low and "<!--" not in low and " " not in body
    return json.loads(body)


@pytest.mark.parametrize("pid,stype", [("general", "LocalBusiness"), ("local_shop", "Store"), ("restaurant", "Bakery"),
                                       ("clinic", "Dentist"), ("professional_service", "LegalService"),
                                       ("home_service", "Plumber"), ("b2b", "Organization")])
@pytest.mark.parametrize("lang", ["he", "en"])
def test_business_jsonld_is_valid_for_every_profile(pid, stype, lang):
    data = assert_safe_jsonld(F.business_jsonld(facts(profile=pid, schema_type=stype, lang=lang, street="")))
    assert data["@context"] == "https://schema.org" and data["@type"] == stype
    assert data["telephone"] == "+972-9-765-4321" and data["address"]["addressLocality"] == "רעננה"
    placeholder = "[FILL IN: "
    assert any(placeholder in json.dumps(v, ensure_ascii=False) for v in data.values())
    assert ("openingHours" in data) == (pid != "b2b")
    assert ("brand" in data and "contactPoint" in data) == (pid == "b2b")
    assert ("areaServed" in data) == (pid == "home_service")
    if lang == "he":
        assert "[FILL IN: מיקוד]" in json.dumps(data, ensure_ascii=False) or pid == "home_service"


def test_jsonld_escapes_script_breakout():
    f = facts(name=HOSTILE, description=HOSTILE + " more text", alt_name="<b>x</b>",
              faq=[(HOSTILE + "?", HOSTILE)])
    data = assert_safe_jsonld(F.business_jsonld(f))
    assert data["name"] == HOSTILE and data["alternateName"] == "<b>x</b>"      # the value survives intact
    faq = assert_safe_jsonld(F.faq_jsonld([(HOSTILE + "?", HOSTILE)]))
    assert faq["mainEntity"][0]["acceptedAnswer"]["text"] == HOSTILE


def test_hostile_site_text_end_to_end():
    evil = "</script><script>alert(1)</script>"
    hostile_home = ("<html><head><title>x</title><meta name='description' content='&lt;/script&gt;&lt;script&gt;"
                    "alert(1)&lt;/script&gt;'><meta property='og:site_name' content='Smile &lt;/script&gt;'></head>"
                    "<body><h1>Hi</h1><p>Clinic.</p></body></html>").encode()
    r, _ = run("hebrew_clinic", overrides={"https://www.clinic.test/": {"bytes": hostile_home}})
    schema_fix = next(f for f in r.fixes if f.id == "schema")
    assert assert_safe_jsonld(schema_fix.snippet)["description"] == evil
    out = G.render_html(r)
    assert "<script>alert" not in out and out.count("</script>") == 1          # only the report's own script
    assert "&lt;\\/script&gt;" in out                                           # shown, escaped, in the snippet


FAKE_SEARCH = list(G.SEARCH_CRAWLERS)
OTHER_AGENTS = list(G.TRAINING_CRAWLERS) + ["PetalBot", "AdsBot-Google", "SomeOtherBot"]
ROBOTS_CASES = [
    "User-agent: *\nAllow: /\nDisallow: *?lightbox=\n\nUser-agent: GPTBot\nUser-agent: OAI-SearchBot\nDisallow: /\n"
    "\nUser-agent: PetalBot\nDisallow: /\n\nSitemap: https://ex.test/sitemap.xml\n",
    "User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /\nDisallow: /wp-admin/\n",
    "User-agent: *\nDisallow: /wp-admin/\nDisallow: /contact\nAllow: /wp-admin/admin-ajax.php\nUser-agent: ClaudeBot",
    "﻿User-agent: Claude-SearchBot\r\nUser-agent: PerplexityBot\r\nDisallow: /\r\nDisallow: /private/\r\n",
    "User-agent: *\nDisallow: /\nAllow: /$\n\nUser-agent: CCBot\nDisallow: /\n",
]


@pytest.mark.parametrize("existing", ROBOTS_CASES)
def test_robots_merge_lets_search_crawlers_in_and_keeps_other_rules(existing):
    paths = ["/", "/contact", "/faq"]
    rs = F.merge_robots(existing, FAKE_SEARCH, paths[1:], G.robots_allows, training_bots=list(G.TRAINING_CRAWLERS))
    assert rs.unblocked and rs.changes
    new, _ = G.parse_robots(rs.text)
    old, _ = G.parse_robots(existing)
    for bot in FAKE_SEARCH:
        assert all(G.robots_allows(G.robots_rules_for(new, bot), p) for p in paths), (bot, rs.text)
    for bot in OTHER_AGENTS:                       # training crawlers and everyone else: unchanged
        for p in paths + ["/wp-admin/", "/private/x", "/x?lightbox=1", "/wp-admin/admin-ajax.php"]:
            assert (G.robots_allows(G.robots_rules_for(new, bot), p)
                    == G.robots_allows(G.robots_rules_for(old, bot), p)), (bot, p, rs.text)
    # nothing is dropped: every original line is still there, at most commented out
    kept = rs.text.splitlines()
    for line in existing.lstrip("﻿").splitlines():
        if line.strip():
            assert line in kept or f"# [GEO audit] {line}" in "\n".join(kept), line


def test_robots_merge_keeps_private_folders_private_for_search_crawlers():
    rs = F.merge_robots("User-agent: *\nDisallow: /\nDisallow: /admin/\n", ["OAI-SearchBot"], [], G.robots_allows)
    rules = G.robots_rules_for(G.parse_robots(rs.text)[0], "OAI-SearchBot")
    assert G.robots_allows(rules, "/") and not G.robots_allows(rules, "/admin/x")


def test_robots_merge_leaves_an_open_file_alone():
    rs = F.merge_robots("User-agent: *\nAllow: /\n", FAKE_SEARCH, ["/contact"], G.robots_allows)
    assert rs.text == "User-agent: *\nAllow: /\n" and rs.changes == [] and rs.unblocked == []


@pytest.mark.parametrize("markup,headers,pid,plugin", [
    ('<meta name="generator" content="Wix.com Website Builder"><img src="https://static.wixstatic.com/a.png">', {},
     "wix", ""),
    ("<html></html>", {"X-Wix-Request-Id": "1"}, "wix", ""),
    ('<link href="/wp-content/themes/x.css"><!-- This site is optimized with the Yoast SEO plugin -->', {},
     "wordpress", "yoast"),
    ('<link href="/wp-content/x.css"><!-- Search Engine Optimization by Rank Math -->', {}, "wordpress", "rankmath"),
    ('<script src="/wp-includes/js/jquery.js"></script>', {}, "wordpress", ""),
    ('<link href="https://cdn.shopify.com/s/files/x.css">', {}, "shopify", ""),
    ('<script src="https://cdn2.editmysite.com/js/site.js"></script>', {}, "weebly", ""),
    ('<img src="https://img1.wsimg.com/isteam/ip/x.jpg">', {}, "godaddy", ""),
    ('<link href="https://static1.squarespace.com/static/x.css">', {}, "squarespace", ""),
    ('<html data-wf-page="1" data-wf-site="2">', {}, "webflow", ""),
    ("<html><body>Hand-made site</body></html>", {}, "custom", ""),
])
def test_platform_detector(markup, headers, pid, plugin):
    p = F.detect_platform([(markup, headers)])
    assert (p.id, p.seo_plugin) == (pid, plugin)
    assert p.evidence or pid == "custom"


def test_where_to_put_is_platform_specific():
    wix, yoast = F.Platform("wix", "Wix"), F.Platform("wordpress", "WordPress + Yoast SEO", "yoast")
    assert "Custom Code" in F.where_to_put(wix, "jsonld") and "Robots.txt Editor" in F.where_to_put(wix, "robots")
    assert "Yoast SEO → Tools → File editor" in F.where_to_put(yoast, "robots")
    assert "header-code plugin" in F.where_to_put(F.Platform("wordpress", "WordPress"), "jsonld")
    assert "root folder" in F.where_to_put(None, "llms")                      # unknown -> custom steps
    assert F.where_to_put(yoast, "llms") == F.WHERE["wordpress"]["llms"]      # falls back plugin -> platform


def test_rank_fixes_by_impact_times_ease():
    fixes = F.rank_fixes([F.make_fix("content", "content", 10, "fail"),            # 10 x 0.35 = 3.5
                          F.make_fix("meta", "meta", 5, "warn"),                   # 5 x 1.0 = 5
                          F.make_fix("faq", "faq", 6, "fail"),                     # 6 x 0.6 = 3.6
                          F.make_fix("llms", "llms", 0, "optional")])
    assert [f.id for f in fixes] == ["meta", "faq", "content", "llms"]
    assert [f.priority for f in fixes] == [5.0, 3.6, 3.5, 0.0]


def test_title_and_description_respect_length_limits():
    long_name = "מרפאת השיניים המשפחתית הגדולה והוותיקה ביותר באזור השרון"
    s = F.suggest_title_meta(facts(name=long_name, alt_name="Big Family Dental Clinic", category="", description=""))
    assert len(s["title"]) <= 60 and len(s["description"]) <= 155
    s = F.suggest_title_meta(facts(alt_name="Smile"))
    assert s["title"] == "מרפאה Smile | מרפאת שיניים ברעננה"
    assert "[FILL IN: מה מייחד אתכם, במשפט אחד]" in s["description"] and "09-765-4321" in s["description"]
    en = F.suggest_title_meta(facts(lang="en", name="Example Plumbing", schema_type="Plumber", profile="home_service",
                                    city="Springfield", description="Fast plumbing repairs. " * 12))
    assert en["title"] == "Example Plumbing | plumber in Springfield"
    assert len(en["description"]) <= 155 and en["description"].endswith(".")


def test_suggested_faq_and_llms_follow_the_site_language():
    he = F.faq_suggestions_text("b2b", "he")
    assert he.startswith("שאלות שכדאי") and "- מה כמות המינימום להזמנה?" in he
    assert "- Do you work with my insurance?" in F.faq_suggestions_text("clinic", "en")
    llms = F.llms_txt(facts(alt_name="Smile", key_pages=[("צור קשר", "https://ex.test/contact")], hours_seen="א'-ה' 9-17"))
    assert llms.startswith("# מרפאה (Smile)\n") and "## פרטי קשר" in llms and "- [צור קשר](https://ex.test/contact)" in llms
    assert "- שעות פתיחה: א'-ה' 9-17" in llms


def test_every_fix_has_english_and_hebrew_text():
    for fid, (effort, en, he) in F.FIX_TEXT.items():
        assert effort in F.EASE and all(en) and all(he)
        assert all(re.search("[א-ת]", s) for s in he), fid
        assert F.make_fix(fid, fid, 1, "warn").he["title"] == he[0]


# ----------------------------------------------------- end to end: the fixes

def fix_ids(r: G.AuditResult) -> list[str]:
    return [f.id for f in r.fixes]


def test_e2e_b2b_manufacturer_top_fixes():
    r, _ = run("b2b_manufacturer_he")
    assert r.profile["id"] == "b2b" and r.platform["id"] == "wix" and r.language == "he"
    top = [f for f in r.fixes if f.impact > 0][:5]
    assert [f.id for f in top] == ["schema", "crawlers", "name_in_text", "phone_consistency", "content"]
    assert all(top[i].priority >= top[i + 1].priority for i in range(len(top) - 1))
    by = {f.id: f for f in r.fixes}
    schema = assert_safe_jsonld(by["schema"].snippet)
    assert schema["@type"] == "Organization" and schema["name"] == "פפירה" and schema["alternateName"] == "Papira"
    assert schema["telephone"] == "+972-52-111-2233" and schema["email"] == "sales@papira.test"
    assert {b["name"] for b in schema["brand"]} == {"Alpha", "Beta", "Gamma"}
    assert schema["contactPoint"]["contactType"] == "sales" and "openingHours" not in schema
    assert "Manufacturer" in by["schema"].how and "Custom Code" in by["schema"].where_to_put
    robots = by["crawlers"]
    assert robots.snippet_type == "robots.txt"
    assert robots.snippet.endswith("User-agent: OAI-SearchBot\nDisallow: *?lightbox=\nAllow: /\n")
    assert "# [GEO audit] User-agent: OAI-SearchBot" in robots.snippet and "User-agent: GPTBot" in robots.snippet
    assert "Robots.txt Editor" in robots.where_to_put and "your choice" in robots.how
    assert by["name_in_text"].snippet_lang == "he" and "פפירה (Papira)" in by["name_in_text"].snippet
    # the FAQ is readable but not labeled: an optional FAQPage fix built from the site's own Q&As
    faq = assert_safe_jsonld(by["faq_schema"].snippet)
    assert [q["name"] for q in faq["mainEntity"]][0] == "האם פפירה היא יצרנית ישראלית?"
    assert by["faq_schema"].status == "optional" and by["llms"].impact == 0 and fix_ids(r)[-1] == "llms"
    # hours / prices / reviews matter less for B2B: no fixes for them
    assert not {"hours", "prices", "reviews"} & {f.check_id for f in r.fixes}


def test_e2e_plumber_fixes():
    r, _ = run("plumber_area")
    assert r.platform["name"] == "WordPress + Yoast SEO"
    by = {f.id: f for f in r.fixes}
    assert fix_ids(r)[0] == "crawlers" and by["crawlers"].status == "fail"
    assert "Yoast SEO → Tools → File editor" in by["crawlers"].where_to_put
    schema = assert_safe_jsonld(by["schema"].snippet)
    assert schema["@type"] == "Plumber" and [a["name"] for a in schema["areaServed"]] == [
        "Springfield", "Shelbyville", "Ogden", "Capital City"]
    assert "streetAddress" not in schema["address"]           # no storefront: no street placeholder
    assert "(555) 300-9999" in schema["description"] and "300-1234" not in schema["description"]
    meta = by["meta"]
    assert "The page title ('Home') is generic" in check(r, "meta").found
    assert "Example Plumbing | plumber" in meta.snippet and meta.snippet_lang == "en"


def test_e2e_lawyer_and_restaurant_fixes():
    lawyer, _ = run("lawyer_malformed")
    assert "phone_malformed" in fix_ids(lawyer) and "prices" not in fix_ids(lawyer)
    assert assert_safe_jsonld(next(f for f in lawyer.fixes if f.id == "schema").snippet)["@type"] == "LegalService"
    faq = next(f for f in lawyer.fixes if f.id == "faq")
    assert faq.snippet_lang == "he" and "- כמה עולה פגישת ייעוץ ראשונה?" in faq.snippet
    food, _ = run("restaurant_branches")
    data = assert_safe_jsonld(next(f for f in food.fixes if f.id == "schema").snippet)
    assert data["@type"] == "Restaurant" and data["address"]["streetAddress"] == "רחוב הרצל 10"
    assert "servesCuisine" in data and "(באתר כתוב: א'-ה' 11:00-22:00)" in data["openingHours"][0]
    assert "phone_consistency" not in fix_ids(food)           # one number per branch is fine


def test_e2e_good_site_has_nothing_urgent():
    r, _ = run("hebrew_clinic")
    assert [f.id for f in r.fixes if f.impact > 0] == ["faq_schema"]
    assert fix_ids(r) == ["faq_schema", "llms"]


def test_html_report_layout_and_snippets():
    r, _ = run("b2b_manufacturer_he")
    out = G.render_html(r)
    order = [out.index(s) for s in ('class="profile"', "<h2>Fix these first</h2>", "<h2>Your score</h2>",
                                    "<h2>Everything to fix", "<h2>Already working</h2>",
                                    "<h2>Matters less for a B2B manufacturer or wholesaler</h2>")]
    assert order == sorted(order)
    assert "Checked as: B2B (manufacturer, wholesaler, importer)." in out and "Website platform: Wix." in out
    assert out.count('class="copy"') == sum(1 for f in r.fixes if f.snippet)
    assert '<pre dir="rtl" lang="he" class="snippet text rtl">' in out          # Hebrew text reads right to left
    assert '<pre dir="ltr" class="snippet code">' in out                        # code stays left to right
    assert 'href="#fix-schema"' in out and '<li id="fix-schema">' in out
    assert "navigator.clipboard" in out and "<script src" not in out           # inline JS, no libraries


def test_json_has_profile_platform_and_ranked_fixes(tmp_path):
    out = tmp_path / "r.json"
    assert G.main(["https://www.papira.test/", "--html", "", "--json", str(out), "--type", "local_shop"],
                  session=FakeSession("b2b_manufacturer_he")) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["profile"]["id"] == "local_shop" and data["profile"]["source"] == "chosen"
    assert data["language"] == "he" and data["platform"]["id"] == "wix"
    f = data["fixes"][0]
    assert {"id", "check_id", "title", "why", "how", "effort", "impact", "priority", "snippet", "snippet_type",
            "snippet_lang", "where_to_put", "he"} <= set(f)
    assert set(f["he"]) == {"title", "why", "how"}
    assert [x["priority"] for x in data["fixes"]] == sorted((x["priority"] for x in data["fixes"]), reverse=True)
    hours = next(c for c in data["checks"] if c["id"] == "hours")
    assert hours["status"] == "fail" and hours["base_status"] == "fail"      # a shop's hours do count


def test_cli_rejects_unknown_type():
    with pytest.raises(SystemExit):
        G.main(["https://ex.test/", "--type", "bakery"], session=FakeSession(routes={}))


# ---------------------------------------------------------------- end to end

def test_e2e_wix_like_crawler_view_is_richer():
    r, s = run("wix_like")
    st = statuses(r)
    assert r.audited_as == "OAI-SearchBot"
    assert st["crawler_view"] == "pass" and "fuller version" in check(r, "crawler_view").found
    assert st["faq"] == "pass" and "FAQ data" in check(r, "faq").found
    assert st["content"] == "pass" and st["phone"] == "pass" and st["address"] == "pass"
    assert st["links"] == "warn" and "/about" in check(r, "links").found
    assert st["sitemap"] == "pass"
    # the crawler views identify themselves honestly
    bot_uas = {ua for _, ua in s.calls if "simulating" in ua}
    assert bot_uas == {G.crawler_ua(b) for b in G.SIMULATED_CRAWLERS}
    # subpages were read the way AI crawlers get them
    assert any(u.endswith("/faq") and "simulating OAI-SearchBot" in ua for u, ua in s.calls)


def test_e2e_wix_like_without_server_rendering():
    r, _ = run("wix_like", bot_variants=False)
    st = statuses(r)
    assert r.audited_as == ""
    assert st["crawler_view"] == "pass"
    assert st["faq"] == "warn" and "couldn't read its questions" in check(r, "faq").found
    assert st["content"] == "fail"


def test_e2e_bot_challenge():
    r, s = run("bot_challenge")
    st = statuses(r)
    assert r.problem["kind"] == "challenge" and "Anubis" in r.problem["message"]
    assert st["crawler_view"] == "fail"
    found = check(r, "crawler_view").found
    assert ("visiting as OAI-SearchBot, ClaudeBot and PerplexityBot got a bot-check / block page "
            "('Oh noes!', Anubis)") in found         # one grouped sentence
    assert found.count("It looks like") == 1
    assert "robots.txt allows them" in found
    assert st["crawlers"] == "pass"                  # the challenge page's noindex is not the site's
    assert st["content"] == "unknown" and "get a bot-check page instead of it" in check(r, "content").found
    assert "probably there, behind the block" in check(r, "content").found
    assert [f.id for f in r.fixes] == ["crawler_view"]     # live: firestorm's 2nd step was 'Add readable text'
    for cid in ("schema", "phone", "hours", "faq", "meta", "mobile"):
        assert st[cid] == "unknown"
    assert r.score is None                           # live: firestorm.coop's Anubis wall scored 50
    assert [u for u in s.urls() if u.endswith("/events")] == []   # no crawling behind the wall
    html = G.render_html(r)
    assert "We couldn’t check everything" in html and "Couldn’t check" in html


def test_e2e_placeholder():
    r, _ = run("placeholder")
    st = statuses(r)
    assert r.problem["kind"] == "placeholder" and "Launching Soon" in r.problem["message"]
    assert r.score is None              # live: pacificcrest's 'Launching Soon' page scored 41
    assert "No score (the site isn't live yet)" in G.report_text(r)
    assert "Your site isn’t live yet." in G.render_html(r)
    assert st["content"] == "fail" and "placeholder" in check(r, "content").found
    assert st["crawlers"] == "pass" and "no robots.txt" in check(r, "crawlers").found
    assert st["sitemap"] == "warn"


def test_placeholder_gets_publish_your_site_first_and_no_content_advice():
    """Live: pacificcrestplumbing.com ('Launching Soon' on GoDaddy) got schema, hours and phone fixes, and a
    JSON-LD snippet naming the business by its domain."""
    r, _ = run("placeholder")
    assert [f.id for f in r.fixes] == ["publish_site"]
    pub = r.fixes[0]
    assert pub.title == "Publish your real website" and pub.status == "fail" and pub.check_id == "content"
    assert "opening hours" in pub.how and "שעות פתיחה" in pub.he["how"]
    assert not any(f.snippet_type == "json-ld" for f in r.fixes) and not check(r, "schema").snippet
    assert r.business["name"] == ""                  # its title is just the web address
    # what will still matter after launch is kept, after publish_site: here a robots.txt that blocks AI search
    blocked, _ = run("placeholder", routes={"https://placeholder.test/robots.txt": {
        "body": "User-agent: OAI-SearchBot\nDisallow: /\n", "headers": {"Content-Type": "text/plain"}}})
    assert [f.id for f in blocked.fixes] == ["publish_site", "crawlers"]


def test_e2e_subpage_redirecting_to_another_domain_is_not_counted():
    r, _ = run("offsite_redirect")
    st = statuses(r)
    assert all("bigstore.test" not in p["url"] for p in r.pages)
    assert st["phone"] == "fail" and st["schema"] == "fail" and st["hours"] == "fail" and st["services"] == "fail"
    assert st["prices"] == "warn"
    assert any("another site (bigstore.test)" in p["problem"] for p in r.problems)


def test_e2e_hebrew_clinic_good_data():
    r, s = run("hebrew_clinic")
    st = statuses(r)
    assert r.profile["id"] == "clinic" and "schema type Dentist" in r.profile["reason"]
    for cid in ("crawlers", "crawler_view", "content", "schema", "phone", "address", "hours", "services",
                "faq", "reviews", "meta", "headings", "https", "sitemap", "mobile", "links", "phone_consistency",
                "name_in_text"):
        assert st[cid] == "pass", (cid, check(r, cid).found)
    # clinics rarely publish prices: reported, not scored
    assert st["prices"] == "info" and check(r, "prices").base_status == "pass"
    assert r.score == 100
    assert check(r, "training").found == "Blocked: GPTBot, CCBot."
    assert not any("נגישות" in u or "privacy" in u for u in s.urls())
    assert len(r.pages) == 4 and r.problems == []
    assert check(r, "llms").found == "No llms.txt file."


def test_e2e_b2b_no_hours_or_prices():
    r, _ = run("b2b_no_hours")
    st = statuses(r)
    assert r.profile["id"] == "b2b" and r.profile["source"] == "detected"
    # hours, prices and reviews barely apply to a B2B manufacturer: info, not scored, verdict kept
    for cid, base in (("hours", "fail"), ("prices", "warn"), ("reviews", "warn")):
        c = check(r, cid)
        assert (c.status, c.base_status, c.weight) == ("info", base, 0)
        assert c.profile_note == "Matters less for a B2B manufacturer or wholesaler, so it isn't scored."
    assert check(r, "prices").found == "No prices found."
    # Organization data is the right type for B2B; it just lacks address and phone
    assert st["schema"] == "warn" and "Organization" in check(r, "schema").found
    assert st["services"] == "pass" and st["phone"] == "pass" and st["address"] == "pass"
    assert st["faq"] == "fail"
    assert check(r, "phone_consistency").status == "pass"     # "100 200 500 1000 pieces" isn't a phone number
    assert st["sitemap"] == "warn"
    assert check(r, "phone").found.endswith("((555) 201-3344).")


def test_e2e_broken_about_link_is_reported():
    r, _ = run("broken_about")
    st = statuses(r)
    links = check(r, "links")
    assert st["links"] == "warn"
    assert "'אודותינו'" in links.found and "/reviews" in links.found and "page not found" in links.found
    assert all("/about-us" not in p["url"] for p in r.pages)
    assert {p["status"] for p in r.problems} == {404}
    assert st["hours"] == "fail"                     # "לייעוץ 24/7" is not opening hours
    assert st["services"] == "pass" and st["address"] == "pass"
    assert st["reviews"] == "warn"                   # "חוות דעת משפטית" is not a review
    assert st["faq"] == "fail"
    assert st["sitemap"] == "pass"                   # sitemap index


def test_e2e_duplicate_url_variants_are_fetched_once():
    r, s = run("duplicate_urls")
    contact_gets = [u for u, ua in s.calls if "contact" in u.lower() and "simulating" not in ua]
    assert len(contact_gets) == 2                    # /contact and the /contact-us alias (same final URL)
    keys = [G.url_key(p["url"]) for p in r.pages]
    assert len(keys) == len(set(keys)) == 4          # home, contact, services, about
    assert not any(u.endswith("/terms") for u in s.urls())
    prices = check(r, "prices")
    assert prices.status == "warn" and prices.found.startswith("2 different prices found")


def test_e2e_cloudflare_403_still_writes_a_report(tmp_path):
    r, _ = run("cloudflare_403", url="https://www.blocked-plumbing.test/")
    st = statuses(r)
    assert r.problem["kind"] == "blocked" and "403" in r.problem["message"]
    assert "Cloudflare" in r.problem["message"]
    assert st["crawler_view"] == "fail"
    assert st["content"] == "unknown" and st["phone"] == "unknown"
    content = check(r, "content")       # live: mtdunn's plan said 'Add readable text' although the text is behind the block
    assert content.found.startswith("We couldn't read your homepage text: AI crawlers get an error page (HTTP 403)")
    assert content.he["found"].startswith("לא הצלחנו לקרוא את הטקסט בדף הבית שלכם")
    assert [f.id for f in r.fixes] == ["crawler_view"]
    assert "blocked too (HTTP 403)" in check(r, "crawlers").found
    assert r.score is None                           # live: mtdunnplumbing.com's Cloudflare 403 scored 45
    assert "No score (we couldn't read the site)" in G.report_text(r)
    out = tmp_path / "r.html"
    assert G.main(["https://www.blocked-plumbing.test/", "--html", str(out)], session=FakeSession("cloudflare_403")) == 0
    assert "403" in out.read_text(encoding="utf-8")


def test_sitemap_refused_by_a_firewall_is_unknown_not_missing():
    """Live: www.mtdunnplumbing.com answers every request with Cloudflare's 403, and 'No sitemap found' became
    the first insight, above 'let AI crawlers through your firewall'."""
    r, _ = run("cloudflare_403", url="https://www.blocked-plumbing.test/")
    sm = check(r, "sitemap")
    assert sm.status == "unknown" and "403" in sm.found and "No sitemap found" not in sm.found
    assert "403" in sm.he["found"] and "sitemap" not in [f.id for f in r.fixes]


def test_e2e_ssl_error_falls_back_to_http_for_bare_domain():
    r, s = run("ssl_fallback", url="ssl-broken.test")
    assert s.calls[0][0] == "https://ssl-broken.test/" and s.calls[1][0] == "http://ssl-broken.test/"
    assert any("didn't work" in n and "SSL" in n for n in r.notes)
    st = statuses(r)
    assert st["https"] == "fail" and st["hours"] == "pass" and st["phone"] == "pass"


def test_e2e_ssl_error_with_explicit_https_is_reported_not_raised():
    r, s = run("ssl_fallback", url="https://ssl-broken.test/")
    assert r.problem["kind"] == "unreachable" and "SSL" in r.problem["message"]
    assert r.score is None or isinstance(r.score, int)
    assert check(r, "https").status == "fail"
    assert all(not u.startswith("http://") for u in s.urls())


def test_e2e_unreachable_site():
    session = FakeSession(routes={}, overrides=None)
    session.default = {"error": "connection"}
    r = G.audit("https://gone.test/", session=session, now=NOW)
    assert r.problem["kind"] == "unreachable"
    assert r.score is None
    assert {c.status for c in r.checks if c.weight} <= {"unknown"}
    assert "No score" in G.render_html(r)


def test_e2e_bakery_section_titles_and_dead_sitemap():
    r, _ = run("bakery_sections")
    st = statuses(r)
    assert st["faq"] == "fail"                       # "מה נאפה לכם?" is a section title, not an FAQ
    sm = check(r, "sitemap")
    assert sm.status == "warn" and "old-bakery.test" in sm.found
    assert st["prices"] == "pass" and check(r, "prices").found.startswith("4 different")
    assert st["hours"] == "fail"
    assert st["schema"] == "warn" and "opening hours" in check(r, "schema").found
    assert st["address"] == "pass"


def test_e2e_doors_shop_hidden_hours_newsletter_and_price_range():
    r, _ = run("doors_shop")
    st = statuses(r)
    hours = check(r, "hours")
    assert hours.status == "warn" and "hidden business data" in hours.found and "default" in hours.found
    faq = check(r, "faq")
    # the call-to-action repeated on every page is ignored; 3 real Q&As spread over 3 pages aren't an FAQ
    assert faq.status == "warn" and faq.found.startswith("Only 3 question") and "spread over 3 pages" in faq.found
    assert "מחפש/ת" not in faq.found and "להתעדכן" not in faq.found
    assert st["services"] == "fail"                  # "רוצים להתעדכן בקטלוג שלנו?" is a newsletter prompt
    prices = check(r, "prices")
    assert prices.status == "pass" and "price range" in prices.found
    assert st["schema"] == "warn" and "address" in check(r, "schema").found
    assert st["sitemap"] == "pass"
    assert len(r.pages) == 4                         # contact from the menu, product pages from the sitemap
    assert sum("דלתות" in unquote(p["url"]) for p in r.pages) == 2


def test_long_sentence_heading_is_not_a_services_section():
    r, _ = run("doors_shop", overrides={"https://www.doors.test/דלתות-פנים/": {"bytes": (
        "<html><body><h2>תמיד כדאי לבדוק את סוגי דלתות השירותים לפני שבוחרים דגם</h2><p>טקסט</p>"
        "<h2>השירותים שלנו</h2></body></html>").encode("utf-8")}})
    assert check(r, "services").found == "Services or products section found ('השירותים שלנו')."


FILLER = "<p>" + "We fix leaks, clear drains and replace water heaters across the county. " * 30 + "</p>"


def _services(body: str, profile: str = "home_service") -> G.Check:
    snap = G.SiteSnapshot("https://plumb.test/", home=page(
        f"<html><head><title>Plumber | Flow</title></head><body><h1>Flow Plumbing</h1>{body}{FILLER}</body></html>",
        url="https://plumb.test/"))
    snap.pages = [snap.home]
    ctx = G.build_context(snap)
    G.choose_profile(ctx, profile)
    return G.check_services(ctx)


def _dropdown(label: str, n: int, home_link: bool = False) -> str:
    subs = "".join(f"<li><a href='/services/s{i}/'>Service {i}</a></li>" for i in range(n))
    home = "<li><a href='/'>Home</a></li>" if home_link else ""
    return (f"<nav class='elementor-nav-menu'><ul><li><a href='/about/'>About</a></li>"
            f"<li class='menu-item-has-children'><a href='#'>{label}</a><ul class='sub-menu'>{home}{subs}</ul></li>"
            "</ul></nav>")


@pytest.mark.parametrize("label", ["Services", "Our services", "Products", "Menu", "שירותים", "שרותים",
                                   "השירותים שלנו", "מוצרים"])
def test_services_menu_with_three_sub_pages_counts(label):
    """Live: flowriteplumbing.com has a Services menu with about 15 service pages, and its #1 insight was
    'Describe each service in plain words'."""
    c = _services(_dropdown(label, 15))
    assert c.status == "pass" and c.found == f"Your '{label}' menu links to 15 pages."
    assert c.he["found"] == f"בתפריט '{label}' יש קישורים ל-15 עמודים."


@pytest.mark.parametrize("menu", [_dropdown("Services", 2), _dropdown("Main menu", 6), _dropdown("תפריט ניווט", 6),
                                  _dropdown("Menu", 6, home_link=True), _dropdown("About us", 6)])
def test_menus_that_are_not_a_services_list(menu):
    assert _services(menu).status == "fail"


def test_heading_in_a_page_builder_nav_section_counts():
    """Live: Flowrite's 'Our most requested Plumbing services' sits in an Elementor <nav> section."""
    cards = "".join(f"<div><h3>Drain cleaning {i}</h3><p>{'Fast and tidy work with a written quote. ' * 4}</p></div>"
                    for i in range(3))
    section = f"<h2>Our most requested Plumbing services</h2>{cards}"
    for nav in ("<nav class='elementor-section elementor-top-section'>", "<nav>"):
        c = _services(f"{nav}{section}</nav>")
        assert c.status == "pass" and "Our most requested Plumbing services" in c.found, nav
    assert _services("<nav><h2>Our services</h2><a href='/a'>A</a><a href='/b'>B</a></nav>").status == "fail"


def test_faq_three_answers_on_one_page_pass():
    r, _ = run("doors_shop", overrides={"https://www.doors.test/דלתות-פנים/": {"bytes": """<html><body>
      <h2>Is delivery free?</h2><p>Yes, delivery is free anywhere in the country for every order above one door, always.</p>
      <h2>Do you install?</h2><p>Yes, our own installers fit every door we sell, usually within a week of the order date.</p>
      <h2>Is there a warranty?</h2><p>Every door has a five-year warranty on the frame and two years on hinges and locks.</p>
      </body></html>""".encode("utf-8")}})
    assert check(r, "faq").status == "pass"


def test_firewall_blocking_only_the_training_crawler_is_not_a_failure():
    r, _ = run("hebrew_clinic", overrides={"https://www.clinic.test/": {"file": "home.html", "bots": {
        "ClaudeBot": {"status": 403, "body": "Forbidden", "headers": {"Server": "cloudflare"}}}}})
    c = check(r, "crawler_view")
    assert c.status == "pass" and "ClaudeBot" in c.found and "training" in c.found
    assert "ChatGPT search and Perplexity get your real homepage" in c.found


def test_firewall_blocking_a_search_crawler_fails():
    r, _ = run("hebrew_clinic", overrides={"https://www.clinic.test/": {"file": "home.html", "bots": {
        "OAI-SearchBot": {"status": 403, "body": "Forbidden", "headers": {"Server": "cloudflare"}}}}})
    c = check(r, "crawler_view")
    assert c.status == "fail" and "blocks ChatGPT search" in c.found and "(Cloudflare)" in c.found
    assert "robots.txt allows them" in c.found


def test_crawler_gets_shorter_or_different_page_warns():
    r, _ = run("hebrew_clinic", overrides={"https://www.clinic.test/": {"file": "home.html", "bots": {
        "PerplexityBot": {"bytes": "<html><head><title>Welcome</title></head><body><p>Hi</p></body></html>".encode()}}}})
    c = check(r, "crawler_view")
    assert c.status == "warn" and "much shorter version" in c.found


def test_e2e_max_pages_one_fetches_only_the_homepage():
    r, s = run("hebrew_clinic", max_pages=1)
    assert len(r.pages) == 1
    assert not any("%D7" in requote_uri(u) for u in s.urls())


def test_json_output_is_serializable():
    r, _ = run("wix_like")
    data = json.loads(json.dumps(G.result_to_json(r), ensure_ascii=False))
    assert data["audited_as"] == "OAI-SearchBot" and data["checks"][0]["id"] == "crawlers"
    assert {v["verdict"] for v in data["crawler_views"]} == {"richer"}


# ----------------------------------------------------------------------- CLI

def test_cli_writes_report_with_cp1252_stdout(tmp_path, monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", errors="strict"))
    html_out, json_out = tmp_path / "r.html", tmp_path / "r.json"
    rc = G.main(["https://www.clinic.test/", "--html", str(html_out), "--json", str(json_out)],
                session=FakeSession("hebrew_clinic"))
    sys.stdout.flush()
    assert rc == 0
    assert "מרפאת" in html_out.read_text(encoding="utf-8")
    assert json.loads(json_out.read_text(encoding="utf-8"))["score"] == 100
    assert "HTML report saved" in raw.getvalue().decode("utf-8")


class Cp1252Console:
    """A console that can't be reconfigured and rejects characters outside cp1252."""
    encoding = "cp1252"

    def __init__(self):
        self.out = []

    def write(self, s):
        s.encode("cp1252")
        self.out.append(s)
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False


def test_cli_survives_console_that_cannot_print_hebrew(tmp_path, monkeypatch):
    console = Cp1252Console()
    monkeypatch.setattr(sys, "stdout", console)
    html_out = tmp_path / "r.html"
    rc = G.main(["https://www.clinic.test/", "--html", str(html_out)], session=FakeSession("hebrew_clinic"))
    assert rc == 0 and html_out.exists()
    assert "Score: 100/100" in "".join(console.out)


def test_cli_bad_url_exits_with_message(capsys):
    assert G.main(["ftp://nope", "--html", ""], session=FakeSession(routes={})) == 2
    assert "Can't audit" in capsys.readouterr().err


def test_cli_rejects_zero_max_pages():
    with pytest.raises(SystemExit):
        G.main(["https://ex.test/", "--max-pages", "0"], session=FakeSession(routes={}))


def test_audit_from_snapshot_matches_audit_and_needs_no_network():
    full, _ = run("b2b_manufacturer_he")
    url = next(iter(json.loads((SITES / "b2b_manufacturer_he" / "site.json").read_text(encoding="utf-8"))["routes"]))
    snap = G.crawl(url, session=FakeSession("b2b_manufacturer_he"))
    again = G.audit_from_snapshot(snap, now=NOW)
    a, b = G.result_to_json(again), G.result_to_json(full)
    for d in (a, b):
        d["pages"] = [{k: v for k, v in p.items() if k != "seconds"} for p in d["pages"]]   # fetch timings
    assert a == b
    chosen = G.audit_from_snapshot(snap, profile="restaurant", now=NOW)
    assert chosen.profile["id"] == "restaurant" and chosen.profile["source"] == "chosen"
    with pytest.raises(G.AuditError):
        G.audit_from_snapshot(snap, profile="spaceship")


def test_audit_error_for_bad_url():
    with pytest.raises(G.AuditError):
        G.audit("", session=FakeSession(routes={}))
    with pytest.raises(G.AuditError):
        G.audit("http://[bad", session=FakeSession(routes={}))


# ------------------------------------------------------------- business facts

@pytest.mark.parametrize("site, he, en", [
    ("b2b_manufacturer_he", "יצרן קלסרים וציוד משרדי", "binder and office supplies manufacturer"),
    ("hebrew_clinic", "מרפאת שיניים", "dental clinic"),
    ("restaurant_branches", "מסעדת חומוס", "hummus restaurant"),
    ("doors_shop", "חנות דלתות", "door shop"),
    ("plumber_area", "אינסטלטור", "plumber"),
])
def test_business_category_is_specific_enough_to_ask_about(site, he, en):
    b = run(site)[0].business
    assert (b["category_he"], b["category_en"]) == (he, en)


def test_business_facts_for_a_hebrew_manufacturer():
    result, _ = run("b2b_manufacturer_he")
    b = result.business
    assert b["name"] == b["name_he"] == "פפירה" and b["name_en"] == "Papira" and b["aliases"] == ["Papira"]
    assert b["profile"] == "b2b" and b["country"] == "IL" and b["city"] and b["phone"]
    assert b["domain"] == result.domain and b["products_he"][:2] == ["קלסרים", "ציוד משרדי"]
    assert G.result_to_json(result)["business"] == b


def test_business_name_survives_backslash_escaped_quotes():
    """Live: lawdin.co.il's schema.org name and og:site_name are 'עו\\"ד אביטל חורף' (a WordPress escaping
    bug); the name used to be cut to 'עו'."""
    snap = G.SiteSnapshot("https://law.test/", home=page(
        '<html><head><title>עורך דין גירושין בירושלים | עו&quot;ד אביטל חורף</title>'
        '<meta property="og:site_name" content="עו\\&quot;ד אביטל חורף">'
        '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Organization", '
        '"name": "\\u05e2\\u05d5\\\\\\"\\u05d3 \\u05d0\\u05d1\\u05d9\\u05d8\\u05dc \\u05d7\\u05d5\\u05e8\\u05e3"}'
        '</script></head><body><h1>עו"ד אביטל חורף</h1><p>' + "מילים " * 200 + "</p></body></html>",
        url="https://law.test/"))
    snap.pages = [snap.home]
    ctx = G.build_context(snap)
    assert G.business_names(ctx)["he"][0] == 'עו"ד אביטל חורף'


def _teller(extra: str) -> G.Context:
    snap = G.SiteSnapshot("https://tellerbakery.test/", home=page(
        "<html><head><title>מאפיית טלר | מאפייה ירושלמית - חלות ולחמים</title></head><body><h1>מאפיית טלר</h1>"
        "<p>" + "לחם טרי כל בוקר. " * 60 + "</p>" + extra
        + "<a href='mailto:office@tellerbakery.test'>מייל</a></body></html>", url="https://tellerbakery.test/"))
    snap.pages = [snap.home]
    ctx = G.build_context(snap)
    G.choose_profile(ctx)
    return ctx


def test_english_name_is_never_a_capitalized_domain():
    """Live: tellerbakery.co.il got the English name 'Tellerbakery' from its web address."""
    ctx = _teller("")
    b = G.business_summary(ctx)
    assert b["name_he"] == "מאפיית טלר" and b["name_en"] == "" and "Tellerbakery" not in str(b)
    assert b["aliases"] == ["tellerbakery"]                           # still matched in AI answers
    facts = G.extract_facts(ctx)
    assert facts.alt_name == "" and "alternateName" not in G.build_schema_snippet(ctx)
    found = G.check_name_in_text(ctx).found
    assert "The name in your web address (“tellerbakery”) appears only in your web address" in found


@pytest.mark.parametrize("label, joined", [("tellerbakery", True), ("acmeplumbing", True), ("pacificcrestplumbing", True),
                                           ("classerica", False), ("lawdin", False), ("papira", False), ("bar", False)])
def test_run_together_domain_labels(label, joined):
    assert G.run_together(label) is joined


def test_one_word_domain_name_used_in_the_email_is_the_english_name():
    """Live regression: classerica.com (sales@classerica.com) and lawdin.co.il (office@lawdin.co.il) lost their
    English names, and with them alternateName and the 'קלסריקה (Classerica)' sentence."""
    snap = G.SiteSnapshot("https://lawdin.test/", home=page(
        "<html><head><title>עורך דין גירושין | עו\"ד אביטל חורף</title></head><body><h1>עו\"ד אביטל חורף</h1>"
        "<p>" + "ייעוץ משפטי בדיני משפחה. " * 60 + "</p><a href='mailto:office@lawdin.test'>מייל</a></body></html>",
        url="https://lawdin.test/"))
    snap.pages = [snap.home]
    ctx = G.build_context(snap)
    G.choose_profile(ctx)
    b = G.business_summary(ctx)
    assert b["name_en"] == "Lawdin" and "Lawdin" in b["aliases"]
    assert G.extract_facts(ctx).alt_name == "Lawdin" and '"alternateName": "Lawdin"' in G.build_schema_snippet(ctx)
    assert "Your English name “Lawdin” appears only in your web address and email address (office@lawdin.test)" in G.check_name_in_text(ctx).found


def test_english_name_is_spelled_as_the_site_writes_it():
    ctx = _teller("<p>Teller Bakery – Jerusalem since 1990</p>")
    b = G.business_summary(ctx)
    assert b["name_en"] == "Teller Bakery" and G.extract_facts(ctx).alt_name == "Teller Bakery"
    assert "Your English name “Teller Bakery” is in your page text" in G.check_name_in_text(ctx).found
    assert G.business_summary(_teller("<p>follow us: teller bakery on instagram</p>"))["name_en"] == ""


@pytest.mark.parametrize("city, he, en", [
    ("קיבוץ עין השלושה", "קיבוץ עין השלושה", "Kibbutz Ein HaShlosha"), ("עכו", "עכו", "Acre"),
    ("רעננה", "רעננה", "Ra'anana"), ("ת״א", "ת״א", "Tel Aviv"), ("ירושלים", "ירושלים", "Jerusalem"),
    ("Haifa", "חיפה", "Haifa"), ("Akko", "עכו", "Akko"), ("Sacramento", "", "Sacramento"),
    ("מושב בית זית", "מושב בית זית", ""), ("כפר לא ידוע", "כפר לא ידוע", ""), ("", "", ""),
])
def test_city_names_in_both_languages(city, he, en):
    """Live: Classerica's English response said 'קיבוץ עין השלושה'."""
    assert G.city_names(city) == (he, en)


def test_business_summary_has_the_city_in_both_languages():
    b = run("hebrew_clinic")[0].business
    assert b["city"] and b["city_he"] == b["city"] and b["city_en"] == G.CITY_EN[b["city"]]


def test_hebrew_place_list_folds_the_definite_article():
    assert G._he_in("הטקסט") == "בטקסט" and G._he_in("כותרות העמודים, הכותרות והטקסט") == "בכותרות העמודים, הכותרות והטקסט"


def test_business_facts_when_the_site_cannot_be_read():
    b = run("cloudflare_403", url="https://www.blocked-plumbing.test/")[0].business
    assert b["name"] == "" and b["category_he"] == "" and b["domain"]


def test_product_terms_count_menu_title_and_headings():
    snap = G.SiteSnapshot("https://ex.test/", home=page(
        "<html><head><title>Shoe Hub | Shoes and bags</title></head><body><h1>Shoe Hub</h1>"
        "<nav><a href='/shoes'>Shoes</a><a href='/kids'>Kids shoes</a><a href='/toys'>Toys</a></nav>"
        "<h2>Is it worth it?</h2><p>" + "words " * 300 + "</p></body></html>"))
    snap.pages = [snap.home]
    ctx = G.build_context(snap)
    G.choose_profile(ctx, "local_shop")
    assert G.product_terms(ctx) == [("נעליים", "shoe"), ("צעצועים", "toy")]
    assert G.business_category(ctx) == ("חנות נעליים וצעצועים", "shoe and toy shop")


def _restaurant(title: str, menu: list[str], headings: list[str]) -> G.Context:
    links = "".join(f"<a href='/p{n}'>{label}</a>" for n, label in enumerate(menu))
    heads = "".join(f"<h2>{h}</h2>" for h in headings)
    snap = G.SiteSnapshot("https://fish.test/", home=page(
        f"<html><head><title>{title}</title></head><body><nav>{links}</nav><h1>{title.split('|')[0]}</h1>{heads}"
        "<p>" + "מילים " * 300 + "</p></body></html>", url="https://fish.test/"))
    snap.pages = [snap.home]
    ctx = G.build_context(snap)
    G.choose_profile(ctx, "restaurant")
    return ctx


def test_fish_restaurant_is_not_a_wine_restaurant():
    """Live: uriburi.co.il, a famous fish and seafood restaurant in Acre, came out as 'מסעדת יינות'."""
    ctx = _restaurant("אורי בורי | מסעדת דגים ופירות ים", ["תפריט", "יינות", "רשימת יינות", "יין הבית"],
                      ["היינות שלנו", "יינות מהגליל"])
    assert G.product_terms(ctx) == [("דגים", "fish"), ("פירות ים", "seafood")]
    assert G.business_category(ctx) == ("מסעדת דגים ופירות ים", "fish and seafood restaurant")
    ctx = _restaurant("Uri's | Fresh fish", ["Menu", "Wines", "Wine list"], ["Our wines"])
    assert G.business_category(ctx) == ("מסעדת דגים", "fish restaurant")


def test_a_wine_bar_with_no_food_words_keeps_wine():
    ctx = _restaurant("בר יין | יינות מהעולם", ["יינות", "אירועים"], [])
    assert G.business_category(ctx) == ("מסעדת יינות", "wine restaurant")
    shop = _restaurant("Vino | Wines and cakes", ["Wines", "Cakes"], [])
    G.choose_profile(shop, "local_shop")                       # a shop sells wine: it isn't dropped
    assert ("יינות", "wine") in G.product_terms(shop)


# ---------------------------------------------------------------- Hebrew text

TEMPLATE_WORDS = {"your", "the", "our", "found", "page", "pages", "site", "isn't", "doesn't", "couldn't",
                  "can't", "don't", "number", "data"}
LATIN_SENTENCE = re.compile(r"[A-Za-z][A-Za-z'’]*(?:[ ,]+[A-Za-z][A-Za-z'’]*){3,}")   # 4+ English words in a row


def _fixture_results():
    for site in sorted(p.name for p in SITES.iterdir() if (p / "site.json").exists()):
        url = "https://www.blocked-plumbing.test/" if site == "cloudflare_403" else None
        yield site, run(site, url=url)[0]


def test_every_check_has_hebrew_text():
    for site, result in _fixture_results():
        for c in result.checks:
            assert c.he["title"] == G.TITLES_HE[c.id] and c.he["found"], (site, c.id)
            for key, en in (("why", c.why), ("fix", c.fix)):
                assert bool(c.he[key]) == bool(en), (site, c.id, key)
            for key in ("found", "why", "fix"):
                # English left in the Hebrew is only quoted site text (page titles, towns, opening hours),
                # never our own template sentences
                for run_ in LATIN_SENTENCE.findall(c.he[key]):
                    assert not TEMPLATE_WORDS & set(run_.lower().replace(",", " ").split()), (site, c.id, key, run_)
        assert len(result.notes_he) == len(result.notes)
        if result.problem:
            assert G.HEB_LETTER_RE.search(result.problem["message_he"])


def test_hebrew_phrases_for_errors_and_notes():
    assert G.he_phrase("We couldn't load https://x.test/: the site didn't answer within 15 seconds.") == \
        "לא הצלחנו לטעון את https://x.test/: האתר לא ענה תוך 15 שניות."
    assert G.he_phrase("returns HTTP 404 (page not found)") == "מחזיר HTTP 404 (העמוד לא נמצא)"
    assert G.he_phrase("https://a.test/ redirects to https://b.test/, so we checked that site.") == \
        "https://a.test/ מפנה אל https://b.test/, ולכן בדקנו את האתר הזה."
    assert G._he_list(["Googlebot", "Bingbot"]) == "Googlebot ו-Bingbot" and G._he_list(["א", "ב", "ג"]) == "א, ב וג"


def _one_of_each_ctx():
    body = "<p>" + "אנחנו מאפייה שכונתית ותיקה. " * 40 + "</p>"
    home = page("<html lang='he'><head><title>מאפייה</title></head><body><h1>מאפייה</h1>" + body +
                "<h3>האם יש משלוחים?</h3><p>כן, אנחנו שולחים לכל העיר, בכל יום חוץ משבת, ובדרך כלל ההזמנה מגיעה "
                "תוך שעתיים או שלוש מרגע שהיא יצאה מהמאפייה שלנו.</p><p>עוגת שמרים ב-49 ₪</p></body></html>",
                url="https://onebakery.test/")
    svc = page("<html><head><title>שירותים</title></head><body><h1>השירותים שלנו</h1>" + body + "</body></html>",
               url="https://onebakery.test/services")
    snap = G.SiteSnapshot("https://onebakery.test/", home=home)
    snap.pages = [home, svc]
    ctx = G.build_context(snap)
    G.choose_profile(ctx)
    return ctx


def test_counts_of_one_are_singular():
    """Live: 'נמצאו רק 1 שאלות עם תשובה'. One question, page or price gets the singular in both languages."""
    ctx = _one_of_each_ctx()
    faq, prices, services = G.check_faq(ctx), G.check_prices(ctx), G.check_services(ctx)
    assert faq.found.startswith("Only 1 question with an answer found ('האם יש משלוחים?')")
    assert faq.he["found"].startswith("נמצאה רק שאלה אחת עם תשובה ('האם יש משלוחים?')")
    assert prices.found == "1 price found (49 ₪)." and prices.he["found"] == "נמצא מחיר אחד (49 ₪)."
    assert services.found == "Services described on 1 page." and services.he["found"] == "השירותים מתוארים בעמוד אחד."
    assert (G.en_count(1, "page"), G.en_count(3, "page"), G.he_count(1, "עמוד", "עמודים", masc=True),
            G.he_count(1, "שאלה", "שאלות"), G.he_count(4, "שאלה", "שאלות")) == (
        "1 page", "3 pages", "עמוד אחד", "שאלה אחת", "4 שאלות")
