"""Offline tests for geo_seo.py.

Pages are built with geo_audit's real parse_page() and SiteSnapshot, so the checks see exactly what a
crawl would give them. PageSpeed answers are JSON fixtures in tests/fixtures/seo/ (shaped like the v5
API; psi_quota.json is a real anonymous-call answer from 2026-11-26), served by FakeSession.
"""

from __future__ import annotations

import io
import json
import string
import sys
from pathlib import Path

import pytest
import requests
from requests.structures import CaseInsensitiveDict

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import geo_audit as G  # noqa: E402
import geo_seo as S  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "seo"
SITE = "https://paper-shop.co.il"
HTML = {"Content-Type": "text/html; charset=utf-8"}
TITLE = "Wedding cakes in Haifa | Dana's Bakery"
DESC = "Dana's Bakery bakes wedding cakes, birthday cakes and fresh bread in Haifa, with delivery across the north."
TEXT = "Fresh bread and cakes baked every morning in our Haifa bakery. " * 20          # 220 words


@pytest.fixture(autouse=True)
def no_pagespeed_key(monkeypatch):
    monkeypatch.delenv("PAGESPEED_API_KEY", raising=False)


# ------------------------------------------------------------------ builders

def page(markup, url: str = SITE + "/", status: int = 200, headers: dict | None = None) -> G.Page:
    body = markup.encode("utf-8") if isinstance(markup, str) else markup
    return G.parse_page(url, status, headers or HTML, body)


def mk(path: str = "/", *, title: str | None = TITLE, desc: str | None = DESC, head: str = "", body: str | None = None,
       attrs: str = 'lang="en"', canonical: str | None = "self", headers: dict | None = None) -> G.Page:
    """A clean English page that passes the page checks, with the given parts changed."""
    url = SITE + path
    out = [f"<!DOCTYPE html><html {attrs}><head>"]
    if title is not None:
        out.append(f"<title>{title}</title>")
    if desc is not None:
        out.append(f'<meta name="description" content="{desc}">')
    if canonical:
        out.append(f'<link rel="canonical" href="{url if canonical == "self" else canonical}">')
    out.append(head + "</head><body>")
    out.append(body if body is not None else f"<h1>Cakes in Haifa</h1><h2>Our menu</h2><p>{TEXT}</p>")
    out.append("</body></html>")
    return page("".join(out), url, headers=headers)


def fixture_page(name: str, path: str = "/") -> G.Page:
    return page((FIX / name).read_bytes(), SITE + path)


def good_pages() -> list:
    return [fixture_page("good/home.html", "/"), fixture_page("good/about.html", "/about"),
            fixture_page("good/products.html", "/products")]


def snapshot(*pages, broken=(), errors=(), followed: int | None = None) -> G.SiteSnapshot:
    pages = list(pages)
    if followed is None:
        followed = len(pages) - 1 + len(broken) + len(errors)
    return G.SiteSnapshot(requested_url=pages[0].url, home=pages[0], normal_home=pages[0], pages=pages,
                          broken_links=list(broken), fetch_errors=list(errors), links_followed=followed)


def psi(name: str) -> dict:
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def run(*pages, lang: str = "en", pagespeed=None, **kw) -> dict:
    return S.seo_from_snapshot(snapshot(*pages, **kw), pagespeed=pagespeed, lang=lang)


def check(result: dict, cid: str) -> dict:
    return next(c for c in result["checks"] if c["id"] == cid)


def status(cid: str, *pages, **kw) -> str:
    return check(run(*pages, **kw), cid)["status"]


# --------------------------------------------------------------------- title

def test_title_pass():
    c = check(run(mk()), "title")
    assert c["status"] == "pass" and f"({len(TITLE)} characters)" in c["detail"] and c["fix"] == ""


@pytest.mark.parametrize("title", [None, "", "Home", "דף הבית", "Untitled", "Home | Welcome"])
def test_title_missing_or_generic_on_homepage_fails(title):
    c = check(run(mk(title=title)), "title")
    assert c["status"] == "fail" and c["fix"] and c["weight"] == S.WEIGHTS["title"]


@pytest.mark.parametrize("title, words", [("Cakes | Dana", "Short title"), ("x" * 70, "Long title"),
                                          ("Home | Dana's Bakery wedding cakes", "")])
def test_title_length(title, words):
    c = check(run(mk(title=title)), "title")
    assert c["status"] == ("warn" if words else "pass") and words in c["detail"]


def test_title_duplicate_and_missing_on_inner_page_warn():
    r = run(mk(), mk("/about"), mk("/contact", title=None))
    c = check(r, "title")
    assert c["status"] == "warn"
    assert "The same title is used on 2 pages: homepage, /about." in c["detail"]
    assert "No title on: /contact." in c["detail"]


# ---------------------------------------------------------------- description

def test_description_pass():
    c = check(run(mk(), mk("/about", title="About Dana's Bakery in Haifa", desc=DESC + " About us.")),
               "meta_description")
    assert c["status"] == "pass" and f"({len(DESC)} characters)" in c["detail"]


def test_description_missing_on_homepage_fails():
    assert status("meta_description", mk(desc=None)) == "fail"


@pytest.mark.parametrize("desc, words", [("Cakes in Haifa.", "Short description"),
                                         ("Cakes " * 30, "Long description")])
def test_description_length_warns(desc, words):
    c = check(run(mk(desc=desc)), "meta_description")
    assert c["status"] == "warn" and words in c["detail"]


def test_description_duplicate_and_missing_inner_warn():
    c = check(run(mk(), mk("/about", title="About us | Dana's Bakery Haifa"), mk("/menu", desc=None)),
              "meta_description")
    assert c["status"] == "warn" and "same description is used on 2 pages" in c["detail"]
    assert "No description on: /menu." in c["detail"]


