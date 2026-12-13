#!/usr/bin/env python3
"""
SEO insights for small-business websites - proof of concept
===========================================================
Shows a business owner how their site looks to search engines (classic SEO and speed) and gives
one short, plain-language fix per problem, in Hebrew (the default) or English.

Usage:
    python geo_seo.py https://your-business.co.il
    python geo_seo.py your-business.co.il --lang en --no-pagespeed --json seo.json

How it works:
    geo_audit.crawl(url)            -> SiteSnapshot   all site I/O (the same crawl the GEO audit uses)
    fetch_pagespeed(url)            -> dict           one PageSpeed Insights API call; never raises
    seo_from_snapshot(snap, pagespeed=..., lang=...)  pure: the checks, the score and the texts
    seo_audit(url)                                    crawl + PageSpeed (in parallel) + checks

Result:
    {"score": 0-100 or None,
     "checks": [{"id", "status", "title", "detail", "why", "fix", "weight"}],
     "pagespeed": the fetch_pagespeed() dict or None,
     "lang": "he" | "en"}
    status is pass | warn | fail | info | unknown. info and unknown checks don't count in the score.

PageSpeed: Google gives callers without an API key no daily quota (checked 2026-11-26: HTTP 429,
limit 0), so set PAGESPEED_API_KEY. The key is sent only to Google and is never printed or stored.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

import requests

import geo_audit as G

PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
PSI_TIMEOUT = 60
LANGS = ("he", "en")

TITLE_MIN, TITLE_MAX = 30, 60
DESC_MIN, DESC_MAX = 70, 160
THIN_WORDS = 150               # fewer visible words than this = thin page
LONG_URL = 100                 # characters, after decoding %D7%... Hebrew letters
ALT_PASS, ALT_WARN = 90, 50    # % of images with alt text
MAX_LISTED = 4                 # pages named in one sentence before "and N more"

# (good up to, poor above) - Core Web Vitals bands from web.dev; TBT bands from Lighthouse (mobile)
LCP_MS = (2500, 4000)
CLS = (0.1, 0.25)
INP_MS = (200, 500)
TBT_MS = (200, 600)
PERF = (90, 50)                # pass at 90+, fail under 50

WEIGHTS = {
    "title": 3, "meta_description": 2, "headings": 2, "canonical": 2, "language": 1, "images": 2,
    "social": 1, "links": 2, "robots_meta": 3, "favicon": 1, "structured_data": 2, "url_hygiene": 1,
    "mixed_content": 1, "thin_content": 2, "speed_score": 3, "speed_lcp": 2, "speed_cls": 1, "speed_inp": 1,
    "speed_opportunities": 0,
}
POINTS = {"pass": 1.0, "warn": 0.5, "fail": 0.0}
CATEGORY_STATUS = {"FAST": "pass", "AVERAGE": "warn", "SLOW": "fail"}

# query parameters that make an address an "ugly" ID address (?page_id=12, ?p=5, session ids)
ID_PARAMS = {"p", "page_id", "id", "cat", "option", "itemid", "view", "sessionid", "sid", "phpsessid",
             "jsessionid", "product_id", "category_id"}

# Lighthouse audits (legacy opportunities and the newer "insights") -> one plain-language kind
AUDIT_KIND = {
    "uses-optimized-images": "images", "modern-image-formats": "images", "uses-responsive-images": "images",
    "offscreen-images": "images", "efficient-animated-content": "images", "image-delivery-insight": "images",
    "render-blocking-resources": "render_blocking", "render-blocking-insight": "render_blocking",
    "unused-javascript": "unused_js", "unused-css-rules": "unused_css", "unminified-css": "unused_css",
    "server-response-time": "server", "document-latency-insight": "server",
    "redirects": "redirects", "uses-text-compression": "compression",
    "uses-long-cache-ttl": "cache", "cache-insight": "cache",
    "font-display": "fonts", "font-display-insight": "fonts",
    "third-party-summary": "third_party", "third-parties-insight": "third_party",
    "unminified-javascript": "javascript", "legacy-javascript": "javascript",
    "legacy-javascript-insight": "javascript", "duplicated-javascript": "javascript",
    "duplicated-javascript-insight": "javascript", "bootup-time": "javascript",
    "mainthread-work-breakdown": "javascript",
    "lcp-discovery-insight": "lcp", "prioritize-lcp-image": "lcp", "lcp-lazy-loaded": "lcp",
    "lcp-breakdown-insight": "lcp", "lcp-phases-insight": "lcp",
    "dom-size": "dom", "dom-size-insight": "dom",
}
OPP_KINDS = ("images", "render_blocking", "unused_js", "unused_css", "server", "redirects", "compression",
             "cache", "fonts", "third_party", "javascript", "lcp", "dom", "other")
LAB_AUDITS = {"largest-contentful-paint": "lcp_ms", "cumulative-layout-shift": "cls",
              "total-blocking-time": "tbt_ms", "first-contentful-paint": "fcp_ms", "speed-index": "si_ms"}
FIELD_METRICS = {"LARGEST_CONTENTFUL_PAINT_MS": "lcp_ms", "CUMULATIVE_LAYOUT_SHIFT_SCORE": "cls",
                 "INTERACTION_TO_NEXT_PAINT": "inp_ms", "FIRST_CONTENTFUL_PAINT_MS": "fcp_ms",
                 "EXPERIMENTAL_TIME_TO_FIRST_BYTE": "ttfb_ms"}

# ------------------------------------------------------------------------ texts
# One dict per language with the same keys and the same {placeholders} (tests check both).
# t.* = check title, w.* = why it matters, f.* = the fix, op.* = PageSpeed opportunities.

EN = {
    "home": "homepage", "and_more": " and {n} more", "words": "{page}: {n} words",
    "not_checked": "Not checked: {reason}.",
    "reason.unreachable": "we couldn't load the site", "reason.blocked": "the site turned our visit away",
    "reason.challenge": "the site showed a bot check instead of its content",
    "reason.error": "something went wrong in this check",
    "cli.score": "SEO score: {score}/100", "cli.no_score": "SEO score: not enough data",
    "cli.fix": "What to do", "cli.saved": "Saved: {path}",
    "cat.FAST": "good", "cat.AVERAGE": "needs improvement", "cat.SLOW": "poor",
    "scope.page": "this page", "scope.origin": "your whole site",

    "t.title": "Page titles (title tag)", "t.meta_description": "Page descriptions (meta description)",
    "t.headings": "Main heading (H1) and heading order", "t.canonical": "Canonical address (canonical tag)",
    "t.language": "Page language and direction (lang, dir, hreflang)", "t.images": "Image descriptions (alt text)",
    "t.social": "Link preview on WhatsApp and social media (Open Graph)", "t.links": "Broken internal links",
    "t.robots_meta": "Pages hidden from Google (noindex / nofollow)", "t.favicon": "Site icon (favicon)",
    "t.structured_data": "Structured data (schema.org)", "t.url_hygiene": "Clean page addresses (URLs)",
    "t.mixed_content": "Everything loaded over https",
    "t.thin_content": "Enough text on each page", "t.speed_score": "Mobile speed score (PageSpeed)",
    "t.speed_lcp": "Time to show the main content (LCP)", "t.speed_cls": "Layout jumping while loading (CLS)",
    "t.speed_inp": "Response to taps (INP)", "t.speed_opportunities": "What slows the page down most",

    "w.title": "The title is the blue headline people click in Google, and the first thing search and AI tools "
               "read about a page.",
    "w.meta_description": "Google often shows it under your title in the results. A clear description gets more clicks.",
    "w.headings": "The H1 tells Google what the page is about; headings in order make the page easy to scan.",
    "w.canonical": "It tells Google which address is the real one, so copies of a page don't split its ranking.",
    "w.language": "The right language and direction help Google show the page to Hebrew searchers and display it properly.",
    "w.images": "Google can't see pictures. Alt text tells it (and screen readers) what each image shows, and helps "
                "you appear in image search.",
    "w.social": "These tags decide the title, text and picture people see when your link is shared on WhatsApp, "
                "Facebook or LinkedIn.",
    "w.links": "Links to missing pages frustrate visitors and waste Google's visits to your site.",
    "w.robots_meta": "A noindex page doesn't appear in Google at all. The setting is sometimes left on by mistake "
                     "after the site was built.",
    "w.favicon": "Google shows the icon next to your site in mobile results; without it your result looks less trustworthy.",
    "w.structured_data": "Structured data gives Google and AI tools the facts (name, address, products) in a form "
                         "they can read reliably.",
    "w.url_hygiene": "Short, clear addresses are easier to share and trust, and they tell people and search tools "
                     "what a page is about.",
    "w.mixed_content": "On a secure (https) page, images, scripts or links over insecure http:// can be blocked by "
                       "the browser or bring up a 'Not secure' warning, which makes the site look less trustworthy.",
    "w.thin_content": "Pages with very little text rarely rank: Google needs words to understand what you offer.",
    "w.speed_score": "Slow sites lose visitors, and speed (Core Web Vitals) is part of how Google ranks pages.",
    "w.speed_lcp": "Most visitors leave if the page stays blank for more than a few seconds.",
    "w.speed_cls": "When buttons jump while the page loads, people tap the wrong thing.",
    "w.speed_inp": "If the page reacts slowly to a tap, visitors think it's broken.",
    "w.speed_opportunities": "Fixing the biggest items first gives the most speed for the effort.",

    "f.title": "Give every page its own title of about 30-60 characters: what the page offers, then the business "
               "name. For example: “{ex_title}”. It's in each page's SEO settings.",
    "f.meta_description": "Write a 1-2 sentence description for each page (about 70-160 characters): what you offer, "
                          "where, and a reason to get in touch. It's in each page's SEO settings.",
    "f.headings": "Give each page exactly one H1 that says what the page is about (for example “{ex_h1}”). Use H2 for sections and H3 inside them, without skipping levels.",
    "f.canonical": "Turn on canonical tags in your site's SEO settings (most builders and SEO plugins do it "
                   "automatically): each page should point to its own full https:// address on your site.",
    "f.language": "Set <html lang=\"he\" dir=\"rtl\"> on Hebrew pages (lang=\"en\" on English ones); in most builders "
                  "this follows the site language setting. Mark language versions with hreflang codes such as he "
                  "and en, with full addresses, including the page itself.",
    "f.images": "Add a short alt text to each image saying what it shows (for example “{ex_alt}”). In "
                "most builders it's in the image settings, under “alt text”.",
    "f.social": "Set a share title, description and image (1200×630 pixels) in your site's SEO or social-sharing "
                "settings, and add twitter:card with the value summary_large_image.",
    "f.links": "Fix these links in your menu or pages, point them to a page that exists, or set up a 301 redirect "
               "from the old address.",
    "f.robots_meta": "Remove noindex/nofollow from these pages: in the page's SEO settings, turn on “Let search "
                     "engines index this page”.",
    "f.favicon": "Upload a square site icon (at least 48×48 pixels, for example your logo) in your site settings.",
    "f.structured_data": "Add schema.org JSON-LD for your business (Organization or LocalBusiness with name, logo, "
                         "phone and address) and fix any block with errors. Check it with Google's Rich Results Test.",
    "f.url_hygiene": "Use short, readable page addresses (for example {ex_slug} instead of /?page_id=123). The "
                     "address is in each page's SEO settings; when you change one, set up a 301 redirect from the old "
                     "address.",
    "f.mixed_content": "Change these addresses from http:// to https://: insert the image or script again with its "
                       "https:// address (or upload it again), and update links to your own pages. On WordPress, a "
                       "search-and-replace of http://your-domain with https://your-domain fixes old links in one go.",
    "f.thin_content": "Add useful text to the thin pages: what you offer, for whom, where, prices or price ranges, "
                      "and common questions. Aim for at least 300 words on key pages.",
    "f.speed_score": "Start with the items under “What slows the page down most”. Usually: compress big images, "
                     "remove apps and plugins you don't use, and avoid heavy sliders and pop-ups on the first screen.",
    "f.speed_lcp": "Make the top of the page light: one compressed image (WebP, under about 200 KB) instead of a "
                   "video or slider, and fewer scripts that load before it.",
    "f.speed_cls": "Reserve space for images, banners and embeds (set their width and height), and don't push "
                   "content down with late pop-ups or cookie bars.",
    "f.speed_inp": "Remove scripts and apps you don't need (chat widgets, trackers, extra plugins) and avoid heavy "
                   "effects that run while the page loads.",
    "f.speed_opportunities": "Work through this list from the top:",
    "f.speed_unknown": "Try again later, or test the page yourself at pagespeed.web.dev.",

    "title.ok": "Homepage title: “{title}” ({n} characters).",
    "title.missing": "No title on: {pages}.",
    "title.generic": "The title “{title}” doesn't say what you do ({pages}).",
    "title.short": "Short title (under {min} characters) on: {pages}.",
    "title.long": "Long title (over {max} characters, Google cuts it off) on: {pages}.",
    "title.dup": "The same title is used on {n} pages: {pages}.",
    "desc.ok": "Homepage description ({n} characters): “{desc}”",
    "desc.missing": "No description on: {pages}.",
    "desc.short": "Short description (under {min} characters) on: {pages}.",
    "desc.long": "Long description (over {max} characters, Google cuts it off) on: {pages}.",
    "desc.dup": "The same description is used on {n} pages: {pages}.",
    "h.ok": "Each page has one main heading (H1). Homepage: “{h1}”.",
    "h.none": "No main heading (H1) on: {pages}.",
    "h.many": "More than one H1 on: {pages}.",
    "h.skip": "Heading levels are skipped (for example H2 straight to H4) on: {pages}.",
    "c.ok": "All {n} pages have a canonical tag pointing to your site.",
    "c.ok1": "The page we checked has a canonical tag pointing to your site.",
    "c.missing": "No canonical tag on: {pages}.",
    "c.relative": "The canonical address isn't a full https:// address on: {pages}.",
    "c.other_site": "The canonical tag points to another website on: {pages}. Google may credit that site instead.",
    "c.to_home": "The canonical tag points to the homepage on: {pages}, so Google may leave these pages out.",
    "c.multiple": "Conflicting canonical tags on: {pages}.",
    "c.http": "The canonical address uses http:// instead of https:// on: {pages}.",
    "l.ok": "Language set to lang=\"{code}\".",
    "l.ok_rtl": "Language set to lang=\"{code}\" with right-to-left direction (dir=\"rtl\").",
    "l.missing": "The page language (<html lang>) isn't set on: {pages}.",
    "l.mismatch_he": "The text is in Hebrew but the page says lang=\"{code}\" on: {pages}.",
    "l.mismatch_en": "The text is in English but the page says lang=\"{code}\" on: {pages}.",
    "l.no_rtl": "Hebrew pages without right-to-left direction (dir=\"rtl\"): {pages}.",
    "l.hreflang_bad": "Invalid language codes in hreflang: {codes}.",
    "l.hreflang_relative": "hreflang links that aren't full addresses on: {pages}.",
    "l.hreflang_self": "The hreflang list doesn't include the page itself on: {pages}.",
    "i.ok": "{pct}% of your images have a description (alt text): {good} of {total}.",
    "i.low": "Only {pct}% of your images have a description (alt text): {good} of {total}.",
    "i.examples": " Without one, for example: {examples}.",
    "i.none": "No images on the pages we checked.",
    "s.ok": "The link preview is set: title, description and image (Open Graph), plus a Twitter/X card.",
    "s.ok_no_twitter": "The link preview is set: title, description and image (Open Graph). Optional: add a "
                       "twitter:card tag for X.",
    "s.none": "No link-preview tags (Open Graph) on the homepage, so WhatsApp and Facebook guess the title and picture.",
    "s.missing": "Link-preview tags missing on the homepage: {tags}.",
    "s.relative_image": "The preview image (og:image) isn't a full https:// address.",
    "lk.ok": "All {n} internal links we followed work.",
    "lk.ok1": "The internal link we followed works.",
    "lk.broken": "Broken internal links: {items}.",
    "lk.item": "“{label}” ({url}, {code})", "lk.item_nolabel": "{url} ({code})",
    "lk.none": "We didn't follow any internal links, so we couldn't check for broken ones.",
    "r.ok": "We checked {n} pages; none is hidden from Google.",
    "r.ok1": "We checked 1 page; it isn't hidden from Google.",
    "r.noindex": "Hidden from Google (noindex) on: {pages}.",
    "r.nofollow": "Google is told not to follow the links (nofollow) on: {pages}.",
    "fv.ok": "Site icon (favicon) found.",
    "fv.missing": "The homepage doesn't declare a site icon (favicon).",
    "sd.ok": "Structured data found on {found} of {n} pages: {types}.",
    "sd.none": "No structured data (schema.org) on the pages we checked.",
    "sd.invalid": "{bad} structured-data block(s) have errors and can't be read.",
    "u.ok": "Page addresses look clean.",
    "u.long": "Very long addresses (over {max} characters): {n}, for example {example}.",
    "u.query": "ID-style addresses (like ?page_id=12): {n}, for example {example}.",
    "u.http_links": "Links to the insecure http:// version of your own pages: {n}, for example {example}.",
    "u.mixed": "Images or scripts loaded over insecure http:// on secure pages: {n}, for example {example}.",
    "m.ok": "Everything on your pages loads over https.",
    "tc.ok": "Every page has a reasonable amount of text ({summary}).",
    "tc.thin": "Little text (under {min} words) on: {pages}. Word counts: {summary}.",

    "sp.score": "Google's speed score on mobile: {score}/100.",
    "sp.cwv_pass": " Core Web Vitals for real visitors ({scope}): passed.",
    "sp.cwv_fail": " Core Web Vitals for real visitors ({scope}): not passed.",
    "sp.lcp_lab": "Your site takes {sec}s to show the main content on mobile; aim for under 2.5s.",
    "sp.lcp_field": " Real visitors ({scope}, Chrome data from the last 28 days): {sec}s, {cat}.",
    "sp.cls_lab": "Layout shift while loading on mobile: {cls}; aim for under 0.1.",
    "sp.cls_field": " Real visitors ({scope}): {cls}, {cat}.",
    "sp.inp_field": "Real visitors ({scope}) wait about {ms} ms for the page to react to a tap ({cat}); aim for "
                    "under 200 ms.",
    "sp.tbt_lab": "In Google's lab test the page was busy for {ms} ms while loading (Total Blocking Time, the lab "
                  "stand-in for INP); aim for under 200 ms.",
    "sp.no_field": " There's no real-visitor data for this site yet.",
    "sp.opps": "Biggest wins: {items}.",
    "sp.opps_none": "Google found no big speed wins.",
    "sp.unknown": "Google's speed test didn't give a result: {reason}.",
    "sp.no_metric": "Google's test didn't measure this.",
    "ps.quota": "Google's daily limit for speed tests was reached", "ps.bad_key": "the PageSpeed API key was rejected",
    "ps.timeout": "the test took too long", "ps.network": "we couldn't reach Google",
    "ps.lighthouse": "Google couldn't load the page", "ps.http": "Google returned an error",
    "ps.bad_response": "Google's answer couldn't be read", "ps.no_data": "the answer had no speed data",
    "op.item": "{label} (about {sec}s)",
    "op.images.label": "Large or old-format images",
    "op.images.fix": "Compress images and use WebP; don't upload photos bigger than they're shown.",
    "op.render_blocking.label": "Files that hold up the first view (CSS/JavaScript)",
    "op.render_blocking.fix": "Load non-essential scripts later (defer/async) and remove plugins you don't use.",
    "op.unused_js.label": "Unused JavaScript",
    "op.unused_js.fix": "Remove apps, widgets and plugins you don't use.",
    "op.unused_css.label": "Unused or bulky CSS",
    "op.unused_css.fix": "Remove unused themes, fonts and plugins that add styles.",
    "op.server.label": "Slow server response",
    "op.server.fix": "Turn on caching, or ask your host about a faster plan or a CDN.",
    "op.redirects.label": "Extra redirects",
    "op.redirects.fix": "Link straight to the final address (https://www...).",
    "op.compression.label": "Text files sent uncompressed",
    "op.compression.fix": "Turn on gzip or Brotli compression at your host.",
    "op.cache.label": "Files the browser doesn't keep",
    "op.cache.fix": "Set long cache times for images, CSS and scripts (at your host or in a caching plugin).",
    "op.fonts.label": "Fonts that delay the text",
    "op.fonts.fix": "Use fewer fonts and set font-display: swap.",
    "op.third_party.label": "External scripts (chat, tracking, widgets)",
    "op.third_party.fix": "Remove external tools you don't need, or load them after the page.",
    "op.javascript.label": "Heavy or duplicated JavaScript",
    "op.javascript.fix": "Remove duplicate or outdated scripts and plugins.",
    "op.lcp.label": "The main image or text is found late",
    "op.lcp.fix": "Show the main image as a normal image near the top of the page, and don't lazy-load it.",
    "op.dom.label": "A very large page structure",
    "op.dom.fix": "Split very long pages and remove hidden sections you don't use.",
    "op.other.label": "{title}",
    "op.other.fix": "See the full PageSpeed report for details.",
}

HE = {
    "home": "דף הבית", "and_more": " ועוד {n}", "words": "{page}: {n} מילים",
    "not_checked": "לא נבדק: {reason}.",
    "reason.unreachable": "לא הצלחנו לטעון את האתר", "reason.blocked": "האתר חסם את הביקור שלנו",
    "reason.challenge": "האתר הציג בדיקת רובוטים במקום התוכן",
    "reason.error": "משהו השתבש בבדיקה הזו",
    "cli.score": "ציון SEO: {score}/100", "cli.no_score": "ציון SEO: אין מספיק נתונים",
    "cli.fix": "מה לעשות", "cli.saved": "נשמר: {path}",
    "cat.FAST": "טוב", "cat.AVERAGE": "דורש שיפור", "cat.SLOW": "איטי",
    "scope.page": "העמוד הזה", "scope.origin": "כל האתר",

    "t.title": "כותרות העמודים (תגית title)", "t.meta_description": "תיאורי העמודים (meta description)",
    "t.headings": "כותרת ראשית (H1) וסדר הכותרות", "t.canonical": "כתובת קנונית (תגית canonical)",
    "t.language": "שפה וכיוון העמוד (lang, dir, hreflang)", "t.images": "תיאורי תמונות (טקסט alt)",
    "t.social": "תצוגה מקדימה בוואטסאפ וברשתות (Open Graph)", "t.links": "קישורים פנימיים שבורים",
    "t.robots_meta": "עמודים שמוסתרים מגוגל (noindex / nofollow)", "t.favicon": "סמל האתר (favicon)",
    "t.structured_data": "נתונים מובנים (schema.org)", "t.url_hygiene": "כתובות עמודים נקיות (URL)",
    "t.mixed_content": "הכול נטען ב-https",
    "t.thin_content": "מספיק טקסט בכל עמוד", "t.speed_score": "ציון מהירות בנייד (PageSpeed)",
    "t.speed_lcp": "זמן עד שהתוכן הראשי מופיע (LCP)", "t.speed_cls": "קפיצות בעמוד בזמן הטעינה (CLS)",
    "t.speed_inp": "תגובה ללחיצות (INP)", "t.speed_opportunities": "מה הכי מאט את העמוד",

    "w.title": "הכותרת היא השורה הכחולה שאנשים לוחצים עליה בגוגל, והדבר הראשון שמנועי חיפוש וכלי AI קוראים על העמוד.",
    "w.meta_description": "גוגל מציג אותו לרוב מתחת לכותרת בתוצאות החיפוש. תיאור ברור מביא יותר לחיצות.",
    "w.headings": "כותרת ה-H1 אומרת לגוגל על מה העמוד; כותרות מסודרות עוזרות לסרוק את העמוד בקלות.",
    "w.canonical": "היא אומרת לגוגל איזו כתובת היא המקורית, כך שעותקים של העמוד לא מפצלים את הדירוג שלו.",
    "w.language": "שפה וכיוון נכונים עוזרים לגוגל להציג את העמוד למי שמחפש בעברית, ולהציג אותו כמו שצריך.",
    "w.images": "גוגל לא רואה תמונות. טקסט alt מסביר לו (ולקוראי מסך) מה יש בכל תמונה, ועוזר להופיע בחיפוש תמונות.",
    "w.social": "התגיות האלה קובעות איזו כותרת, טקסט ותמונה יופיעו כששולחים קישור לאתר בוואטסאפ, בפייסבוק או בלינקדאין.",
    "w.links": "קישורים לעמודים שלא קיימים מתסכלים גולשים ומבזבזים את הביקורים של גוגל באתר.",
    "w.robots_meta": "עמוד עם noindex לא מופיע בגוגל בכלל. לפעמים ההגדרה נשארת בטעות מתקופת בניית האתר.",
    "w.favicon": "גוגל מציג את הסמל ליד האתר בתוצאות בנייד; בלעדיו התוצאה נראית פחות אמינה.",
    "w.structured_data": "נתונים מובנים מוסרים לגוגל ולכלי AI את העובדות (שם, כתובת, מוצרים) בצורה שהם קוראים בוודאות.",
    "w.url_hygiene": "כתובות קצרות וברורות קל יותר לשתף ולסמוך עליהן, והן אומרות לאנשים ולכלי חיפוש על מה העמוד.",
    "w.mixed_content": "בעמוד מאובטח (https), תמונות, סקריפטים או קישורים ב-http:// לא מאובטח עלולים להיחסם בדפדפן "
                       "או להקפיץ אזהרת „לא מאובטח”, וזה גורם לאתר להיראות פחות אמין.",
    "w.thin_content": "עמודים עם מעט מאוד טקסט כמעט לא מדורגים: גוגל צריך מילים כדי להבין מה אתם מציעים.",
    "w.speed_score": "אתר איטי מאבד גולשים, ומהירות (Core Web Vitals) היא חלק מהדירוג של גוגל.",
    "w.speed_lcp": "רוב הגולשים עוזבים אם העמוד נשאר ריק יותר מכמה שניות.",
    "w.speed_cls": "כשכפתורים קופצים בזמן שהעמוד נטען, אנשים לוחצים על הדבר הלא נכון.",
    "w.speed_inp": "אם העמוד מגיב לאט ללחיצה, הגולשים חושבים שהוא תקוע.",
    "w.speed_opportunities": "כשמתחילים מהפריטים הגדולים מקבלים הכי הרבה מהירות על כל שעת עבודה.",

    "f.title": "תנו לכל עמוד כותרת משלו, באורך 30-60 תווים בערך: מה העמוד מציע, ואחר כך שם העסק. לדוגמה: "
               "„{ex_title}”. זה נמצא בהגדרות ה-SEO של כל עמוד.",
    "f.meta_description": "כתבו לכל עמוד תיאור של משפט או שניים (70-160 תווים בערך): מה אתם מציעים, איפה, ולמה "
                          "כדאי לפנות אליכם. זה נמצא בהגדרות ה-SEO של כל עמוד.",
    "f.headings": "תנו לכל עמוד כותרת H1 אחת בדיוק שאומרת על מה העמוד (לדוגמה „{ex_h1}”). השתמשו "
                  "ב-H2 לחלקי העמוד וב-H3 בתוכם, בלי לדלג על רמות.",
    "f.canonical": "הפעילו תגיות canonical בהגדרות ה-SEO של האתר (רוב בוני האתרים ותוספי ה-SEO עושים את זה "
                   "אוטומטית): כל עמוד צריך להפנות לכתובת https:// המלאה שלו באתר שלכם.",
    "f.language": "הגדירו <html lang=\"he\" dir=\"rtl\"> בעמודים בעברית (ו-lang=\"en\" בעמודים באנגלית); ברוב בוני "
                  "האתרים זה נקבע לפי הגדרת שפת האתר. סמנו גרסאות שפה עם קודי hreflang כמו he ו-en, עם כתובות "
                  "מלאות, כולל העמוד עצמו.",
    "f.images": "הוסיפו לכל תמונה טקסט alt קצר שמתאר מה רואים בה (לדוגמה „{ex_alt}”). ברוב בוני האתרים "
                "זה נמצא בהגדרות התמונה, תחת „טקסט חלופי” (alt).",
    "f.social": "הגדירו כותרת, תיאור ותמונה לשיתוף (1200×630 פיקסלים) בהגדרות ה-SEO או השיתוף ברשתות של האתר, "
                "והוסיפו twitter:card עם הערך summary_large_image.",
    "f.links": "תקנו את הקישורים האלה בתפריט או בעמודים, הפנו אותם לעמוד שקיים, או הגדירו הפניה 301 מהכתובת הישנה.",
    "f.robots_meta": "הסירו את noindex/nofollow מהעמודים האלה: בהגדרות ה-SEO של העמוד, הפעילו את האפשרות שמאפשרת "
                     "למנועי חיפוש להציג את העמוד.",
    "f.favicon": "העלו סמל אתר ריבועי (לפחות 48×48 פיקסלים, למשל הלוגו) בהגדרות האתר.",
    "f.structured_data": "הוסיפו JSON-LD של schema.org לעסק (Organization או LocalBusiness עם שם, לוגו, טלפון "
                         "וכתובת) ותקנו בלוקים עם שגיאות. בדקו את התוצאה בכלי Rich Results Test של גוגל.",
    "f.url_hygiene": "השתמשו בכתובות עמודים קצרות וברורות (לדוגמה {ex_slug} במקום /?page_id=123). הכתובת נמצאת "
                     "בהגדרות ה-SEO של כל עמוד; כשמשנים כתובת, הגדירו הפניה 301 מהכתובת הישנה.",
    "f.mixed_content": "שנו את הכתובות האלה מ-http:// ל-https://: הכניסו שוב את התמונה או הסקריפט עם כתובת https:// "
                       "(או העלו אותם מחדש), ועדכנו קישורים לעמודים שלכם. בוורדפרס, חיפוש והחלפה של "
                       "http://הדומיין-שלכם ב-https://הדומיין-שלכם מתקן קישורים ישנים בבת אחת.",
    "f.thin_content": "הוסיפו טקסט מועיל לעמודים הדלים: מה אתם מציעים, למי, איפה, מחירים או טווחי מחירים ושאלות "
                      "נפוצות. כדאי לשאוף ל-300 מילים לפחות בעמודים החשובים.",
    "f.speed_score": "התחילו מהפריטים שתחת „מה הכי מאט את העמוד”. בדרך כלל: לדחוס תמונות גדולות, להסיר אפליקציות "
                     "ותוספים שלא בשימוש, ולוותר על סליידרים וחלונות קופצים כבדים במסך הראשון.",
    "f.speed_lcp": "הקלו על החלק העליון של העמוד: תמונה אחת דחוסה (WebP, עד כ-200KB) במקום וידאו או סליידר, ופחות "
                   "סקריפטים שנטענים לפניה.",
    "f.speed_cls": "שמרו מקום לתמונות, באנרים ותוכן מוטמע (הגדירו להם רוחב וגובה), ואל תדחפו תוכן למטה עם חלונות "
                   "קופצים או פס עוגיות שמופיעים באיחור.",
    "f.speed_inp": "הסירו סקריפטים ואפליקציות שאתם לא צריכים (וידג'טים של צ'אט, כלי מעקב, תוספים מיותרים) "
                   "והימנעו מאפקטים כבדים שרצים בזמן טעינת העמוד.",
    "f.speed_opportunities": "טפלו ברשימה הזו מלמעלה למטה:",
    "f.speed_unknown": "נסו שוב מאוחר יותר, או בדקו את העמוד בעצמכם ב-pagespeed.web.dev.",

    "title.ok": "כותרת דף הבית: „{title}” ({n} תווים).",
    "title.missing": "עמודים בלי כותרת: {pages}.",
    "title.generic": "הכותרת „{title}” לא אומרת מה אתם עושים ({pages}).",
    "title.short": "כותרת קצרה (פחות מ-{min} תווים): {pages}.",
    "title.long": "כותרת ארוכה (יותר מ-{max} תווים, גוגל חותך אותה): {pages}.",
    "title.dup": "אותה כותרת מופיעה ב-{n} עמודים: {pages}.",
    "desc.ok": "התיאור של דף הבית ({n} תווים): „{desc}”",
    "desc.missing": "עמודים בלי תיאור: {pages}.",
    "desc.short": "תיאור קצר (פחות מ-{min} תווים): {pages}.",
    "desc.long": "תיאור ארוך (יותר מ-{max} תווים, גוגל חותך אותו): {pages}.",
    "desc.dup": "אותו תיאור מופיע ב-{n} עמודים: {pages}.",
    "h.ok": "בכל עמוד יש כותרת ראשית (H1) אחת. בדף הבית: „{h1}”.",
    "h.none": "עמודים בלי כותרת ראשית (H1): {pages}.",
    "h.many": "עמודים עם יותר מ-H1 אחת: {pages}.",
    "h.skip": "עמודים שמדלגים על רמות כותרת (למשל מ-H2 ישר ל-H4): {pages}.",
    "c.ok": "בכל {n} העמודים יש תגית canonical שמפנה לאתר שלכם.",
    "c.ok1": "בעמוד שבדקנו יש תגית canonical שמפנה לאתר שלכם.",
    "c.missing": "עמודים בלי תגית canonical: {pages}.",
    "c.relative": "הכתובת הקנונית אינה כתובת https:// מלאה: {pages}.",
    "c.other_site": "תגית ה-canonical מפנה לאתר אחר: {pages}. גוגל עלול לזקוף את העמוד לזכות האתר ההוא.",
    "c.to_home": "תגית ה-canonical מפנה לדף הבית: {pages}, ולכן גוגל עלול לא להציג את העמודים האלה.",
    "c.multiple": "תגיות canonical סותרות: {pages}.",
    "c.http": "הכתובת הקנונית מתחילה ב-http:// במקום https://: {pages}.",
    "l.ok": "שפת העמוד מוגדרת: lang=\"{code}\".",
    "l.ok_rtl": "שפת העמוד מוגדרת: lang=\"{code}\", עם כיוון מימין לשמאל (dir=\"rtl\").",
    "l.missing": "שפת העמוד (<html lang>) לא מוגדרת: {pages}.",
    "l.mismatch_he": "הטקסט בעברית אבל העמוד מוגדר lang=\"{code}\": {pages}.",
    "l.mismatch_en": "הטקסט באנגלית אבל העמוד מוגדר lang=\"{code}\": {pages}.",
    "l.no_rtl": "עמודים בעברית בלי כיוון מימין לשמאל (dir=\"rtl\"): {pages}.",
    "l.hreflang_bad": "קודי שפה לא תקינים ב-hreflang: {codes}.",
    "l.hreflang_relative": "קישורי hreflang שאינם כתובות מלאות: {pages}.",
    "l.hreflang_self": "רשימת ה-hreflang לא כוללת את העמוד עצמו: {pages}.",
    "i.ok": "ל-{pct}% מהתמונות יש תיאור (טקסט alt): {good} מתוך {total}.",
    "i.low": "רק ל-{pct}% מהתמונות יש תיאור (טקסט alt): {good} מתוך {total}.",
    "i.examples": " לדוגמה, בלי תיאור: {examples}.",
    "i.none": "לא מצאנו תמונות בעמודים שבדקנו.",
    "s.ok": "התצוגה המקדימה של קישורים מוגדרת: כותרת, תיאור ותמונה (Open Graph), וגם כרטיס Twitter/X.",
    "s.ok_no_twitter": "התצוגה המקדימה של קישורים מוגדרת: כותרת, תיאור ותמונה (Open Graph). רשות: הוסיפו תגית "
                       "twitter:card בשביל X.",
    "s.none": "אין בדף הבית תגיות תצוגה מקדימה (Open Graph), אז וואטסאפ ופייסבוק מנחשים את הכותרת והתמונה.",
    "s.missing": "תגיות תצוגה מקדימה שחסרות בדף הבית: {tags}.",
    "s.relative_image": "תמונת התצוגה המקדימה (og:image) אינה כתובת https:// מלאה.",
    "lk.ok": "כל {n} הקישורים הפנימיים שבדקנו עובדים.",
    "lk.ok1": "הקישור הפנימי שבדקנו עובד.",
    "lk.broken": "קישורים פנימיים שבורים: {items}.",
    "lk.item": "„{label}” ({url}, {code})", "lk.item_nolabel": "{url} ({code})",
    "lk.none": "לא עקבנו אחרי קישורים פנימיים, ולכן לא בדקנו קישורים שבורים.",
    "r.ok": "בדקנו {n} עמודים, ואף אחד מהם לא מוסתר מגוגל.",
    "r.ok1": "בדקנו עמוד אחד, והוא לא מוסתר מגוגל.",
    "r.noindex": "עמודים שמוסתרים מגוגל (noindex): {pages}.",
    "r.nofollow": "עמודים שמבקשים מגוגל לא לעקוב אחרי הקישורים (nofollow): {pages}.",
    "fv.ok": "נמצא סמל אתר (favicon).",
    "fv.missing": "דף הבית לא מגדיר סמל אתר (favicon).",
    "sd.ok": "נמצאו נתונים מובנים ב-{found} מתוך {n} עמודים: {types}.",
    "sd.none": "לא מצאנו נתונים מובנים (schema.org) בעמודים שבדקנו.",
    "sd.invalid": "ב-{bad} בלוקים של נתונים מובנים יש שגיאות, ואי אפשר לקרוא אותם.",
    "u.ok": "כתובות העמודים נראות נקיות.",
    "u.long": "כתובות ארוכות מאוד (יותר מ-{max} תווים): {n}, לדוגמה {example}.",
    "u.query": "כתובות בסגנון מספר מזהה (כמו ?page_id=12): {n}, לדוגמה {example}.",
    "u.http_links": "קישורים לגרסת http:// הלא מאובטחת של העמודים שלכם: {n}, לדוגמה {example}.",
    "u.mixed": "תמונות או סקריפטים שנטענים ב-http:// לא מאובטח בעמודים מאובטחים: {n}, לדוגמה {example}.",
    "m.ok": "כל מה שבעמודים נטען ב-https.",
    "tc.ok": "בכל עמוד יש כמות סבירה של טקסט ({summary}).",
    "tc.thin": "מעט טקסט (פחות מ-{min} מילים): {pages}. מספר המילים: {summary}.",

    "sp.score": "ציון המהירות של גוגל בנייד: {score}/100.",
    "sp.cwv_pass": " Core Web Vitals של גולשים אמיתיים ({scope}): עובר.",
    "sp.cwv_fail": " Core Web Vitals של גולשים אמיתיים ({scope}): לא עובר.",
    "sp.lcp_lab": "לאתר לוקח {sec} שניות להציג את התוכן הראשי בנייד; כדאי לשאוף לפחות מ-2.5 שניות.",
    "sp.lcp_field": " אצל גולשים אמיתיים ({scope}, נתוני Chrome מ-28 הימים האחרונים): {sec} שניות, {cat}.",
    "sp.cls_lab": "תזוזת התוכן בזמן הטעינה בנייד: {cls}; כדאי לשאוף לפחות מ-0.1.",
    "sp.cls_field": " אצל גולשים אמיתיים ({scope}): {cls}, {cat}.",
    "sp.inp_field": "גולשים אמיתיים ({scope}) מחכים בערך {ms} אלפיות שנייה עד שהעמוד מגיב ללחיצה ({cat}); "
                    "כדאי לשאוף לפחות מ-200.",
    "sp.tbt_lab": "בבדיקת המעבדה של גוגל העמוד היה עסוק {ms} אלפיות שנייה בזמן הטעינה (Total Blocking Time, "
                  "התחליף של INP במעבדה); כדאי לשאוף לפחות מ-200.",
    "sp.no_field": " עדיין אין נתונים מגולשים אמיתיים לאתר הזה.",
    "sp.opps": "מה ייתן הכי הרבה: {items}.",
    "sp.opps_none": "גוגל לא מצא שיפורי מהירות גדולים.",
    "sp.unknown": "בדיקת המהירות של גוגל לא החזירה תוצאה: {reason}.",
    "sp.no_metric": "בדיקת גוגל לא מדדה את זה.",
    "ps.quota": "הגענו למכסה היומית של בדיקות מהירות בגוגל", "ps.bad_key": "מפתח ה-API של PageSpeed נדחה",
    "ps.timeout": "הבדיקה לקחה יותר מדי זמן", "ps.network": "לא הצלחנו להגיע לגוגל",
    "ps.lighthouse": "גוגל לא הצליח לטעון את העמוד", "ps.http": "גוגל החזיר שגיאה",
    "ps.bad_response": "לא הצלחנו לקרוא את התשובה של גוגל", "ps.no_data": "בתשובה לא היו נתוני מהירות",
    "op.item": "{label} (כ-{sec} שניות)",
    "op.images.label": "תמונות גדולות או בפורמט ישן",
    "op.images.fix": "דחסו תמונות והשתמשו ב-WebP; אל תעלו תמונות גדולות יותר ממה שמוצג באתר.",
    "op.render_blocking.label": "קבצים שמעכבים את הצגת העמוד (CSS/JavaScript)",
    "op.render_blocking.fix": "טענו סקריפטים לא חיוניים מאוחר יותר (defer/async) והסירו תוספים שלא בשימוש.",
    "op.unused_js.label": "קוד JavaScript שלא בשימוש",
    "op.unused_js.fix": "הסירו אפליקציות, וידג'טים ותוספים שאתם לא משתמשים בהם.",
    "op.unused_css.label": "קוד CSS מיותר או כבד",
    "op.unused_css.fix": "הסירו תבניות, גופנים ותוספים מיותרים שמוסיפים עיצוב.",
    "op.server.label": "השרת מגיב לאט",
    "op.server.fix": "הפעילו מטמון (caching), או בדקו עם חברת האחסון חבילה מהירה יותר או CDN.",
    "op.redirects.label": "הפניות (redirects) מיותרות",
    "op.redirects.fix": "קשרו ישר לכתובת הסופית (https://www...).",
    "op.compression.label": "קבצי טקסט שנשלחים בלי דחיסה",
    "op.compression.fix": "הפעילו דחיסת gzip או Brotli אצל חברת האחסון.",
    "op.cache.label": "קבצים שהדפדפן לא שומר",
    "op.cache.fix": "הגדירו זמני מטמון ארוכים לתמונות, CSS וסקריפטים (אצל חברת האחסון או בתוסף מטמון).",
    "op.fonts.label": "גופנים שמעכבים את הטקסט",
    "op.fonts.fix": "השתמשו בפחות גופנים והגדירו font-display: swap.",
    "op.third_party.label": "סקריפטים חיצוניים (צ'אט, מעקב, וידג'טים)",
    "op.third_party.fix": "הסירו כלים חיצוניים שאתם לא צריכים, או טענו אותם אחרי העמוד.",
    "op.javascript.label": "JavaScript כבד או כפול",
    "op.javascript.fix": "הסירו סקריפטים ותוספים כפולים או ישנים.",
    "op.lcp.label": "התמונה או הטקסט הראשי נמצאים מאוחר",
    "op.lcp.fix": "הציגו את התמונה הראשית כתמונה רגילה בראש העמוד, ואל תגדירו לה טעינה עצלה (lazy).",
    "op.dom.label": "מבנה עמוד גדול מאוד",
    "op.dom.fix": "פצלו עמודים ארוכים מאוד והסירו אזורים מוסתרים שלא בשימוש.",
    "op.other.label": "{title}",
    "op.other.fix": "פרטים מלאים בדוח של PageSpeed.",
}

STRINGS = {"he": HE, "en": EN}


def tr(lang: str, key: str, /, **kw) -> str:
    """The text for `key` in `lang` (falls back to English, then to the key), filled with kw."""
    s = STRINGS.get(lang, HE).get(key) or EN.get(key) or key
    return s.format(**kw) if kw else s


# ---------------------------------------------------------------------- helpers

HEB_RE = re.compile("[א-ת]")
ABS_URL_RE = re.compile(r"^https?://", re.I)
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def _check(cid: str, status: str, detail: str, lang: str, fix: str | None = None) -> dict:
    """One check result. The fix is given only when there's something to do."""
    if fix is None:
        fix = tr(lang, "f." + cid) if status in ("warn", "fail") else ""
    return {"id": cid, "status": status, "title": tr(lang, "t." + cid), "detail": detail.strip(),
            "why": tr(lang, "w." + cid), "fix": fix, "weight": 0 if status == "info" else WEIGHTS.get(cid, 0)}