# ------------------------------------------------------------------ headings

def test_headings_pass_and_h1_from_image_alt():
    assert check(run(mk()), "headings")["detail"] == "Each page has one main heading (H1). Homepage: “Cakes in Haifa”."
    logo_h1 = mk(body=f'<h1><img src="/logo.png" alt="Dana\'s Bakery"></h1><h2>Menu</h2><p>{TEXT}</p>')
    assert status("headings", logo_h1) == "pass"


def test_headings_no_h1_on_homepage_fails():
    c = check(run(mk(body=f"<h2>Menu</h2><p>{TEXT}</p>")), "headings")
    assert c["status"] == "fail" and "No main heading (H1) on: homepage." in c["detail"]
    assert status("headings", mk(body=f"<h1> </h1><p>{TEXT}</p>")) == "fail"        # an empty H1 doesn't count


@pytest.mark.parametrize("body, words", [
    (f"<h1>A</h1><h1>B</h1><p>{TEXT}</p>", "More than one H1"),
    (f"<h1>A</h1><h2>B</h2><h4>C</h4><p>{TEXT}</p>", "Heading levels are skipped"),
])
def test_headings_warn(body, words):
    c = check(run(mk(body=body)), "headings")
    assert c["status"] == "warn" and words in c["detail"]


def test_headings_inner_page_without_h1_warns():
    c = check(run(mk(), mk("/about", title="About | Dana's Bakery in Haifa", body=f"<p>{TEXT}</p>")), "headings")
    assert c["status"] == "warn" and "No main heading (H1) on: /about." in c["detail"]

# ----------------------------------------------------------------- canonical

def test_canonical_pass():
    assert check(run(mk(), mk("/about", title="About | Dana's Bakery Haifa")), "canonical")["detail"] == \
        "All 2 pages have a canonical tag pointing to your site."


@pytest.mark.parametrize("pages, words", [
    (lambda: [mk(canonical="https://other-site.example/")], "points to another website on: homepage"),
    (lambda: [mk(), mk("/about", canonical=SITE + "/")], "points to the homepage on: /about"),
])
def test_canonical_fail(pages, words):
    c = check(run(*pages()), "canonical")
    assert c["status"] == "fail" and words in c["detail"] and c["fix"]


@pytest.mark.parametrize("kw, words", [
    ({"canonical": None}, "No canonical tag on: homepage."),
    ({"canonical": "/"}, "isn't a full https:// address"),
    ({"canonical": "http://paper-shop.co.il/"}, "uses http:// instead of https://"),
    ({"head": '<link rel="canonical" href="https://paper-shop.co.il/b">'}, "Conflicting canonical tags"),
])
def test_canonical_warn(kw, words):
    c = check(run(mk(**kw)), "canonical")
    assert c["status"] == "warn" and words in c["detail"]


# ------------------------------------------------------------------ language

HEB_TEXT = "אנחנו מאפייה משפחתית בחיפה ואופים עוגות ולחם טרי בכל בוקר. " * 20


def he_page(attrs='lang="he" dir="rtl"', head="", path="/") -> G.Page:
    return mk(path, title="עוגות חתונה בחיפה | המאפייה של דנה", attrs=attrs, head=head,
              body=f"<h1>עוגות בחיפה</h1><p>{HEB_TEXT}</p>")


def test_language_pass_english_and_hebrew():
    assert check(run(mk()), "language")["detail"] == 'Language set to lang="en".'
    c = check(run(he_page()), "language")
    assert c["status"] == "pass" and 'dir="rtl"' in c["detail"]
    assert status("language", he_page(attrs='lang="he-IL"', head='')) == "warn"             # no dir="rtl"
    wrapper = mk(attrs='lang="he"', body=f'<div id="SITE" dir="rtl"><h1>עוגות</h1><p>{HEB_TEXT}</p></div>')
    assert status("language", wrapper) == "pass"                                             # rtl on the outer wrapper
    css = mk(attrs='lang="he"', head="<style>body{direction: rtl}</style>", body=f"<h1>עוגות</h1><p>{HEB_TEXT}</p>")
    assert status("language", css) == "pass"                                                 # Wix: rtl in the CSS
    blocks = mk(attrs='lang="he"', body=f'<div dir="ltr">EN</div><div dir="ltr">EN</div><div dir="rtl"><h1>עוגות</h1>'
                                        f'<p>{HEB_TEXT}</p></div>')
    assert status("language", blocks) == "pass"                                              # Wix: rtl per block
    sheet = mk(attrs='lang="he"', head='<link rel="stylesheet" href="/css/bootstrap.rtl.min.css">',
               body=f"<h1>עוגות</h1><p>{HEB_TEXT}</p>")
    assert status("language", sheet) == "pass"


@pytest.mark.parametrize("pg, words", [
    (lambda: mk(attrs=""), "page language (<html lang>) isn't set on: homepage"),
    (lambda: he_page(attrs='lang="en" dir="rtl"'), 'The text is in Hebrew but the page says lang="en"'),
    (lambda: mk(attrs='lang="he" dir="rtl"'), 'The text is in English but the page says lang="he"'),
    (lambda: he_page(attrs='lang="he"'), 'Hebrew pages without right-to-left direction'),
    (lambda: he_page(head='<link rel="alternate" hreflang="he_IL" href="https://paper-shop.co.il/">'
                          '<link rel="alternate" hreflang="il" href="https://paper-shop.co.il/il">'),
     "Invalid language codes in hreflang: he_IL, il."),
    (lambda: he_page(head='<link rel="alternate" hreflang="en" href="/en">'
                          '<link rel="alternate" hreflang="he" href="/">'), "hreflang links that aren't full addresses"),
    (lambda: he_page(head='<link rel="alternate" hreflang="en" href="https://paper-shop.co.il/en">'),
     "doesn't include the page itself"),
])
def test_language_warn(pg, words):
    c = check(run(pg()), "language")
    assert c["status"] == "warn" and words in c["detail"] and c["fix"]