def _page_name(url: str, home_url: str, lang: str) -> str:
    """'homepage' or the readable path (/אודות rather than /%D7%90...)."""
    if G.url_key(url) == G.url_key(home_url):
        return tr(lang, "home")
    p = urlsplit(url)
    name = unquote(p.path) or "/"
    if p.query:
        name += "?" + unquote(p.query)
    return name if len(name) <= 50 else name[:47] + "..."


def _names(urls, home_url: str, lang: str, limit: int = MAX_LISTED) -> str:
    names = list(dict.fromkeys(_page_name(u, home_url, lang) for u in urls))
    out = ", ".join(names[:limit])
    return out + (tr(lang, "and_more", n=len(names) - limit) if len(names) > limit else "")


def _short(s: str, n: int = 80) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _rels(tag) -> list[str]:
    rel = tag.get("rel") or []
    return [r.lower() for r in (rel.split() if isinstance(rel, str) else rel)]


def _link_tags(page, rel: str) -> list:
    return [t for t in page.soup.find_all("link") if rel in _rels(t)]


def _text_lang(page) -> str:
    """'he', 'en' or '' (too little text to tell), from the share of Hebrew letters."""
    sample = (page.title + " " + page.text)[:20000]
    heb, lat = len(HEB_RE.findall(sample)), len(re.findall(r"[A-Za-z]", sample))
    if heb + lat < 20:
        return ""
    return "he" if heb >= 0.3 * (heb + lat) else "en"


def _heading_text(h) -> str:
    text = h.get_text(" ", strip=True)
    return text or " ".join(str(i.get("alt") or "") for i in h.find_all("img")).strip()


def _worst(*flags: tuple[bool, str]) -> str:
    """The first status whose flag is true, else 'pass'. _worst((bad, 'fail'), (meh, 'warn'))."""
    return next((status for flag, status in flags if flag), "pass")


# ------------------------------------------------------------- checks: the pages
# Each check gets the readable pages (homepage first) and returns one result dict.

def check_title(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    missing, generic, short, long_, by_title = [], [], [], [], {}
    for p in pages:
        t = p.title.strip()
        if not t:
            missing.append(p.url)
            continue
        by_title.setdefault(t.casefold(), []).append(p.url)
        segs = [s.strip() for s in G.TITLE_SPLIT_RE.split(t) if s.strip()]
        if all(G.GENERIC_NAME_RE.match(s) for s in segs):
            generic.append((p.url, t))
        elif len(t) < TITLE_MIN:
            short.append(p.url)
        elif len(t) > TITLE_MAX:
            long_.append(p.url)
    dups = [urls for urls in by_title.values() if len(urls) > 1]
    parts = []
    home_generic = any(u == home.url for u, _ in generic)
    if home.title.strip() and not home_generic:
        parts.append(tr(lang, "title.ok", title=_short(home.title), n=len(home.title.strip())))
    if missing:
        parts.append(tr(lang, "title.missing", pages=_names(missing, home.url, lang)))
    if generic:
        parts.append(tr(lang, "title.generic", title=_short(generic[0][1], 40),
                        pages=_names([u for u, _ in generic], home.url, lang)))
    if short:
        parts.append(tr(lang, "title.short", min=TITLE_MIN, pages=_names(short, home.url, lang)))
    if long_:
        parts.append(tr(lang, "title.long", max=TITLE_MAX, pages=_names(long_, home.url, lang)))
    for urls in dups[:2]:
        parts.append(tr(lang, "title.dup", n=len(urls), pages=_names(urls, home.url, lang)))
    home_bad = home.url in missing or home_generic
    status = _worst((home_bad, "fail"), (bool(missing or generic or short or long_ or dups), "warn"))
    return _check("title", status, " ".join(parts), lang)


def check_meta_description(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    missing, short, long_, by_desc = [], [], [], {}
    for p in pages:
        d = G.meta_content(p)
        if not d:
            missing.append(p.url)
            continue
        by_desc.setdefault(d.casefold(), []).append(p.url)
        if len(d) < DESC_MIN:
            short.append(p.url)
        elif len(d) > DESC_MAX:
            long_.append(p.url)
    dups = [urls for urls in by_desc.values() if len(urls) > 1]
    parts = []
    home_desc = G.meta_content(home)
    if home_desc:
        parts.append(tr(lang, "desc.ok", n=len(home_desc), desc=_short(home_desc, 160)))
    if missing:
        parts.append(tr(lang, "desc.missing", pages=_names(missing, home.url, lang)))
    if short:
        parts.append(tr(lang, "desc.short", min=DESC_MIN, pages=_names(short, home.url, lang)))
    if long_:
        parts.append(tr(lang, "desc.long", max=DESC_MAX, pages=_names(long_, home.url, lang)))
    for urls in dups[:2]:
        parts.append(tr(lang, "desc.dup", n=len(urls), pages=_names(urls, home.url, lang)))
    status = _worst((not home_desc, "fail"), (bool(missing or short or long_ or dups), "warn"))
    return _check("meta_description", status, " ".join(parts), lang)


def check_headings(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    none, many, skips = [], [], []
    for p in pages:
        hs = [h for h in p.soup.find_all(HEADINGS) if _heading_text(h)]
        h1s = [h for h in hs if h.name == "h1"]
        if not h1s:
            none.append(p.url)
        elif len(h1s) > 1:
            many.append(p.url)
        levels = [int(h.name[1]) for h in hs]
        if any(b > a + 1 for a, b in zip(levels, levels[1:])):
            skips.append(p.url)
    parts = []
    if none:
        parts.append(tr(lang, "h.none", pages=_names(none, home.url, lang)))
    if many:
        parts.append(tr(lang, "h.many", pages=_names(many, home.url, lang)))
    if skips:
        parts.append(tr(lang, "h.skip", pages=_names(skips, home.url, lang)))
    if not parts:
        h1 = next(h for h in home.soup.find_all("h1") if _heading_text(h))
        parts.append(tr(lang, "h.ok", h1=_short(_heading_text(h1))))
    status = _worst((home.url in none, "fail"), (bool(none or many or skips), "warn"))
    return _check("headings", status, " ".join(parts), lang)

def check_canonical(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    found = {k: [] for k in ("missing", "multiple", "relative", "other_site", "to_home", "http")}
    for p in pages:
        hrefs = [str(t.get("href") or "").strip() for t in _link_tags(p, "canonical")]
        hrefs = [h for h in hrefs if h]
        if not hrefs:
            found["missing"].append(p.url)
            continue
        if len({urljoin(p.url, h) for h in hrefs}) > 1:
            found["multiple"].append(p.url)
        href = hrefs[0]
        if not ABS_URL_RE.match(href) and not href.startswith("//"):
            found["relative"].append(p.url)
        target = urljoin(p.url, href)
        if not G.same_site(target, p.url):
            found["other_site"].append(p.url)
        elif p is not home and G.url_key(target) == G.url_key(home.url):
            found["to_home"].append(p.url)
        if target.lower().startswith("http://") and p.url.lower().startswith("https://"):
            found["http"].append(p.url)
    parts = [tr(lang, "c." + k, pages=_names(urls, home.url, lang)) for k, urls in found.items() if urls]
    status = _worst((bool(found["other_site"] or found["to_home"]), "fail"), (bool(parts), "warn"))
    return _check("canonical", status, " ".join(parts) or tr(lang, "c.ok1" if len(pages) == 1 else "c.ok", n=len(pages)), lang)


HREFLANG_RE = re.compile(r"^(?:x-default|[a-z]{2,3}(?:-[a-z]{4})?(?:-(?:[a-z]{2}|\d{3}))?)$", re.I)
WRONG_LANG_CODES = {"il", "iw", "jp", "cn", "gr", "dk", "ua"}     # country codes / retired codes used as languages


def _bad_hreflang(code: str) -> bool:
    if not HREFLANG_RE.match(code):
        return True
    parts = code.lower().split("-")
    return parts[0] in WRONG_LANG_CODES or parts[-1] == "uk"


def _is_rtl(page) -> bool:
    """Any sign of a right-to-left layout: dir="rtl" anywhere (<html>, a wrapper, or per block as Wix does
    it, leaving <html dir> out), direction: rtl in the page's CSS, or an rtl stylesheet (rtl.css)."""
    if page.soup.find(attrs={"dir": re.compile(r"^\s*rtl\s*$", re.I)}):
        return True
    if any("rtl" in str(t.get("href") or "").lower() for t in _link_tags(page, "stylesheet")):
        return True
    return bool(re.search(r"direction\s*:\s*rtl", page.html, re.I))


def check_language(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    missing, mis_he, mis_en, no_rtl, rel_hl, no_self, bad_codes = [], [], [], [], [], [], []
    attrs = {}
    for p in pages:
        html_tag = p.soup.find("html")
        code = str(html_tag.get("lang") or "").strip() if html_tag else ""
        attrs[p.url] = code
        base = code.lower().replace("_", "-").split("-")[0]
        text_lang = _text_lang(p)
        if not code:
            missing.append(p.url)
        elif text_lang == "he" and base not in ("he", "iw"):
            mis_he.append(p.url)
        elif text_lang == "en" and base in ("he", "iw"):
            mis_en.append(p.url)
        if text_lang == "he" and not _is_rtl(p):
            no_rtl.append(p.url)
        alts = [t for t in _link_tags(p, "alternate") if t.get("hreflang")]
        if alts:
            hrefs = [str(t.get("href") or "").strip() for t in alts]
            bad_codes += [str(t["hreflang"]).strip() for t in alts if _bad_hreflang(str(t["hreflang"]).strip())]
            if any(h and not ABS_URL_RE.match(h) for h in hrefs):
                rel_hl.append(p.url)
            if not any(G.url_key(urljoin(p.url, h)) == G.url_key(p.url) for h in hrefs if h):
                no_self.append(p.url)
    parts = []
    for key, urls in (("l.missing", missing), ("l.no_rtl", no_rtl), ("l.hreflang_relative", rel_hl),
                      ("l.hreflang_self", no_self)):
        if urls:
            parts.append(tr(lang, key, pages=_names(urls, home.url, lang)))
    for key, urls in (("l.mismatch_he", mis_he), ("l.mismatch_en", mis_en)):
        if urls:
            parts.append(tr(lang, key, code=attrs[urls[0]], pages=_names(urls, home.url, lang)))
    if bad_codes:
        parts.append(tr(lang, "l.hreflang_bad", codes=", ".join(dict.fromkeys(bad_codes))))
    if not parts:
        key = "l.ok_rtl" if _text_lang(home) == "he" else "l.ok"
        parts.append(tr(lang, key, code=attrs[home.url]))
        return _check("language", "pass", parts[0], lang)
    return _check("language", "warn", " ".join(parts), lang)


def _real_src(img) -> str:
    for attr in ("data-src", "data-lazy-src", "src"):
        v = str(img.get(attr) or "").strip()
        if v and not v.startswith("data:"):
            return v
    return ""


def _skip_image(img) -> bool:
    """Tracking pixels and images marked as decoration."""
    if str(img.get("aria-hidden") or "").lower() == "true" or str(img.get("role") or "").lower() in ("presentation", "none"):
        return True
    return str(img.get("width") or "").strip() in ("0", "1") or str(img.get("height") or "").strip() in ("0", "1")


def check_images(snap, pages: list, lang: str) -> dict:
    seen: dict[str, bool] = {}
    for p in pages:
        for img in p.soup.find_all("img"):
            src = _real_src(img)
            if not src or _skip_image(img):
                continue
            key = urljoin(p.url, src)
            if key in seen:                       # the logo on every page counts once
                continue
            alt = str(img.get("alt") or "").strip()
            seen[key] = bool(alt) and not G.FILENAME_ALT_RE.search(alt)
    total = len(seen)
    if not total:
        return _check("images", "info", tr(lang, "i.none"), lang)
    good = sum(seen.values())
    pct = round(100 * good / total)
    status = "pass" if pct >= ALT_PASS else "warn" if pct >= ALT_WARN else "fail"
    detail = tr(lang, "i.ok" if status == "pass" else "i.low", pct=pct, good=good, total=total)
    bad = [unquote(urlsplit(u).path.rsplit("/", 1)[-1])[:40] for u, ok in seen.items() if not ok]
    if bad and status != "pass":
        detail += tr(lang, "i.examples", examples=", ".join(b for b in bad[:3] if b) or "-")
    return _check("images", status, detail, lang)


def _meta(page, key: str) -> str:
    """<meta property=key> or <meta name=key> (sites mix them up), case-insensitive."""
    for tag in page.soup.find_all("meta"):
        if key in (str(tag.get("property") or "").strip().lower(), str(tag.get("name") or "").strip().lower()):
            return re.sub(r"\s+", " ", str(tag.get("content") or "")).strip()
    return ""


def check_social(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    og = {k: _meta(home, "og:" + k) for k in ("title", "description", "image")}
    twitter = _meta(home, "twitter:card")
    missing = [f"og:{k}" for k, v in og.items() if not v]
    if len(missing) == len(og):
        return _check("social", "fail", tr(lang, "s.none"), lang)
    parts = []
    if missing:
        parts.append(tr(lang, "s.missing", tags=", ".join(missing + ([] if twitter else ["twitter:card"]))))
    if og["image"] and not ABS_URL_RE.match(og["image"]) and not og["image"].startswith("//"):
        parts.append(tr(lang, "s.relative_image"))
    if parts:
        return _check("social", "warn", " ".join(parts), lang)
    return _check("social", "pass", tr(lang, "s.ok" if twitter else "s.ok_no_twitter"), lang)

def check_links(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    errors = list(snap.fetch_errors or [])
    broken = list(snap.broken_links or []) + [e for e in errors if e.status and e.status >= 500]
    if broken:
        items = []
        for b in broken[:MAX_LISTED]:
            code, url = f"HTTP {b.status}" if b.status else "?", _page_name(b.url, home.url, lang)
            items.append(tr(lang, "lk.item", label=_short(b.label, 40), url=url, code=code) if b.label
                         else tr(lang, "lk.item_nolabel", url=url, code=code))
        more = tr(lang, "and_more", n=len(broken) - MAX_LISTED) if len(broken) > MAX_LISTED else ""
        detail = tr(lang, "lk.broken", items="; ".join(items) + more)
        return _check("links", "fail" if len(broken) >= 2 else "warn", detail, lang)
    working = (snap.links_followed or 0) - len(errors)
    if working <= 0:
        return _check("links", "info", tr(lang, "lk.none"), lang)
    return _check("links", "pass", tr(lang, "lk.ok1" if working == 1 else "lk.ok", n=working), lang)


def _nofollow(page) -> bool:
    for tag in page.soup.find_all("meta", attrs={"name": True}):
        if str(tag.get("name")).strip().lower() in ("robots", "googlebot") and \
                {"nofollow", "none"} & set(re.split(r"[\s,]+", str(tag.get("content") or "").lower())):
            return True
    return bool({"nofollow", "none"} & set(re.split(r"[\s,:]+", page.headers.get("X-Robots-Tag", "").lower())))


def check_robots_meta(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    noindex = [p.url for p in pages if G.find_noindex(p)]
    nofollow = [p.url for p in pages if _nofollow(p) and p.url not in noindex]
    parts = []
    if noindex:
        parts.append(tr(lang, "r.noindex", pages=_names(noindex, home.url, lang)))
    if nofollow:
        parts.append(tr(lang, "r.nofollow", pages=_names(nofollow, home.url, lang)))
    status = _worst((bool(noindex), "fail"), (bool(nofollow), "warn"))
    return _check("robots_meta", status, " ".join(parts) or tr(lang, "r.ok1" if len(pages) == 1 else "r.ok", n=len(pages)), lang)


def check_favicon(snap, pages: list, lang: str) -> dict:
    icons = [t for t in pages[0].soup.find_all("link", href=True) if any("icon" in r for r in _rels(t))]
    return _check("favicon", "pass" if icons else "warn", tr(lang, "fv.ok" if icons else "fv.missing"), lang)


def check_structured_data(snap, pages: list, lang: str) -> dict:
    types, invalid, with_data = [], 0, 0
    for p in pages:
        sd = G.collect_schema([p])
        invalid += sd.invalid
        with_data += bool(sd.items)
        types += sorted(sd.types)
    types = list(dict.fromkeys(types))
    parts = []
    if with_data:
        shown = ", ".join(types[:6]) + (tr(lang, "and_more", n=len(types) - 6) if len(types) > 6 else "")
        parts.append(tr(lang, "sd.ok", found=with_data, n=len(pages), types=shown))
    if invalid:
        parts.append(tr(lang, "sd.invalid", bad=invalid))
    if not parts:
        parts.append(tr(lang, "sd.none"))
    status = _worst((invalid > 0 and not with_data, "fail"), (invalid > 0 or not with_data, "warn"))
    return _check("structured_data", status, " ".join(parts), lang)


def _id_style(url: str) -> bool:
    return any(k.lower() in ID_PARAMS for k, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True))


def _own_links(pages: list, home_url: str) -> list[str]:
    """Same-site link targets on the pages (no anchors, mail, phone or script links)."""
    out = []
    for p in pages:
        for a in p.soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "sms:", "whatsapp:", "data:")):
                continue
            try:
                u = urljoin(p.url, href).split("#")[0]
            except ValueError:
                continue
            if G.same_site(u, home_url):
                out.append(u)
    return out


def _report(cid: str, found: dict, ok_key: str, lang: str) -> dict:
    parts = [tr(lang, key, n=len(items), max=LONG_URL, example=_short(unquote(items[0]), 70))
             for key, items in found.items() if items]
    return _check(cid, "warn" if parts else "pass", " ".join(parts) or tr(lang, ok_key), lang)


def check_url_hygiene(snap, pages: list, lang: str) -> dict:
    """Long or ID-style (?page_id=12) page addresses. Insecure http:// is check_mixed_content."""
    urls = list(dict.fromkeys([p.url for p in pages] + _own_links(pages, pages[0].url)))
    found = {"u.long": [u for u in urls if len(unquote(u)) > LONG_URL], "u.query": [u for u in urls if _id_style(u)]}
    return _report("url_hygiene", found, "u.ok", lang)


def check_mixed_content(snap, pages: list, lang: str) -> dict:
    """On an https site: links to the http:// version of its own pages, and images, scripts, frames or
    stylesheets loaded over http:// (mixed content)."""
    home = pages[0]
    https_site = home.url.lower().startswith("https://")
    http_links = [u for u in _own_links(pages, home.url) if https_site and u.lower().startswith("http://")]
    mixed = []
    for p in pages:
        if p.url.lower().startswith("https://"):
            for el in p.soup.find_all(["img", "script", "iframe", "link"]):
                if el.name == "link" and "stylesheet" not in _rels(el):
                    continue
                v = str(el.get("href" if el.name == "link" else "src") or "").strip()
                if v.lower().startswith("http://"):
                    mixed.append(v)
    found = {"u.http_links": list(dict.fromkeys(http_links)), "u.mixed": list(dict.fromkeys(mixed))}
    return _report("mixed_content", found, "m.ok", lang)


def check_thin_content(snap, pages: list, lang: str) -> dict:
    home = pages[0]
    counts = [(p.url, p.words) for p in pages]
    thin = [u for u, n in counts if n < THIN_WORDS]
    summary = ", ".join(tr(lang, "words", page=_page_name(u, home.url, lang), n=n) for u, n in counts[:6])
    if not thin:
        return _check("thin_content", "pass", tr(lang, "tc.ok", summary=summary), lang)
    detail = tr(lang, "tc.thin", min=THIN_WORDS, pages=_names(thin, home.url, lang), summary=summary)
    return _check("thin_content", "fail" if 2 * len(thin) > len(pages) else "warn", detail, lang)


PAGE_CHECKS = [
    ("title", check_title), ("meta_description", check_meta_description), ("headings", check_headings),
    ("canonical", check_canonical), ("language", check_language), ("images", check_images),
    ("social", check_social), ("links", check_links), ("robots_meta", check_robots_meta),
    ("favicon", check_favicon), ("structured_data", check_structured_data), ("url_hygiene", check_url_hygiene),
    ("mixed_content", check_mixed_content), ("thin_content", check_thin_content),
]

# ------------------------------------------------------------------- PageSpeed

def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _scrub(text, key: str | None) -> str:
    """Never let the API key leak into a message (exceptions can contain the request URL)."""
    text = str(text or "")
    if key:
        text = text.replace(key, "***")
    return re.sub(r"([?&]key=)[^&\s]+", r"\1***", text)[:300]


def _ps_error(error: str, message: str = "", *, url: str = "", strategy: str = "mobile",
              http_status: int | None = None) -> dict:
    return {"status": "unknown", "error": error, "message": message, "http_status": http_status,
            "url": url, "strategy": strategy}


def _google_error(err, http_status: int) -> str:
    """'quota' | 'bad_key' | 'lighthouse' | 'http_<code>' from Google's {"error": {...}} body."""
    err = err if isinstance(err, dict) else {"message": str(err or "")}
    code = _num(err.get("code")) or http_status
    reasons = " ".join(str(e.get("reason") or "") for e in err.get("errors") or [] if isinstance(e, dict))
    blob = f"{err.get('status') or ''} {reasons} {err.get('message') or ''}".lower()
    if code == 429 or any(w in blob for w in ("resource_exhausted", "ratelimit", "quota", "dailylimit")):
        return "quota"
    if "api key" in blob or "api_key" in blob or "keyinvalid" in blob:
        return "bad_key"
    if "lighthouse" in blob:
        return "lighthouse"
    return f"http_{code}"


def _field(data: dict) -> dict | None:
    """Real-visitor (Chrome UX Report) numbers: the page's own, else the whole site's."""
    for key in ("loadingExperience", "originLoadingExperience"):
        le = data.get(key) if isinstance(data.get(key), dict) else {}
        metrics = {}
        for google_name, name in FIELD_METRICS.items():
            m = (le.get("metrics") or {}).get(google_name) or {}
            p = _num(m.get("percentile"))
            if p is not None:          # CLS comes multiplied by 100
                metrics[name] = {"value": p / 100 if name == "cls" else p, "category": m.get("category") or None}
        if metrics:
            scope = "origin" if key == "originLoadingExperience" or le.get("origin_fallback") else "page"
            return {"scope": scope, "overall": le.get("overall_category") or None, "metrics": metrics}
    return None


def _opportunities(audits: dict, limit: int = 3) -> list[dict]:
    """The biggest time savings, one per kind: legacy 'opportunity' audits and the newer '-insight' audits."""
    best: dict[str, dict] = {}
    for aid, a in audits.items():
        if not isinstance(a, dict) or a.get("scoreDisplayMode") in ("notApplicable", "manual", "error"):
            continue
        details = a.get("details") if isinstance(a.get("details"), dict) else {}
        is_opp = (details.get("type") == "opportunity" or a.get("scoreDisplayMode") == "metricSavings"
                  or aid.endswith("-insight"))
        score = _num(a.get("score"))
        if not is_opp or (score is not None and score >= 0.9):
            continue
        ms = _num(details.get("overallSavingsMs"))
        if ms is None:
            savings = a.get("metricSavings") if isinstance(a.get("metricSavings"), dict) else {}
            ms = max([_num(v) or 0 for k, v in savings.items() if k in ("LCP", "FCP", "TBT", "INP")] or [0])
        if ms < 100:
            continue
        kind = AUDIT_KIND.get(aid, "other")
        item = {"id": aid, "kind": kind, "title": str(a.get("title") or aid)[:120], "savings_ms": round(ms),
                "display": str(a.get("displayValue") or "")[:80]}
        slot = aid if kind == "other" else kind
        if slot not in best or item["savings_ms"] > best[slot]["savings_ms"]:
            best[slot] = item
    return sorted(best.values(), key=lambda o: -o["savings_ms"])[:limit]


def parse_pagespeed(data, *, http_status: int = 200, url: str = "", strategy: str = "mobile") -> dict:
    """Pure: a decoded PageSpeed Insights v5 response -> the summary dict below (or a status 'unknown' dict).

    {"status": "ok", "strategy", "url", "final_url", "fetched_at", "lighthouse_version",
     "performance": 0-100, "lab": {"lcp_ms", "cls", "tbt_ms", "fcp_ms", "si_ms"},
     "field": None | {"scope": "page" | "origin", "overall", "metrics": {"lcp_ms": {"value", "category"}, ...}},
     "opportunities": [{"id", "kind", "title", "savings_ms", "display"}] (top 3),
     "lighthouseResult" / "loadingExperience": the same numbers under Google's own keys}"""
    if not isinstance(data, dict):
        return _ps_error("bad_response", "the answer wasn't a JSON object", url=url, strategy=strategy,
                         http_status=http_status)
    if data.get("error") or http_status >= 400:
        err = data.get("error")
        msg = str(err.get("message") or "") if isinstance(err, dict) else str(err or "")
        return _ps_error(_google_error(err, http_status), msg[:300], url=url, strategy=strategy,
                         http_status=http_status)
    lh = data.get("lighthouseResult") if isinstance(data.get("lighthouseResult"), dict) else {}
    audits = lh.get("audits") if isinstance(lh.get("audits"), dict) else {}
    perf = _num(((lh.get("categories") or {}).get("performance") or {}).get("score"))
    lab = {}
    for aid, name in LAB_AUDITS.items():
        v = _num((audits.get(aid) or {}).get("numericValue"))
        if v is not None:
            lab[name] = round(v, 3) if name == "cls" else round(v)
    field = _field(data)
    le = data.get("loadingExperience") if isinstance(data.get("loadingExperience"), dict) else {}
    le_metrics = le.get("metrics") if isinstance(le.get("metrics"), dict) else {}
    if perf is None and not lab:
        rt = lh.get("runtimeError") if isinstance(lh.get("runtimeError"), dict) else {}
        if rt.get("code"):
            return _ps_error("lighthouse", f"{rt.get('code')}: {rt.get('message') or ''}"[:300], url=url,
                             strategy=strategy, http_status=http_status)
        if field is None:
            return _ps_error("no_data", "", url=url, strategy=strategy, http_status=http_status)
    return {
        "status": "ok", "strategy": strategy, "url": url or str(lh.get("requestedUrl") or data.get("id") or ""),
        "final_url": str(lh.get("finalDisplayedUrl") or lh.get("finalUrl") or ""),
        "fetched_at": str(lh.get("fetchTime") or data.get("analysisUTCTimestamp") or ""),
        "lighthouse_version": str(lh.get("lighthouseVersion") or ""),
        "performance": None if perf is None else round(perf * 100),
        "lab": lab, "field": field, "opportunities": _opportunities(audits),
        "lighthouseResult": {"categories": {"performance": {"score": perf}},
                             "audits": {aid: {k: audits[aid].get(k) for k in ("score", "displayValue", "numericValue")}
                                        for aid in LAB_AUDITS if isinstance(audits.get(aid), dict)}},
        "loadingExperience": {"metrics": {g: {"percentile": m.get("percentile"), "category": m.get("category")}
                                          for g, m in le_metrics.items() if g in FIELD_METRICS and isinstance(m, dict)}},
    }


def fetch_pagespeed(url: str, *, strategy: str = "mobile", key: str | None = None, session=None) -> dict:
    """One PageSpeed Insights call (about 10-40 s; gives up after PSI_TIMEOUT). Never raises: problems
    come back as {"status": "unknown", "error": "quota" | "timeout" | "network" | ..., "message"}.
    The key (argument, else PAGESPEED_API_KEY) goes only to Google and never into the result."""
    key = key or os.environ.get("PAGESPEED_API_KEY") or None
    strategy = (strategy or "mobile").lower()
    params = [("url", url), ("strategy", strategy), ("category", "performance")] + ([("key", key)] if key else [])
    own = session is None
    s = requests.Session() if own else session
    try:
        r = s.get(PSI_ENDPOINT, params=params, timeout=PSI_TIMEOUT,
                  headers={"Accept": "application/json", "User-Agent": G.USER_AGENT})
        status = int(getattr(r, "status_code", 0) or 0)
        body = r.text
    except requests.exceptions.Timeout:
        return _ps_error("timeout", f"no answer within {PSI_TIMEOUT} seconds", url=url, strategy=strategy)
    except Exception as exc:  # noqa: BLE001 - any network trouble is reported, never raised
        return _ps_error("network", _scrub(type(exc).__name__, key), url=url, strategy=strategy)
    finally:
        if own:
            s.close()
    try:
        out = parse_pagespeed(json.loads(body), http_status=status, url=url, strategy=strategy)
    except Exception:  # noqa: BLE001 - not JSON, or JSON of an unexpected shape
        out = _ps_error("bad_response", f"HTTP {status}: the answer couldn't be read", url=url, strategy=strategy,
                        http_status=status)
    if out.get("message"):
        out["message"] = _scrub(out["message"], key)
    return out

# ------------------------------------------------------------- checks: speed

def _band(value, bands) -> str:
    good, poor = bands
    return "pass" if value <= good else "warn" if value <= poor else "fail"


def _field_status(m: dict, bands) -> str:
    return CATEGORY_STATUS.get(str(m.get("category") or "")) or _band(m["value"], bands)


def _cat(lang: str, m: dict, bands) -> str:
    cat = str(m.get("category") or "")
    if cat not in CATEGORY_STATUS:
        cat = {"pass": "FAST", "warn": "AVERAGE", "fail": "SLOW"}[_band(m["value"], bands)]
    return tr(lang, "cat." + cat)


def _sec(ms) -> str:
    return f"{ms / 1000:.1f}"


def _cwv_passed(fm: dict) -> bool | None:
    """Google's Core Web Vitals assessment: LCP, CLS (and INP when there's data) all good. None = no data."""
    if "lcp_ms" not in fm or "cls" not in fm:
        return None
    pairs = [("lcp_ms", LCP_MS), ("cls", CLS)] + ([("inp_ms", INP_MS)] if "inp_ms" in fm else [])
    return all(_field_status(fm[k], bands) == "pass" for k, bands in pairs)


def _ps_reason(lang: str, error) -> str:
    key = "ps." + str(error or "")
    if str(error or "").startswith("http_"):
        key = "ps.http"
    return tr(lang, key if key in EN else "ps.network")


def speed_checks(ps: dict | None, lang: str) -> list[dict]:
    """The PageSpeed-based checks: [] when the test wasn't run, one 'unknown' check when it failed."""
    if ps is None:
        return []
    if ps.get("status") != "ok":
        detail = tr(lang, "sp.unknown", reason=_ps_reason(lang, ps.get("error")))
        return [_check("speed_score", "unknown", detail, lang, fix=tr(lang, "f.speed_unknown"))]
    lab, field = ps.get("lab") or {}, ps.get("field") or {}
    fm = field.get("metrics") or {}
    scope = tr(lang, "scope." + ("origin" if field.get("scope") == "origin" else "page"))
    no_metric = tr(lang, "sp.no_metric")
    out = []

    perf = _num(ps.get("performance"))
    if perf is None:
        out.append(_check("speed_score", "unknown", no_metric, lang, fix=""))
    else:
        detail = tr(lang, "sp.score", score=perf)
        cwv = _cwv_passed(fm)
        if cwv is not None:
            detail += tr(lang, "sp.cwv_pass" if cwv else "sp.cwv_fail", scope=scope)
        elif not fm:
            detail += tr(lang, "sp.no_field")
        out.append(_check("speed_score", "pass" if perf >= PERF[0] else "warn" if perf >= PERF[1] else "fail",
                          detail, lang))

    lcp, f = _num(lab.get("lcp_ms")), fm.get("lcp_ms")
    parts = ([tr(lang, "sp.lcp_lab", sec=_sec(lcp))] if lcp is not None else []) + \
            ([tr(lang, "sp.lcp_field", scope=scope, sec=_sec(f["value"]), cat=_cat(lang, f, LCP_MS))] if f else [])
    status = _field_status(f, LCP_MS) if f else _band(lcp, LCP_MS) if lcp is not None else "unknown"
    out.append(_check("speed_lcp", status, "".join(parts) or no_metric, lang))

    cls, f = _num(lab.get("cls")), fm.get("cls")
    parts = ([tr(lang, "sp.cls_lab", cls=f"{cls:.2f}")] if cls is not None else []) + \
            ([tr(lang, "sp.cls_field", scope=scope, cls=f"{f['value']:.2f}", cat=_cat(lang, f, CLS))] if f else [])
    status = _field_status(f, CLS) if f else _band(cls, CLS) if cls is not None else "unknown"
    out.append(_check("speed_cls", status, "".join(parts) or no_metric, lang))

    tbt, f = _num(lab.get("tbt_ms")), fm.get("inp_ms")
    if f:
        detail = tr(lang, "sp.inp_field", scope=scope, ms=round(f["value"]), cat=_cat(lang, f, INP_MS))
        out.append(_check("speed_inp", _field_status(f, INP_MS), detail, lang))
    elif tbt is not None:
        out.append(_check("speed_inp", _band(tbt, TBT_MS), tr(lang, "sp.tbt_lab", ms=round(tbt)), lang))
    else:
        out.append(_check("speed_inp", "unknown", no_metric, lang, fix=""))

    opps = [o for o in ps.get("opportunities") or [] if isinstance(o, dict)][:3]
    if opps:
        kinds = [o.get("kind") if o.get("kind") in OPP_KINDS else "other" for o in opps]
        items = [tr(lang, "op.item", label=tr(lang, f"op.{k}.label", title=o.get("title") or ""),
                    sec=_sec(_num(o.get("savings_ms")) or 0)) for k, o in zip(kinds, opps)]
        fixes = [f"{i}. {tr(lang, f'op.{k}.fix')}" for i, k in enumerate(kinds, 1)]
        out.append(_check("speed_opportunities", "info", tr(lang, "sp.opps", items="; ".join(items)), lang,
                          fix=" ".join([tr(lang, "f.speed_opportunities")] + fixes)))
    else:
        out.append(_check("speed_opportunities", "info", tr(lang, "sp.opps_none"), lang, fix=""))
    return out


# ---------------------------------------------------------------- the module API

def score(checks: list[dict]) -> int | None:
    """0-100 from the weighted pass/warn/fail checks; info and unknown don't count. None if nothing counted."""
    scored = [c for c in checks if c.get("weight") and c.get("status") in POINTS]
    total = sum(c["weight"] for c in scored)
    return round(100 * sum(POINTS[c["status"]] * c["weight"] for c in scored) / total) if total else None


def normalize_pagespeed(ps) -> dict | None:
    """Accept fetch_pagespeed()'s dict, a raw PageSpeed API response, or {"error": ...} from a caller."""
    if not isinstance(ps, dict):
        return None
    if ps.get("status") in ("ok", "unknown"):
        return ps
    if "lighthouseResult" in ps or "loadingExperience" in ps or isinstance(ps.get("error"), dict):
        return parse_pagespeed(ps)
    if ps.get("error"):
        err = str(ps["error"])
        return _ps_error("timeout" if "timeout" in err.lower() else "network", err[:300])
    return _ps_error("no_data")


def page_checks(snapshot, lang: str) -> list[dict]:
    problem = G.site_problem(snapshot)
    pages = list(snapshot.pages or []) if problem is None or problem["kind"] == "placeholder" else []
    if not pages:
        kind = (problem or {}).get("kind", "unreachable")
        reason = tr(lang, f"reason.{kind}" if f"reason.{kind}" in EN else "reason.unreachable")
        return [_check(cid, "unknown", tr(lang, "not_checked", reason=reason), lang, fix="") for cid, _ in PAGE_CHECKS]
    out = []
    for cid, fn in PAGE_CHECKS:
        try:
            out.append(fn(snapshot, pages, lang))
        except Exception:  # noqa: BLE001 - one odd page mustn't sink the whole report
            out.append(_check(cid, "unknown", tr(lang, "not_checked", reason=tr(lang, "reason.error")), lang, fix=""))
    return out


# The examples in the fix texts ({ex_title}, {ex_h1}, {ex_alt}, {ex_slug}): built from the business when
# geo_audit found its name and category, else neutral placeholders (never another business's words).
DEFAULT_EXAMPLES = {
    "en": {"ex_title": "[what the page offers] | [business name]", "ex_h1": "[your main service] in [your city]",
           "ex_alt": "[what the photo shows]", "ex_slug": "/services"},
    "he": {"ex_title": "[מה העמוד מציע] | [שם העסק]", "ex_h1": "[השירות העיקרי שלכם] ב[עיר שלכם]",
           "ex_alt": "[מה רואים בתמונה]", "ex_slug": "/services"},
}


def example_texts(business: dict | None, lang: str) -> dict:
    """{ex_title, ex_h1, ex_alt, ex_slug} for the fix texts, from geo_audit's business facts (name,
    category_he/en, city / city_he / city_en, products_en). A category or city in the other script is
    left out (no English words in a Hebrew sentence), and so is a Hebrew-only name in English texts; a
    Latin name may stay in a Hebrew text (brand names often are)."""
    b = business if isinstance(business, dict) else {}
    he = lang == "he"

    def pick(key: str, any_script: bool = False) -> str:
        for v in (b.get(f"{key}_{lang}"), b.get(key)):
            v = str(v or "").strip()
            if v and (any_script or bool(HEB_RE.search(v)) == he):
                return v
        return ""
    out = dict(DEFAULT_EXAMPLES["he" if he else "en"])
    name, category, city = pick("name", any_script=he), pick("category"), pick("city")
    if category:
        h1 = (f"{category} ב{city}" if he else f"{category} in {city}") if city else category
        out["ex_h1"] = h1 if he else h1[:1].upper() + h1[1:]
        out["ex_title"] = f"{out['ex_h1']} | {name or ('[שם העסק]' if he else '[business name]')}"
    if name:
        out["ex_alt"] = f"הלוגו של {name}" if he else f"{name} logo"
    products = b.get("products_en") if isinstance(b.get("products_en"), list) else []
    words = re.findall(r"[a-z0-9]+", str((products or [""])[0] or b.get("category_en") or "").lower())
    if words:
        out["ex_slug"] = "/" + "-".join(words[:3])
    return out


def fill_examples(text: str, examples: dict) -> str:
    for key, value in examples.items():
        text = text.replace("{" + key + "}", value)
    return text


def seo_from_snapshot(snapshot, *, pagespeed=None, lang: str = "he", business: dict | None = None) -> dict:
    """Pure (no network): SEO checks for a geo_audit.crawl() snapshot, plus speed checks when
    `pagespeed` (fetch_pagespeed()'s result) is given. Texts in `lang` ('he' or 'en'). `business`:
    geo_audit's business facts, for examples in the fix texts built from this business."""
    lang = lang if lang in STRINGS else "he"
    ps = normalize_pagespeed(pagespeed)
    checks = page_checks(snapshot, lang) + speed_checks(ps, lang)
    examples = example_texts(business, lang)
    for c in checks:
        c["fix"] = fill_examples(c["fix"], examples)
    problem = G.site_problem(snapshot)       # a 'coming soon' page gets no score, like an unreadable site
    placeholder = problem is not None and problem["kind"] == "placeholder"
    return {"score": None if placeholder else score(checks), "checks": checks, "pagespeed": ps, "lang": lang}


def seo_audit(url: str, *, session=None, max_pages: int = 5, run_pagespeed: bool = True,
              pagespeed_key: str | None = None, lang: str = "he") -> dict:
    """Crawl the site with geo_audit (PageSpeed runs at the same time) and check it.
    Raises geo_audit.AuditError only for an address that isn't a web address."""
    start, _ = G.normalize_start_url(url)
    if not run_pagespeed:
        return seo_from_snapshot(G.crawl(url, max_pages=max_pages, session=session), lang=lang)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(fetch_pagespeed, start, key=pagespeed_key, session=session)
        snap = G.crawl(url, max_pages=max_pages, session=session)
        ps = future.result()
    return seo_from_snapshot(snap, pagespeed=ps, lang=lang)


# ------------------------------------------------------------------------- CLI

ICONS = {"pass": "✓", "warn": "!", "fail": "✗", "info": "i", "unknown": "?"}
STATUS_ORDER = {"fail": 0, "warn": 1, "unknown": 2, "pass": 3, "info": 4}


def report_text(result: dict) -> str:
    """Plain-text report: the score, then the checks with problems first."""
    lang = result.get("lang", "he")
    s = result.get("score")
    lines = [tr(lang, "cli.score", score=s) if s is not None else tr(lang, "cli.no_score"), ""]
    for c in sorted(result.get("checks") or [], key=lambda c: STATUS_ORDER.get(c.get("status"), 5)):
        lines.append(f"[{ICONS.get(c['status'], '?')}] {c['title']}")
        lines.append(f"    {c['detail']}")
        if c.get("fix"):
            lines.append(f"    {tr(lang, 'cli.fix')}: {c['fix']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, session=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):       # not a real console (e.g. captured in tests)
        pass
    ap = argparse.ArgumentParser(description="SEO insights for a small-business website, in Hebrew or English.")
    ap.add_argument("url", help="the website address, e.g. your-business.co.il")
    ap.add_argument("--lang", choices=LANGS, default="he", help="report language (default: he)")
    ap.add_argument("--no-pagespeed", action="store_true", help="skip Google's PageSpeed speed test")
    ap.add_argument("--json", metavar="FILE", help="also save the full result as JSON")
    args = ap.parse_args(argv)
    try:
        result = seo_audit(args.url, session=session, run_pagespeed=not args.no_pagespeed, lang=args.lang)
    except G.AuditError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(report_text(result))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        print("\n" + tr(result["lang"], "cli.saved", path=args.json))
    return 0


if __name__ == "__main__":
    sys.exit(main())