def test_language_good_hreflang_passes():
    head = ('<link rel="alternate" hreflang="he" href="https://paper-shop.co.il/">'
            '<link rel="alternate" hreflang="en-US" href="https://paper-shop.co.il/en">'
            '<link rel="alternate" hreflang="x-default" href="https://paper-shop.co.il/">')
    assert status("language", he_page(head=head)) == "pass"


# -------------------------------------------------------------------- images

def imgs(*tags: str) -> str:
    return f"<h1>Cakes</h1><p>{TEXT}</p>" + "".join(tags)


def test_images_coverage():
    ok = imgs('<img src="/a.jpg" alt="Chocolate wedding cake">', '<img src="/b.jpg" alt="Our shop in Haifa">')
    c = check(run(mk(body=ok)), "images")
    assert c["status"] == "pass" and c["detail"] == "100% of your images have a description (alt text): 2 of 2."
    half = imgs('<img src="/a.jpg" alt="Chocolate cake">', '<img src="/b.jpg">')
    c = check(run(mk(body=half)), "images")
    assert c["status"] == "warn" and "Only 50%" in c["detail"] and "b.jpg" in c["detail"]
    bad = imgs('<img src="/a.jpg" alt="IMG_0042.jpg">', '<img src="/b.jpg" alt="">', '<img data-src="/c.jpg">')
    c = check(run(mk(body=bad)), "images")
    assert c["status"] == "fail" and "0 of 3" in c["detail"]


def test_images_skip_pixels_and_decoration_and_count_the_logo_once():
    body = imgs('<img src="/logo.png" alt="Dana\'s Bakery">', '<img src="/px.gif" width="1" height="1">',
                '<img src="/swirl.png" aria-hidden="true">', '<img src="/line.png" role="presentation">',
                '<img src="data:image/gif;base64,R0lGOD">')
    r = run(mk(body=body), mk("/about", title="About | Dana's Bakery Haifa", body=body))
    assert check(r, "images")["detail"] == "100% of your images have a description (alt text): 1 of 1."


def test_images_none_is_info_and_not_scored():
    c = check(run(mk()), "images")
    assert c["status"] == "info" and c["weight"] == 0 and c["fix"] == ""


# -------------------------------------------------------------------- social

OG = ('<meta property="og:title" content="Dana\'s Bakery">'
      '<meta property="og:description" content="Wedding cakes in Haifa">'
      '<meta property="og:image" content="https://paper-shop.co.il/share.jpg">')


def test_social_pass():
    c = check(run(mk(head=OG + '<meta name="twitter:card" content="summary_large_image">')), "social")
    assert c["status"] == "pass" and "Twitter/X card" in c["detail"]
    c = check(run(mk(head=OG.replace("property=", "name="))), "social")                     # name= is accepted
    assert c["status"] == "pass" and "Optional: add a twitter:card" in c["detail"]


def test_social_none_fails_and_partial_warns():
    assert check(run(mk()), "social")["status"] == "fail"
    c = check(run(mk(head='<meta property="og:title" content="Dana">')), "social")
    assert c["status"] == "warn" and "og:description, og:image, twitter:card" in c["detail"]
    c = check(run(mk(head=OG.replace("https://paper-shop.co.il/share.jpg", "/share.jpg"))), "social")
    assert c["status"] == "warn" and "og:image) isn't a full" in c["detail"]

# --------------------------------------------------------------------- links

def issue(path: str, status_code: int | None, label: str = "") -> G.FetchIssue:
    return G.FetchIssue(SITE + path, f"returns HTTP {status_code}", status_code, "menu link", label)


def test_links_pass_and_info():
    c = check(run(mk(), mk("/about", title="About | Dana's Bakery Haifa")), "links")
    assert c["status"] == "pass" and c["detail"] == "The internal link we followed works."
    c = check(run(mk(), followed=0), "links")
    assert c["status"] == "info" and c["weight"] == 0


def test_links_broken_warn_then_fail():
    c = check(run(mk(), broken=[issue("/about", 404, "About us")]), "links")
    assert c["status"] == "warn" and c["detail"] == "Broken internal links: “About us” (/about, HTTP 404)."
    c = check(run(mk(), broken=[issue("/about", 404)], errors=[issue("/shop", 500)]), "links")
    assert c["status"] == "fail" and "/shop (HTTP 500)" in c["detail"]
    timeout = G.FetchIssue(SITE + "/slow", "couldn't load: timeout", None, "menu link", "")
    assert check(run(mk(), errors=[timeout]), "links")["status"] == "info"     # not a broken link, just not checked


# -------------------------------------------------------------- robots meta

def test_robots_meta():
    assert check(run(mk()), "robots_meta")["status"] == "pass"
    c = check(run(mk(), mk("/about", title="About | Dana's Bakery Haifa",
                           head='<meta name="robots" content="noindex">')), "robots_meta")
    assert c["status"] == "fail" and "Hidden from Google (noindex) on: /about." in c["detail"]
    hidden = mk(headers={**HTML, "X-Robots-Tag": "noindex"})
    assert status("robots_meta", hidden) == "fail"
    c = check(run(mk(head='<meta name="robots" content="index, nofollow">')), "robots_meta")
    assert c["status"] == "warn" and "(nofollow) on: homepage" in c["detail"]


# ------------------------------------------------------------------- favicon

@pytest.mark.parametrize("head, expected", [
    ('<link rel="shortcut icon" href="/favicon.ico">', "pass"),
    ('<link rel="apple-touch-icon" href="/apple.png">', "pass"),
    ('<link rel="icon">', "warn"),                                         # no href
    ("", "warn"),
])
def test_favicon(head, expected):
    assert status("favicon", mk(head=head)) == expected


# ----------------------------------------------------------- structured data

LD = '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Bakery", "name": "Dana"}</script>'
BAD_LD = '<script type="application/ld+json">{"@type": "Bakery",, }</script>'


def test_structured_data():
    c = check(run(mk(head=LD), mk("/about", title="About | Dana's Bakery Haifa")), "structured_data")
    assert c["status"] == "pass" and c["detail"] == "Structured data found on 1 of 2 pages: Bakery."
    micro = mk(body=f'<div itemscope itemtype="https://schema.org/Bakery"><h1 itemprop="name">Dana</h1>'
                    f'<p>{TEXT}</p></div>')
    assert status("structured_data", micro) == "pass"
    assert check(run(mk()), "structured_data")["detail"] == "No structured data (schema.org) on the pages we checked."
    assert status("structured_data", mk()) == "warn"
    assert status("structured_data", mk(head=BAD_LD)) == "fail"
    c = check(run(mk(head=LD + BAD_LD)), "structured_data")
    assert c["status"] == "warn" and "1 structured-data block(s) have errors" in c["detail"]


# --------------------------------------------------------------- URL hygiene

def test_url_hygiene_pass():
    body = f'<h1>Cakes</h1><p>{TEXT}</p><a href="/about">About</a><a href="https://other.example/?id=3">x</a>'
    assert check(run(mk(body=body)), "url_hygiene")["detail"] == "Page addresses look clean."


@pytest.mark.parametrize("tag, words", [
    ('<a href="/' + "very-long-page-name-" * 6 + '">x</a>', "Very long addresses (over 100 characters): 1"),
    ('<a href="/?page_id=12">x</a>', "ID-style addresses (like ?page_id=12): 1, for example https://paper-shop.co.il/?page_id=12"),
])
def test_url_hygiene_warn(tag, words):
    r = run(mk(body=f"<h1>Cakes</h1><p>{TEXT}</p>{tag}"))
    c = check(r, "url_hygiene")
    assert c["status"] == "warn" and words in c["detail"] and c["fix"]
    assert check(r, "mixed_content")["status"] == "pass"


@pytest.mark.parametrize("tag, words", [
    ('<a href="http://paper-shop.co.il/about">x</a>', "insecure http:// version of your own pages: 1"),
    ('<img src="http://cdn.example/a.jpg" alt="cake">', "loaded over insecure http:// on secure pages: 1"),
    ('<link rel="stylesheet" href="http://cdn.example/a.css">', "loaded over insecure http://"),
])
def test_mixed_content_is_its_own_check(tag, words):
    """Live: flowriteplumbing.com's one image over http:// came out under 'Make page addresses short and clean'."""
    r = run(mk(body=f"<h1>Cakes</h1><p>{TEXT}</p>{tag}"))
    c = check(r, "mixed_content")
    assert c["status"] == "warn" and words in c["detail"] and "https://" in c["fix"]
    assert c["title"] == "Everything loaded over https" and "Not secure" in c["why"]
    hygiene = check(r, "url_hygiene")
    assert hygiene["status"] == "pass" and "http" not in hygiene["why"] + hygiene["detail"]
    he = check(run(mk(body=f"<h1>Cakes</h1><p>{TEXT}</p>{tag}"), lang="he"), "mixed_content")
    assert he["status"] == "warn" and he["title"] == "הכול נטען ב-https"


def test_url_hygiene_decodes_hebrew_before_measuring():
    slug = "%D7%A2%D7%95%D7%92%D7%95%D7%AA-%D7%97%D7%AA%D7%95%D7%A0%D7%94"        # עוגות-חתונה: 66 chars encoded
    assert status("url_hygiene", mk(body=f'<h1>x</h1><p>{TEXT}</p><a href="/{slug}">x</a>')) == "pass"


# -------------------------------------------------------------- thin content

def test_thin_content():
    c = check(run(mk()), "thin_content")
    assert c["status"] == "pass" and "homepage: 2" in c["detail"]
    thin = mk("/contact", title="Contact | Dana's Bakery Haifa", body="<h1>Contact</h1><p>Call us.</p>")
    c = check(run(mk(), mk("/about", title="About | Dana's Bakery Haifa"), thin), "thin_content")
    assert c["status"] == "warn" and "Little text (under 150 words) on: /contact." in c["detail"]
    assert status("thin_content", mk(body="<h1>Cakes</h1><p>Hello.</p>")) == "fail"


# ----------------------------------------------------- unreadable site, guards

def test_unreadable_site_marks_page_checks_unknown():
    snap = G.SiteSnapshot(requested_url=SITE + "/", home_error="We couldn't load it.")
    r = S.seo_from_snapshot(snap, lang="en")
    assert r["score"] is None and len(r["checks"]) == len(S.PAGE_CHECKS)
    assert {c["status"] for c in r["checks"]} == {"unknown"}
    assert r["checks"][0]["detail"] == "Not checked: we couldn't load the site."
    blocked = page("<html><head><title>Forbidden</title></head><body>No</body></html>", status=403)
    r = S.seo_from_snapshot(G.SiteSnapshot(requested_url=SITE + "/", home=blocked, normal_home=blocked), lang="he")
    assert r["checks"][0]["detail"] == "לא נבדק: האתר חסם את הביקור שלנו."


def test_one_broken_check_does_not_sink_the_rest(monkeypatch):
    def boom(snap, pages, lang):
        raise ValueError("odd page")
    monkeypatch.setattr(S, "PAGE_CHECKS", [("title", boom)] + S.PAGE_CHECKS[1:])
    r = run(mk())
    assert check(r, "title")["status"] == "unknown" and check(r, "headings")["status"] == "pass"

# ------------------------------------------------------------ PageSpeed parsing

def test_parse_pagespeed_with_field_data():
    ps = S.parse_pagespeed(psi("psi_field"), url=SITE + "/")
    assert ps["status"] == "ok" and ps["performance"] == 48 and ps["strategy"] == "mobile"
    assert ps["lighthouse_version"] == "12.8.2" and ps["final_url"] == SITE + "/"
    assert (ps["lab"]["lcp_ms"], ps["lab"]["cls"], ps["lab"]["tbt_ms"]) == (5212, 0.021, 412)
    assert ps["field"]["scope"] == "page" and ps["field"]["overall"] == "AVERAGE"
    assert ps["field"]["metrics"]["cls"] == {"value": 0.04, "category": "FAST"}            # CrUX sends CLS x 100
    assert ps["field"]["metrics"]["lcp_ms"] == {"value": 3100, "category": "AVERAGE"}
    # one per kind (modern-image-formats folds into images), passed / tiny / not-applicable audits left out
    assert [o["kind"] for o in ps["opportunities"]] == ["images", "render_blocking", "unused_js"]
    assert ps["opportunities"][0] == {"id": "uses-optimized-images", "kind": "images", "savings_ms": 2150,
                                      "title": "Efficiently encode images", "display": "Potential savings of 840 KiB"}
    # the same numbers under Google's own keys, for code that reads the raw API shape
    assert ps["lighthouseResult"]["categories"]["performance"]["score"] == 0.48
    assert ps["lighthouseResult"]["audits"]["largest-contentful-paint"]["displayValue"] == "5.2 s"
    assert ps["loadingExperience"]["metrics"]["INTERACTION_TO_NEXT_PAINT"] == {"percentile": 260, "category": "AVERAGE"}
    assert json.loads(json.dumps(ps)) == ps


def test_speed_checks_with_field_data():
    r = run(mk(), pagespeed=psi("psi_field"))
    assert check(r, "speed_score")["detail"] == ("Google's speed score on mobile: 48/100. Core Web Vitals for real "
                                                 "visitors (this page): not passed.")
    assert check(r, "speed_score")["status"] == "fail"
    lcp = check(r, "speed_lcp")
    assert lcp["status"] == "warn"                  # real visitors (3.1 s) decide, not the lab test (5.2 s)
    assert lcp["detail"] == ("Your site takes 5.2s to show the main content on mobile; aim for under 2.5s. Real "
                             "visitors (this page, Chrome data from the last 28 days): 3.1s, needs improvement.")
    assert check(r, "speed_cls")["status"] == "pass" and "0.04, good" in check(r, "speed_cls")["detail"]
    inp = check(r, "speed_inp")
    assert inp["status"] == "warn" and "wait about 260 ms" in inp["detail"]
    opp = check(r, "speed_opportunities")
    assert opp["status"] == "info" and opp["weight"] == 0
    assert opp["detail"] == ("Biggest wins: Large or old-format images (about 2.1s); Files that hold up the first "
                             "view (CSS/JavaScript) (about 1.2s); Unused JavaScript (about 0.8s).")
    assert opp["fix"].startswith("Work through this list from the top: 1. Compress images")


def test_speed_checks_lab_only_use_tbt_for_inp():
    ps = S.parse_pagespeed(psi("psi_lab_only"))
    assert ps["field"] is None and ps["performance"] == 93
    assert [(o["kind"], o["savings_ms"]) for o in ps["opportunities"]] == [("images", 650), ("render_blocking", 300),
                                                                           ("other", 150)]
    r = run(mk(), pagespeed=ps)
    assert check(r, "speed_score")["detail"].endswith("There's no real-visitor data for this site yet.")
    assert [check(r, c)["status"] for c in ("speed_score", "speed_lcp", "speed_cls", "speed_inp")] == \
        ["pass", "pass", "fail", "pass"]
    assert "Total Blocking Time" in check(r, "speed_inp")["detail"]
    assert "A new kind of speed tip (about 0.1s)" in check(r, "speed_opportunities")["detail"]


def test_field_data_for_the_whole_site():
    data = psi("psi_field")
    data["loadingExperience"]["origin_fallback"] = True
    assert "(your whole site, Chrome data" in check(run(mk(), pagespeed=data), "speed_lcp")["detail"]
    data = psi("psi_field")
    del data["loadingExperience"]["metrics"]                                 # no page data: the origin's is used
    ps = S.parse_pagespeed(data)
    assert ps["field"]["scope"] == "origin" and ps["field"]["metrics"]["lcp_ms"]["value"] == 2900
    inp = check(run(mk(), pagespeed=ps), "speed_inp")                       # no INP data: the lab TBT stands in
    assert inp["status"] == "warn" and "busy for 412 ms" in inp["detail"]


def test_core_web_vitals_pass_when_all_real_visitor_numbers_are_good():
    data = psi("psi_field")
    for m in data["loadingExperience"]["metrics"].values():
        m["category"] = "FAST"
    data["loadingExperience"]["metrics"]["LARGEST_CONTENTFUL_PAINT_MS"]["percentile"] = 2000
    data["loadingExperience"]["metrics"]["INTERACTION_TO_NEXT_PAINT"]["percentile"] = 150
    assert check(run(mk(), pagespeed=data), "speed_score")["detail"].endswith("(this page): passed.")


@pytest.mark.parametrize("name, http_status, error", [
    ("psi_quota", 429, "quota"), ("psi_lighthouse_error", 500, "lighthouse"), ("psi_bad_key", 400, "bad_key")])
def test_parse_pagespeed_errors(name, http_status, error):
    ps = S.parse_pagespeed(psi(name), http_status=http_status, url=SITE + "/")
    assert ps["status"] == "unknown" and ps["error"] == error and ps["http_status"] == http_status


@pytest.mark.parametrize("data, http_status, error", [
    ({"lighthouseResult": {"runtimeError": {"code": "NO_FCP", "message": "The page did not paint"},
                           "categories": {"performance": {"score": None}}, "audits": {}}}, 200, "lighthouse"),
    ({}, 200, "no_data"),
    ([], 200, "bad_response"),
    ({}, 503, "http_503"),
])
def test_parse_pagespeed_odd_answers(data, http_status, error):
    assert S.parse_pagespeed(data, http_status=http_status)["error"] == error


def test_quota_gives_one_unknown_speed_check_that_is_not_scored():
    r = run(mk(), pagespeed=psi("psi_quota"))
    speed = [c for c in r["checks"] if c["id"].startswith("speed")]
    assert [(c["id"], c["status"]) for c in speed] == [("speed_score", "unknown")]
    assert speed[0]["detail"] == "Google's speed test didn't give a result: Google's daily limit for speed tests was reached."
    assert speed[0]["fix"].startswith("Try again later")
    assert r["score"] == run(mk())["score"]


def test_seo_from_snapshot_accepts_raw_answers_and_caller_errors():
    r = run(mk(), pagespeed=psi("psi_field"))                    # the raw API answer, not yet parsed
    assert r["pagespeed"]["status"] == "ok" and r["pagespeed"]["performance"] == 48
    r = run(mk(), pagespeed={"error": "TimeoutError"})          # what a caller's own timeout looks like
    assert r["pagespeed"]["error"] == "timeout" and check(r, "speed_score")["status"] == "unknown"
    r = run(mk())
    assert r["pagespeed"] is None and not [c for c in r["checks"] if c["id"].startswith("speed")]

# ---------------------------------------------------------------- fake network

GOOD_SITE = {SITE + "/": "good/home.html", SITE + "/about": "good/about.html", SITE + "/products": "good/products.html"}


class FakeSession:
    """requests.Session stand-in: fixture pages for the site, a fixture answer (or an exception) for PageSpeed."""

    def __init__(self, routes: dict | None = None, psi_body=None, psi_status: int = 200, exc: Exception | None = None):
        self.routes = GOOD_SITE if routes is None else routes
        self.psi_body, self.psi_status, self.exc = psi_body, psi_status, exc
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True, stream=False, **kw):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        if url == S.PSI_ENDPOINT:
            if self.exc:
                raise self.exc
            body = self.psi_body if isinstance(self.psi_body, bytes) else json.dumps(self.psi_body).encode()
            return self._response(url, self.psi_status, body, "application/json; charset=UTF-8")
        name = self.routes.get(url)
        if name is None:
            return self._response(url, 404, b"<html><head><title>Not found</title></head><body>Gone</body></html>",
                                  "text/html")
        return self._response(url, 200, (FIX / name).read_bytes(), "text/html; charset=utf-8")

    @staticmethod
    def _response(url: str, status_code: int, body: bytes, ctype: str) -> requests.Response:
        r = requests.models.Response()
        r.status_code, r.url = status_code, url
        r.headers = CaseInsensitiveDict({"Content-Type": ctype})
        r.raw = io.BytesIO(body)
        r.encoding = "utf-8"
        return r

    def psi_calls(self) -> list[dict]:
        return [c for c in self.calls if c["url"] == S.PSI_ENDPOINT]


# ----------------------------------------------------------- fetch_pagespeed

def test_fetch_pagespeed_request_and_answer():
    s = FakeSession(psi_body=psi("psi_field"))
    ps = S.fetch_pagespeed(SITE + "/", session=s)
    call = s.psi_calls()[0]
    assert call["params"] == [("url", SITE + "/"), ("strategy", "mobile"), ("category", "performance")]
    assert call["timeout"] == S.PSI_TIMEOUT == 60
    assert ps["status"] == "ok" and ps["performance"] == 48 and ps["url"] == SITE + "/"


def test_fetch_pagespeed_sends_the_key_but_never_returns_it(monkeypatch):
    s = FakeSession(psi_body=psi("psi_quota"), psi_status=429)
    ps = S.fetch_pagespeed(SITE + "/", strategy="desktop", key="SECRET-KEY-123", session=s)
    assert ("key", "SECRET-KEY-123") in s.psi_calls()[0]["params"] and ("strategy", "desktop") in s.psi_calls()[0]["params"]
    assert ps == {**ps, "status": "unknown", "error": "quota", "http_status": 429, "strategy": "desktop"}
    assert "SECRET-KEY-123" not in json.dumps(ps)
    s = FakeSession(psi_body={"error": {"code": 400, "message": "API key SECRET-KEY-123 not valid."}}, psi_status=400)
    ps = S.fetch_pagespeed(SITE + "/", key="SECRET-KEY-123", session=s)
    assert ps["error"] == "bad_key" and "SECRET-KEY-123" not in json.dumps(ps)
    monkeypatch.setenv("PAGESPEED_API_KEY", "ENV-KEY-456")
    s = FakeSession(psi_body=psi("psi_field"))
    S.fetch_pagespeed(SITE + "/", session=s)
    assert ("key", "ENV-KEY-456") in s.psi_calls()[0]["params"]


@pytest.mark.parametrize("exc, error", [
    (requests.exceptions.ReadTimeout("read timed out"), "timeout"),
    (requests.exceptions.ConnectionError("https://www.googleapis.com/x?url=a&key=SECRET-KEY-123 failed"), "network"),
    (RuntimeError("anything else"), "network"),
])
def test_fetch_pagespeed_never_raises(exc, error):
    ps = S.fetch_pagespeed(SITE + "/", key="SECRET-KEY-123", session=FakeSession(exc=exc))
    assert ps["status"] == "unknown" and ps["error"] == error and "SECRET-KEY-123" not in json.dumps(ps)


def test_fetch_pagespeed_answer_that_is_not_json():
    ps = S.fetch_pagespeed(SITE + "/", session=FakeSession(psi_body=b"<html>Bad gateway</html>", psi_status=502))
    assert ps["status"] == "unknown" and ps["error"] == "bad_response" and ps["http_status"] == 502


# --------------------------------------------------------------------- score

def test_score_math():
    checks = [{"status": "pass", "weight": 3}, {"status": "warn", "weight": 2}, {"status": "fail", "weight": 1},
              {"status": "info", "weight": 0}, {"status": "unknown", "weight": 5}]
    assert S.score(checks) == 67                                    # (3 + 1 + 0) / 6
    assert S.score([{"status": "unknown", "weight": 3}, {"status": "info", "weight": 0}]) is None
    assert S.score([]) is None


def test_good_and_bad_fixture_sites():
    good = run(*good_pages())
    assert good["score"] == 100 and {c["status"] for c in good["checks"]} == {"pass"}
    assert run(*good_pages(), pagespeed=psi("psi_quota"))["score"] == 100        # unknown speed isn't scored
    assert run(*good_pages(), pagespeed=psi("psi_field"))["score"] == 86         # 27.5 of 32 weighted points
    bad = run(fixture_page("bad/home.html"), broken=[issue("/about", 404, "אודות")])
    assert {c["id"]: c["status"] for c in bad["checks"]} == {
        "title": "fail", "meta_description": "fail", "headings": "fail", "canonical": "fail", "language": "warn",
        "images": "fail", "social": "fail", "links": "warn", "robots_meta": "fail", "favicon": "warn",
        "structured_data": "fail", "url_hygiene": "warn", "mixed_content": "warn", "thin_content": "fail"}
    assert bad["score"] == 12                                       # 3 of 25 weighted points
    hygiene, mixed = check(bad, "url_hygiene")["detail"], check(bad, "mixed_content")["detail"]
    assert all(w in hygiene for w in ("Very long", "ID-style")) and "http://" not in hygiene
    assert all(w in mixed for w in ("insecure http:// version", "Images or scripts"))


CLASSERICA_WORDS = ("binder", "/binders", "קלסר", "Dana", "דנה")


def _fixes(result: dict) -> str:
    return " ".join(c["fix"] for c in result["checks"])


def test_fix_examples_never_name_another_business():
    """Live: a Sacramento plumber's plan said 'Office binders made in Israel' and '/binders'."""
    bad = fixture_page("bad/home.html")
    for lang in ("en", "he"):
        text = _fixes(run(bad, lang=lang))
        assert "{ex_" not in text and not any(w in text for w in CLASSERICA_WORDS), lang
    en = _fixes(run(bad, lang="en"))
    assert "“[your main service] in [your city]”" in en and "/services instead of /?page_id=123" in en


def test_fix_examples_are_built_from_the_business():
    plumber = {"name": "Flowrite Plumbing", "name_en": "Flowrite Plumbing", "category_he": "אינסטלטור",
               "category_en": "plumber", "city": "Sacramento", "products_en": ["plumbing"]}
    snap = snapshot(fixture_page("bad/home.html"))
    en = _fixes(S.seo_from_snapshot(snap, lang="en", business=plumber))
    assert "“Plumber in Sacramento | Flowrite Plumbing”" in en and "“Plumber in Sacramento”" in en
    assert "“Flowrite Plumbing logo”" in en and "/plumbing instead of /?page_id=123" in en
    he = _fixes(S.seo_from_snapshot(snap, lang="he", business=plumber))
    assert "„אינסטלטור”" in he and "Sacramento" not in he and "„הלוגו של Flowrite Plumbing”" in he
    shop = {"name": "קלסריקה", "name_he": "קלסריקה", "category_he": "יצרן קלסרים", "category_en": "binder manufacturer",
            "city_he": "קיבוץ עין השלושה", "city_en": "Kibbutz Ein HaShlosha", "products_en": ["office supplies"]}
    he = _fixes(S.seo_from_snapshot(snap, lang="he", business=shop))
    assert "„יצרן קלסרים בקיבוץ עין השלושה | קלסריקה”" in he and "/office-supplies" in he
    en = _fixes(S.seo_from_snapshot(snap, lang="en", business=shop))
    assert "“Binder manufacturer in Kibbutz Ein HaShlosha | [business name]”" in en and "קלסריקה" not in en


# ----------------------------------------------------------------- bilingual

def placeholders(s: str) -> set:
    return {name for _, name, _, _ in string.Formatter().parse(s) if name}


def test_hebrew_and_english_have_the_same_keys_and_placeholders():
    assert set(S.HE) == set(S.EN)
    for key in S.EN:
        assert placeholders(S.HE[key]) == placeholders(S.EN[key]), key
    for cid in S.WEIGHTS:
        assert all(f"{p}.{cid}" in S.EN for p in ("t", "w", "f")), cid
    assert all(f"op.{k}.{part}" in S.EN for k in S.OPP_KINDS for part in ("label", "fix"))


def test_both_languages_give_the_same_verdicts_and_hebrew_reads_as_hebrew():
    kw = {"pagespeed": psi("psi_field"), "broken": [issue("/about", 404, "About")]}
    he, en = run(fixture_page("bad/home.html"), lang="he", **kw), run(fixture_page("bad/home.html"), lang="en", **kw)
    assert [(c["id"], c["status"], c["weight"]) for c in he["checks"]] == \
           [(c["id"], c["status"], c["weight"]) for c in en["checks"]]
    assert (he["score"], he["lang"], en["lang"]) == (en["score"], "he", "en")
    for c in he["checks"]:
        for part in ("title", "detail", "why", "fix"):
            assert not c[part] or S.HEB_RE.search(c[part]), (c["id"], part)
    for c in en["checks"]:
        assert not any(S.HEB_RE.search(c[part]) for part in ("title", "why", "fix")), c["id"]


def test_hebrew_is_the_default_language():
    snap = snapshot(mk())
    assert S.seo_from_snapshot(snap)["lang"] == "he" and S.seo_from_snapshot(snap, lang="fr")["lang"] == "he"
    assert S.seo_from_snapshot(snap)["checks"][0]["title"] == "כותרות העמודים (תגית title)"

# ---------------------------------------------------------- seo_audit and CLI

SPEED_IDS = ["speed_score", "speed_lcp", "speed_cls", "speed_inp", "speed_opportunities"]


def test_seo_audit_crawls_with_geo_audit_and_runs_pagespeed():
    s = FakeSession(psi_body=psi("psi_field"))
    r = S.seo_audit("paper-shop.co.il", session=s, lang="en")
    assert [c["id"] for c in r["checks"]] == [cid for cid, _ in S.PAGE_CHECKS] + SPEED_IDS
    assert {c["status"] for c in r["checks"] if not c["id"].startswith("speed")} == {"pass"}
    assert "All 2 internal links we followed work." == check(r, "links")["detail"]
    assert s.psi_calls()[0]["params"][0] == ("url", SITE + "/") and r["pagespeed"]["performance"] == 48
    assert r["score"] == 86 and r["lang"] == "en"
    assert json.loads(json.dumps(r, ensure_ascii=False)) == r


def test_seo_audit_without_pagespeed_and_with_few_pages():
    s = FakeSession()
    r = S.seo_audit(SITE, session=s, run_pagespeed=False, max_pages=2, lang="en")
    assert r["pagespeed"] is None and not s.psi_calls()
    assert not [c for c in r["checks"] if c["id"].startswith("speed")]
    assert "The internal link we followed works." == check(r, "links")["detail"]


def test_seo_audit_rejects_what_is_not_a_web_address():
    with pytest.raises(G.AuditError):
        S.seo_audit("notaurl", session=FakeSession())


def test_cli_english_with_json(tmp_path, capsys):
    out = tmp_path / "seo.json"
    s = FakeSession(psi_body=psi("psi_quota"), psi_status=429)
    assert S.main([SITE, "--lang", "en", "--json", str(out)], session=s) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("SEO score: 100/100") and f"Saved: {out}" in printed
    assert "[?] Mobile speed score (PageSpeed)" in printed and "What to do: Try again later" in printed
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["lang"] == "en" and data["pagespeed"]["error"] == "quota" and len(data["checks"]) == 15


def test_cli_hebrew_by_default_and_no_pagespeed(capsys):
    s = FakeSession()
    assert S.main([SITE, "--no-pagespeed"], session=s) == 0
    assert capsys.readouterr().out.startswith("ציון SEO: 100/100") and not s.psi_calls()


def test_cli_problems_first(capsys):
    s = FakeSession(routes={SITE + "/": "bad/home.html"})
    assert S.main([SITE, "--no-pagespeed", "--lang", "en"], session=s) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[")]
    assert lines[0].startswith("[✗]") and lines[-1].startswith(("[!]", "[✓]", "[i]"))


def test_cli_bad_address(capsys):
    assert S.main(["notaurl"], session=FakeSession()) == 2
    assert "Error:" in capsys.readouterr().err


def test_cli_on_a_cp1252_console(monkeypatch):
    console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", console)
    assert S.main([SITE, "--no-pagespeed"], session=FakeSession()) == 0
    console.flush()
    assert "ציון SEO".encode("utf-8") in console.buffer.getvalue()


@pytest.mark.parametrize("lang", ["en", "he"])
def test_placeholder_site_has_no_seo_score(lang):
    """Live: pacificcrestplumbing.com ('Launching Soon') got SEO 61, which reads as decent for a placeholder."""
    home = mk(title="Launching Soon", body="<h1>Launching Soon</h1><p>Our new website is coming soon.</p>")
    assert G.site_problem(snapshot(home))["kind"] == "placeholder"
    out = run(home, lang=lang, pagespeed=psi("psi_field"))
    assert out["score"] is None and out["checks"]
    assert run(*good_pages(), lang=lang)["score"] is not None


@pytest.mark.parametrize("lang, canonical, robots", [
    ("en", "The page we checked has a canonical tag", "We checked 1 page; it isn't hidden from Google."),
    ("he", "בעמוד שבדקנו יש תגית canonical", "בדקנו עמוד אחד, והוא לא מוסתר מגוגל.")])
def test_one_page_is_singular(lang, canonical, robots):
    """'All 1 pages' / 'בדקנו 1 עמודים' read badly: one page or link gets its own sentence."""
    r = run(mk(), lang=lang)
    assert check(r, "canonical")["detail"].startswith(canonical) and check(r, "robots_meta")["detail"] == robots
    assert check(run(mk(), mk("/about"), lang=lang), "robots_meta")["detail"] in (
        "We checked 2 pages; none is hidden from Google.", "בדקנו 2 עמודים, ואף אחד מהם לא מוסתר מגוגל.")
