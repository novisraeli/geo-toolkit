"""web/export_report.py: standalone, human-readable HTML reports from API v1 analysis JSONs (offline, from the
saved examples in docs/)."""

import copy
import html as htmllib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from web import export_report as ex

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = {lang: ROOT / "docs" / f"example-analysis.{lang}.json" for lang in ("he", "en")}
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
EVIL = "<script>alert(1)</script>"
EVIL_ATTR = '"><img src=x onerror=alert(2)>'
# Internal ids and codes a business owner must never see: insight ids, reason codes (docs/API.md), profile ids,
# snippet types, "impact: high" style field dumps. Check ids come from each analysis (internal_ids()).
REASONS = ("not_requested", "email_required", "rate_limited", "not_available", "plan_skipped", "audit_failed",
           "module_error", "needs_key", "pagespeed_failed", "local_shop", "professional_service", "home_service")
INTERNAL = re.compile(r"\b(?:geo|seo|ai_presence):[a-z]|\bb2b\b|\bjson-ld\b|\bdemo_flags\b|"
                      r"\b(?:impact|effort|status|priority|rank_score|reason)\s*[:=]|\b(?:%s)\b" % "|".join(REASONS))


def internal_ids(a: dict, text: str) -> list:
    """Codes found in the visible text: the patterns above plus this analysis's own check ids like name_in_text."""
    ids = {c["id"] for sec in ("geo", "seo") for c in a["sections"][sec]["checks"] if "_" in c["id"]}
    return INTERNAL.findall(text) + [i for i in ids if re.search(r"\b%s\b" % re.escape(i), text)]


def example(lang: str = "he") -> dict:
    return json.loads(EXAMPLES[lang].read_text(encoding="utf-8"))


def render(a: dict, lang=None) -> str:
    return ex.render_report(a, lang, index_href="index.html", now=NOW)


def body(html: str) -> str:
    """The page without the inlined stylesheet."""
    return html.split("</style>", 1)[1]


def visible(html: str) -> str:
    """The text a reader sees, without the ready-to-paste code (code is code) and the copy-button script."""
    text = re.sub(r"<script>.*?</script>|<pre\b.*?</pre>", " ", body(html), flags=re.S)
    return htmllib.unescape(re.sub(r"<[^>]+>", " ", text))


def assert_standalone(html: str) -> None:
    """Nothing is fetched when the file opens: no external stylesheets, scripts, images, fonts or imports."""
    assert "<link" not in html and "@import" not in html and "url(" not in html
    assert not re.search(r"<(?:img|iframe|object|embed|source|video|audio)\b", body(html))
    for tag in re.findall(r"<script\b[^>]*>", html):
        assert tag == "<script>", tag                      # only the inline copy button, no src=
    offset = len(html) - len(body(html))
    for m in re.finditer(r'\b(?:src|href)="([^"]*)"', body(html)):
        url = m.group(1)
        assert not url.startswith("//"), url
        if url.startswith(("http://", "https://")):        # only links the reader clicks, never assets
            start = html.rfind("<", 0, m.start() + offset)
            assert html[start:start + 2] == "<a", url


def unreadable(kind: str, message: str, lang: str = "en") -> dict:
    """The example as API v1 now returns an unreadable or placeholder site: no GEO / SEO score."""
    a = example(lang)
    a["scores"]["geo"] = a["scores"]["seo"] = a["sections"]["geo"]["score"] = a["sections"]["seo"]["score"] = None
    a["sections"]["geo"]["problem"] = {"kind": kind, "message": message}
    a["business"].update(name=None, name_he=None, name_en=None, category=None, city=None, phone=None)
    for step in a["progress"]:
        step["reason"] = "needs_key" if step["id"] == "speed" else None
    return a


@pytest.mark.parametrize("lang", ["he", "en"])
def test_example_renders_every_part(lang):
    a = example(lang)
    html = render(a)
    T = ex.TEXT[lang]
    assert_standalone(html)
    assert html.startswith("<!doctype html>")
    assert f'<html lang="{lang}" dir="{"rtl" if lang == "he" else "ltr"}">' in html
    page = body(html)
    # 1. who the business is
    assert "demo-bakery.co.il" in page and "מאפיית השקד" in page
    assert a["business"]["profile_label"] in page and a["business"]["phone"] in page
    assert T["country_IL"] in page and ">IL<" not in page
    # 2. both scores: a big number and a plain verdict
    for kind in ("geo", "seo"):                            # values from the example: it's regenerated now and then
        score = a["scores"][kind]
        band = "good" if score >= 80 else "ok" if score >= 50 else "poor"
        assert f'class="ring-num">{score}<' in page
        assert f'<strong>{T["band_" + band]}</strong> — {T[kind + "_" + band]}' in page
    # 3. what to do first: title, why, impact/effort in words, steps, code under "Copy this code"
    first = a["insights"][0]
    assert first["title"] in page and first["where_to_put"][0] in page
    assert '<ol class="steps-list">' in page and T["impact_high"] in page and T["effort_easy"] in page
    assert f'<details class="code-box">\n  <summary>{T["copy_code"]}</summary>' in page
    assert '<pre dir="ltr" tabindex="0"><code>&lt;' in page
    # 4. the details: everything we checked, speed, AI presence, AI plan
    for sec in ("sec-checked", "sec-geo", "sec-seo", "sec-speed", "sec-ai", "sec-plan"):
        assert f'id="{sec}"' in page
    assert a["sections"]["geo"]["checks"][0]["title"] in page
    assert a["sections"]["seo"]["checks"][0]["title"] in page
    ps = a["sections"]["seo"]["pagespeed"]
    assert f'class="speed-num">{ps["performance"]}<' in page and f'{ps["lab"]["lcp_ms"] / 1000:.1f} s' in page
    assert a["sections"]["ai_presence"]["verdict_text"] in page
    assert a["sections"]["ai_plan"]["steps"][0]["title"] in page
    # 5. footer: analysis date and API version
    assert ex.fmt_date(a["created_at"]) in page and f'API v<bdi dir="ltr">{a["meta"]["api_version"]}</bdi>' in page
    assert 'href="index.html"' in page and a["id"] not in visible(html)


def test_hebrew_page_is_rtl_and_code_stays_ltr():
    a = example("he")
    a["insights"][1]["snippet"] = {"type": "json-ld", "language": "code", "dir": "rtl", "code": "{\"a\": 1}"}
    html = render(a)
    page = body(html)
    assert '<pre dir="ltr" tabindex="0"><code>{&#34;a&#34;: 1}</code></pre>' in page
    assert '<div class="code-bar" dir="ltr">' in page
    text = [i for i in a["insights"] if i["snippet"] and i["snippet"]["language"] == "he"]
    assert text and '<pre dir="rtl"' in page                # Hebrew text for the site (llms.txt) keeps RTL
    assert "הדוח של demo-bakery.co.il" in page and "מה לעשות, לפי הסדר" in page
    assert '<bdi dir="ltr">2026-11-29 09:00 UTC</bdi>' in page   # dates keep their order in a Hebrew sentence


@pytest.mark.parametrize("make", [lambda: example("he"), lambda: example("en"),
                                  lambda: unreadable("placeholder", "Your homepage is a placeholder page."),
                                  lambda: unreadable("challenge", "דף בדיקת רובוטים.", "he")])
def test_no_internal_ids_or_codes_in_the_text(make):
    a = make()
    a["sections"]["seo"]["pagespeed"]["opportunities"] = [{"id": "render-blocking-resources", "savings_ms": 900},
                                                          {"id": "some-new-audit", "savings_ms": 120}]
    a["insights"][0]["related"] = ["seo:title", "seo:no_such_check"]
    text = visible(render(a))
    assert not internal_ids(a, text), internal_ids(a, text)
    assert "render-blocking" not in text and "some-new-audit" not in text


@pytest.mark.parametrize("lang,other", [("he", "en"), ("en", "he")])
def test_each_report_is_fully_in_its_own_language(lang, other):
    """None of the other language's labels on the page (site text and technical terms aside)."""
    page = visible(render(example(lang)))
    for key, value in ex.TEXT[other].items():
        if value == ex.TEXT[lang][key] or key in ("dir", "lang_he", "lang_en"):
            continue
        for part in re.split(r"\{[a-z]+\}", value):
            part = part.strip(" :·()-—.,")
            if len(part) >= 6:                              # whole words: "Business" isn't in "LocalBusiness"
                assert not re.search(r"(?<!\w)%s(?!\w)" % re.escape(part), page), (key, part)
    if lang == "he":                                        # our own labels: no English words besides terms
        labels = re.sub(r"\{[a-z_]+\}", " ", " ".join(v for k, v in ex.TEXT["he"].items() if k != "dir"))
        words = set(re.findall(r"[A-Za-z]{3,}", labels))
        assert words <= {"GEO", "SEO", "Google", "PageSpeed", "Chrome", "LCP", "CLS", "TBT", "FCP", "INP", "Speed",
                         "Index", "robots", "txt", "API", "UTC", "WebP", "AVIF", "JavaScript", "CSS", "GIF",
                         # assistant names and what GEO stands for (the "What is GEO?" box and the glossary)
                         "ChatGPT", "Gemini", "Claude", "Perplexity", "Generative", "Engine", "Optimization"}, words


def test_insight_reads_as_why_then_numbered_steps_then_code():
    a = example("en")
    robots = next(i for i in a["insights"] if i["snippet"] and i["snippet"]["type"] == "robots.txt")
    robots["related"] = ["seo:title"]
    title_check = next(c for c in a["sections"]["seo"]["checks"] if c["id"] == "title")
    page = body(render(a))
    item = page.split(f"<h3>{htmllib.escape(robots['title'], quote=True)}</h3>", 1)[1].split("</li>\n", 1)[0]
    assert item.index('class="why"') < item.index('class="todo"') < item.index('class="code-box"')
    assert "<summary>Copy this code · file: robots.txt</summary>" in item
    assert f"This also fixes: {htmllib.escape(title_check['title'], quote=True)}" in item
    assert ">High impact<" in page and ">Easy to do<" in page and "Impact:" not in page


def test_everything_we_checked_is_one_line_per_check_that_opens_to_the_details():
    a = example("en")
    page = body(render(a))
    checked = page.split('id="sec-checked"', 1)[1].split("</section>", 1)[0]
    n_checks = len(a["sections"]["geo"]["checks"]) + len(a["sections"]["seo"]["checks"])
    assert checked.count('<li class="row row--') == n_checks
    found = next(c for c in a["sections"]["geo"]["checks"] if c["status"] == "fail" and c["found"])
    esc = lambda s: htmllib.escape(s, quote=True)                                       # noqa: E731
    assert f'<span class="row-line">{esc(found["found"])}</span>' in checked
    # click the line: why it matters, how to fix it, and its share of the score
    row = checked.split(f'<span class="row-line">{esc(found["found"])}</span>', 1)[1].split("</li>", 1)[0]
    assert f"<strong>Why it matters:</strong> {esc(found['why'])}" in row
    assert f"<strong>How to fix it:</strong> {esc(found['fix'])}" in row
    total = sum(c["weight"] for c in a["sections"]["geo"]["checks"] if c["status"] in ("pass", "warn", "fail"))
    assert f"Worth about {round(100 * found['weight'] / total)} of the 100 points." in row
    passed = next(c for c in a["sections"]["geo"]["checks"] if c["status"] == "pass" and c["fix"])
    prow = checked.split(f'<span class="row-title">{esc(passed["title"])}</span>', 1)[1].split("</li>", 1)[0]
    assert "How to fix it" not in prow                       # nothing to fix on a check that passed
    assert "Not counted in the score." in checked             # info / unknown checks
    less = next((c for c in a["sections"]["geo"]["checks"] if c["less_relevant"]), None)
    if less:
        assert "row--less" in checked
    assert checked.count('<details class="row-more">') == n_checks
    # a site we couldn't score: no points, and a check with nothing more to say stays a plain line
    blocked = unreadable("challenge", "Bot check.")
    blocked["sections"]["geo"]["checks"][0].update(why="", fix="", note=None, less_relevant=False, status="unknown")
    checked = body(render(blocked)).split('id="sec-checked"', 1)[1].split("</section>", 1)[0]
    assert "of the 100 points" not in checked and "Not counted in the score" not in checked
    assert checked.count('<details class="row-more">') < checked.count('<li class="row row--')


def test_hostile_site_text_is_escaped():
    a = example("en")
    a["business"].update(name=EVIL, name_he=EVIL, name_en=EVIL_ATTR, category=EVIL_ATTR, phone=EVIL, email=EVIL)
    a["business"]["platform"]["name"] = EVIL
    a["url"], a["final_url"] = "javascript:alert(3)", 'https://x.example/"onmouseover="alert(4)'
    ins = a["insights"][0]
    ins.update(title=EVIL, why=EVIL_ATTR, how=EVIL, evidence=EVIL, where_to_put=[EVIL], related=[EVIL_ATTR],
               impact=EVIL_ATTR, effort=EVIL_ATTR, source=EVIL_ATTR,
               snippet={"type": EVIL, "language": EVIL, "dir": EVIL_ATTR, "code": "</code></pre>" + EVIL})
    check = a["sections"]["geo"]["checks"][0]
    check.update(title=EVIL, found=EVIL_ATTR, status=EVIL_ATTR, status_label=EVIL, snippet=EVIL)
    a["sections"]["geo"]["crawlers"][0].update(bot=EVIL, purpose=EVIL_ATTR, note=EVIL)
    a["sections"]["geo"]["problem"] = {"kind": EVIL_ATTR, "message": EVIL}
    ai = a["sections"]["ai_presence"]
    ai["competitors"][0]["name"] = EVIL
    ai["sources"][0]["domain"] = EVIL_ATTR
    ai["answers"][0].update(excerpt=EVIL, question=EVIL_ATTR, others=[EVIL])
    a["sections"]["ai_plan"].update(summary=EVIL, quick_wins=[EVIL_ATTR], model=EVIL)
    html = render(a)
    assert_standalone(html)
    assert EVIL not in html and EVIL_ATTR not in html and "</code></pre><script" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "javascript:" not in html.split("<script>")[0] and "onmouseover" not in html
    assert html.count("<script") == 1 and "problem--" not in html     # an unknown problem kind isn't a class
    assert '<pre dir="ltr"' in html                       # a hostile dir value falls back to LTR
    index = ex.render_index([ex.index_entry(a, "x.html", "en")], "en", NOW)
    assert EVIL not in index and EVIL_ATTR not in index and "&lt;script&gt;" in index


def test_null_scores_say_plainly_why():
    a = example("en")
    msg = "Your homepage shows a bot-check page instead of your content."
    a["scores"]["seo"] = a["sections"]["seo"]["score"] = None
    a["sections"]["geo"]["problem"] = {"kind": "challenge", "message": msg}
    page = body(render(a))
    card = page.split('class="score score--na"', 1)[1].split("</section>", 1)[0]
    assert "We couldn&#39;t measure this because a bot check on your site keeps AI crawlers" in card and msg in card
    assert 'class="ring-num">–<' in card and 'class="na-note"' in page
    assert "A bot check hides your site from AI assistants" in page
    assert f'class="ring-num">{a["scores"]["geo"]}<' in page                # GEO still scored: both cards stay
    assert page.count('class="score score--') == 2 and "until this is fixed" not in page
    # no problem: a plain default; a failed analysis says why in the GEO card
    a["sections"]["geo"]["problem"] = None
    a["scores"]["geo"] = None
    a.update(status="error", error={"code": "failed", "message": "The site didn't answer."})
    page = body(render(a))
    assert page.count('class="score score--na"') == 2
    assert "No SEO check could run on this site." in page and "The site didn&#39;t answer." in page
    he = example("he")
    he["scores"]["seo"] = None
    assert "לא הצלחנו לחשב" not in body(render(he)) and "אף בדיקת SEO לא הצליחה לרוץ" in body(render(he))


def test_demo_parts_are_labelled_in_plain_words_and_real_parts_are_not():
    a = example("en")
    page = body(render(a))
    assert "Sample data — the real check runs when you connect an AI API key" in page and "made up" in page
    assert "Sample plan — built from a template" in page
    assert "Sample site: this analysis read the bundled sample bakery" in page
    demo_insights = [i for i in a["insights"] if i["demo"]]
    assert demo_insights and page.count('class="fix fix--demo"') == len(demo_insights)
    real = copy.deepcopy(a)
    real["meta"]["demo_flags"] = {"site": False, "pagespeed": False, "ai_presence": False, "ai_plan": False}
    real["sections"]["ai_presence"]["demo"] = real["sections"]["ai_plan"]["demo"] = False
    for i in real["insights"]:
        i["demo"] = False
    page = body(render(real))
    assert "Sample" not in page and "fix--demo" not in page and "demo-tag" not in page
    he = body(render(example("he")))
    assert "נתונים לדוגמה — הבדיקה האמיתית רצה כשמחברים מפתח API של AI" in he and "תוכנית לדוגמה" in he


def test_skipped_and_failed_sections_say_so_in_words():
    a = example("en")
    a["sections"]["ai_presence"] = {"status": "skipped", "reason": "email_required",
                                    "message": "The AI presence check needs an email address."}
    a["scores"]["ai_presence"] = None
    a["sections"]["seo"]["pagespeed"] = {"status": "error", "reason": "needs_key",
                                         "message": "Speed data needs a (free) Google PageSpeed key."}
    a["meta"]["demo_flags"]["ai_presence"] = a["meta"]["demo_flags"]["pagespeed"] = False
    html = render(a)
    page = body(html)
    assert "The AI presence check needs an email address." in page and ">Not run<" in page
    assert "Speed data needs a (free) Google PageSpeed key." in page and ">Not measured yet<" in page
    assert "Sample data — the real check" not in page and 'class="ai-line"' not in page
    assert not internal_ids(a, visible(html))


def test_lang_option_switches_labels_but_keeps_content_direction():
    html = render(example("he"), lang="en")
    assert '<html lang="he" dir="rtl">' in html                 # the content is Hebrew
    page = body(html)
    assert "What to do, in order" in page and "The texts of this analysis are in Hebrew" in page
    assert "לפרסם שעות פתיחה באתר" in page
    assert "lang-note" not in body(render(example("he")))


def test_partial_or_odd_input_does_not_crash():
    page = body(ex.render_report({"id": "x1", "lang": "en", "status": "running", "sections": {}}, now=NOW))
    assert "isn&#39;t finished (status: running)" in page and "Report for x1" in page
    html = ex.render_report({"lang": "fr", "sections": {"geo": {"checks": ["junk", {"status": 5}]}},
                             "insights": [None, {"title": "T", "priority": "x"}], "scores": []}, now=NOW)
    assert '<html lang="he" dir="rtl">' in html and ">T</h3>" in html


def test_placeholder_site_shows_its_problem_first_in_place_of_the_scores():
    a = unreadable("placeholder", "Your homepage is a placeholder page ('Launching Soon'), not a real website yet.")
    a["insights"] = [dict(a["insights"][0], id="geo:publish_site", title="Publish your real website",
                          effort="hard", priority=1, snippet=None, evidence="Launching Soon page.")]
    page = body(render(a))
    block = page.split('class="alert problem-block problem--placeholder"', 1)[1].split("</section>", 1)[0]
    assert "Your site isn&#39;t live yet" in block and "not a real website yet." in block
    assert "Can&#39;t be measured" in block and "can&#39;t be measured until this is fixed" in block
    assert 'class="scores"' not in page and "ring-num" not in page          # no empty score rings
    assert page.index("problem-block") < page.index('id="facts-title"') < page.index('id="fixes-title"')
    assert "Publish your real website" in page and ">A bigger job<" in page
    assert ">Report for demo-bakery.co.il<" in page and "<dt>Name</dt>" not in page   # all names null
    he = body(render(unreadable("placeholder", "דף הבית שלכם הוא דף זמני.", "he")))
    assert "האתר שלכם עוד לא באוויר" in he and "אי אפשר למדוד אותם עד שזה יתוקן" in he
    index = ex.render_index([ex.index_entry(a, "p.html", "en")], "en", NOW)
    assert index.count('pill pill--na"') == 2 and "Your site isn&#39;t live yet" in index
    assert "Publish your real website" in index and "<strong>" not in index.split("<tbody>")[1].split("<a ")[0]


@pytest.mark.parametrize("kind,title", [("challenge", "A bot check hides your site from AI assistants"),
                                        ("blocked", "Your site turns automated visitors away"),
                                        ("unreachable", "Your site didn&#39;t answer"),
                                        ("something_new", "We couldn&#39;t read the site properly")])
def test_unreadable_site_kinds_have_their_own_title(kind, title):
    page = body(render(unreadable(kind, "The site refused the visit with HTTP 403.")))
    assert title in page and "The site refused the visit with HTTP 403." in page
    assert 'class="scores"' not in page and "something_new" not in page


def test_new_insight_ids_render_like_any_other():
    a = example("he")
    a["insights"].insert(0, {"id": "seo:mixed_content", "source": "seo", "title": "לטעון הכול ב-https",
                             "why": "W", "how": "H", "impact": "low", "effort": "easy", "priority": 0,
                             "rank_score": 0.7, "snippet": None, "where_to_put": None,
                             "evidence": "http://example.co.il/a.png", "status": "warn", "related": [],
                             "demo": False})
    page = body(render(a))
    first = page.split('<ol class="fix-list">', 1)[1].split("</li>", 1)[0]
    assert "לטעון הכול ב-https" in first and '<span class="tag tag--src">SEO</span>' in first
    assert "http://example.co.il/a.png" in first and "<a " not in first    # evidence URLs stay text
    assert "mixed_content" not in page


def test_index_lists_name_type_scores_and_the_first_fix():
    he, en = example("he"), example("en")
    rows = [ex.index_entry(he, "a.he.html", "en"), ex.index_entry(en, "a.en.html", "en")]
    blocked = unreadable("blocked", "Refused with HTTP 403.")
    rows.append(ex.index_entry(blocked, "b.en.html", "en"))
    html = ex.render_index(rows, "en", NOW)
    assert_standalone(html)
    assert '<html lang="en" dir="ltr">' in html and "3 reports." in html
    for col in ("Business", "Business type", "AI readiness (GEO)", "SEO", "First thing to fix"):
        assert f"<th>{col}</th>" in html
    for href in ("a.he.html", "a.en.html", "b.en.html"):
        assert f'href="{href}"' in html
    assert "Hebrew report" in html and "English report" in html and "מאפיית השקד" in html
    assert he["insights"][0]["title"] in html and en["insights"][0]["title"] in html
    assert html.count(f'">{en["scores"]["geo"]}</span>') == 2 and he["business"]["profile_label"] in html
    assert 'pill pill--na" title="We couldn&#39;t measure this because your site&#39;s firewall' in html
    assert "Your site turns automated visitors away" in html
    assert '<bdi dir="ltr">2026-12-13 10:00 UTC</bdi>' in html
    assert not INTERNAL.findall(visible(html))
    assert '<html lang="he" dir="rtl">' in ex.render_index(rows, "he", NOW)


def test_cli_writes_reports_and_index(tmp_path, capsys):
    src = tmp_path / "in"
    src.mkdir()
    for lang, path in EXAMPLES.items():
        (src / f"bakery.{lang}.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    (src / "_errors.json").write_text("{}", encoding="utf-8")            # run log: skipped in a folder
    out = tmp_path / "out"
    assert ex.main([str(src), "--out", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["bakery.en.html", "bakery.he.html", "index.html"]
    he = (out / "bakery.he.html").read_text(encoding="utf-8")
    assert '<html lang="he" dir="rtl">' in he and "מה לעשות, לפי הסדר" in he
    index = (out / "index.html").read_text(encoding="utf-8")
    assert 'href="bakery.he.html"' in index and 'href="bakery.en.html"' in index
    assert '<html lang="he" dir="rtl">' in index             # mixed languages: the site's default, Hebrew
    printed = capsys.readouterr().out
    assert "index.html" in printed and "bakery.he.html" in printed
    # a wildcard (PowerShell doesn't expand it), --lang, and a file that isn't an analysis
    out2 = tmp_path / "out2"
    code = ex.main([str(src / "*.json"), str(src / "_errors.json"), "--out", str(out2), "--lang", "en"])
    assert code == 1 and "is not an API v1 analysis" in capsys.readouterr().err
    assert sorted(p.name for p in out2.iterdir()) == ["bakery.en.html", "bakery.he.html", "index.html"]
    assert "What to do, in order" in (out2 / "bakery.he.html").read_text(encoding="utf-8")
    assert '<html lang="en" dir="ltr">' in (out2 / "index.html").read_text(encoding="utf-8")
    assert ex.main([str(tmp_path / "nothing*.json"), "--out", str(tmp_path / "out3")]) == 2


def test_output_names_never_collide(tmp_path):
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "site.json").write_text(EXAMPLES["en"].read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "a" / "index.json").write_text(EXAMPLES["he"].read_text(encoding="utf-8"), encoding="utf-8")
    inputs = [tmp_path / "a" / "site.json", tmp_path / "b" / "site.json", tmp_path / "a" / "index.json"]
    written, problems = ex.export(inputs, tmp_path / "out", now=NOW)
    names = [p.name for p in written]
    assert not problems and names == ["site.html", "site-2.html", "index-2.html", "index.html"]
    assert ex._out_name(Path('we"ird <name>.json'), set()) == "we_ird_name.html"


def test_plan_and_questions_written_in_the_other_language_say_so():
    """The AI questions and the plan stay in the language the analysis was first run in (docs/API.md)."""
    a = example("he")
    a["sections"]["ai_plan"].update(lang="en", summary="Start with the hours.")
    a["sections"]["ai_presence"].update(questions_lang="en")
    a["sections"]["ai_presence"]["questions"][0]["text"] = "Can you recommend a bakery?"
    page = body(render(a))
    assert "התוכנית נכתבה באנגלית, השפה שבה הניתוח הורץ לראשונה." in page
    assert "השאלות נשאלו באנגלית" in page
    assert '<p lang="en" dir="ltr">Start with the hours.</p>' in page
    assert '<bdi lang="en" dir="ltr">Can you recommend a bakery?</bdi>' in page
    plain = body(render(example("he")))
    assert "הורץ לראשונה" not in plain and '<p lang="he" dir="rtl">' in plain


# ------------------------------------------------------------------ the fuller report
POINTS = {"pass": 1.0, "warn": 0.5, "fail": 0.0}


def esc(s: str) -> str:
    return htmllib.escape(s, quote=True)


def score_after(checks: list, fixed: set) -> int:
    """The score once these checks pass, the way geo_audit.score() / geo_seo.score() count."""
    scored = [c for c in checks if c["weight"] and c["status"] in POINTS]
    total = sum(c["weight"] for c in scored)
    earned = sum(POINTS[c["status"]] * c["weight"] for c in scored)
    extra = sum(c["weight"] * (1 - POINTS[c["status"]]) for c in scored if c["id"] in fixed)
    return round(100 * (earned + extra) / total)


def test_why_each_score_shows_where_the_points_went():
    a = example("en")
    page = body(render(a))
    for kind in ("geo", "seo"):
        score, checks = a["scores"][kind], a["sections"][kind]["checks"]
        assert score_after(checks, set()) == score                   # the example's weights add up to its score
        box = page.split(f"<summary>Why {score}?</summary>", 1)[1].split("</details>", 1)[0]
        pts = [int(n) for n in re.findall(r'class="pts pts--(?:warn|fail)" dir="auto">−(\d+)<', box)]
        assert sum(pts) == 100 - score and pts == sorted(pts, reverse=True)
        assert f'<bdi dir="ltr">100 − {100 - score} = {score}</bdi>' in box
        worst = max((c for c in checks if c["status"] in ("warn", "fail") and c["weight"]),
                    key=lambda c: c["weight"] * (1 - POINTS[c["status"]]))
        lost, rest = box.split("Full marks", 1)
        assert esc(worst["title"]) in lost
        passed = next(c for c in checks if c["status"] == "pass" and c["weight"])
        assert esc(passed["title"]) in rest.split("Not counted")[0]
        info = [c for c in checks if c["status"] not in POINTS or not c["weight"]]
        assert esc(info[0]["title"]) in rest.split("Not counted in the score", 1)[1]
    # weights that don't add up to the score: no numbers that disagree with it; a null score: no "Why"
    a["sections"]["geo"]["checks"][0]["weight"] = 50
    a["scores"]["seo"] = None
    page = body(render(a))
    assert f"Why {a['scores']['geo']}?" not in page and 'class="why-score"' not in page
    assert f'class="ring-num">{a["scores"]["geo"]}<' in page
    assert ex._apportion([9.28, 3.61, 3.09, 2.58, 1.55], 20) == [9, 4, 3, 3, 1]


def test_insights_show_the_whole_finding_and_what_fixing_it_is_worth():
    a = example("en")
    a["business"]["platform"] = {"id": "wix", "name": "Wix", "seo_plugin": None}
    geo, seo = a["sections"]["geo"]["checks"], a["sections"]["seo"]["checks"]
    ins = next(i for i in a["insights"] if i["id"] == "geo:schema")
    assert ins["related"] == ["seo:structured_data"]
    check = next(c for c in geo if c["id"] == "schema")
    check["found"] = ("Two WhatsApp numbers: 050-111-2222 on the homepage, 052-333-4444 on /contact and /faq. "
                      "Where each number appears: the button on every page.")
    ins["evidence"] = check["found"][:40] + "…"                   # the API shortens long evidence
    page = body(render(a))
    item = page.split(f"<h3>{esc(ins['title'])}</h3>", 1)[1].split("</li>\n", 1)[0]
    assert f"<span>{esc(check['found'])}</span>" in item and "…" not in item
    related = next(c for c in seo if c["id"] == "structured_data")
    assert "Also found (1)" in item and esc(related["found"]) in item
    geo_after, seo_after = score_after(geo, {"schema"}), score_after(seo, {"structured_data"})
    assert (f"<strong>Expected result:</strong> your AI readiness score goes from {a['scores']['geo']} to about "
            f"{geo_after}; your SEO score goes from {a['scores']['seo']} to about {seo_after}.") in item
    assert "<strong>Where to do it on Wix:</strong>" in item
    assert item.index('class="found') < item.index('class="gain') < item.index('class="todo"')
    # sample-data insights promise no score change; an unknown platform gets plain "Where to do it"
    demo = next(i for i in a["insights"] if i["demo"])
    demo_item = page.split(f"<h3>{esc(demo['title'])}</h3>", 1)[1].split("</li>\n", 1)[0]
    assert "Expected result" not in demo_item
    plain = body(render(example("en")))
    assert "<strong>Where to do it:</strong>" in plain and "Where to do it on" not in plain
    he = body(render(example("he")))
    assert "התוצאה הצפויה:" in he and "ציון המוכנות ל-AI עולה מ-" in he


def test_crawler_access_table_says_what_each_rule_means():
    a = example("en")
    crawlers = a["sections"]["geo"]["crawlers"]
    training = [c for c in crawlers if c["kind"] == "training"]
    training[0]["allowed"], training[1]["allowed"] = False, None
    page = body(render(a))
    sec = page.split('id="sec-crawlers"', 1)[1].split("</section>", 1)[0]
    search_part, training_part = sec.split("Crawlers that collect text to train AI models", 1)
    for c in crawlers:
        assert f'class="bot">{c["bot"]}</bdi>' in (training_part if c["kind"] == "training" else search_part)

    def row(part, bot):
        return part.split(f'class="bot">{bot}</bdi>', 1)[1].split("</tr>", 1)[0]
    blocked = next(c for c in crawlers if c["kind"] == "search" and c["allowed"] is False)
    assert ">Blocked<" in row(search_part, blocked["bot"]) and "can&#39;t quote or recommend" in row(search_part, blocked["bot"])
    allowed = next(c for c in crawlers if c["kind"] == "search" and c["allowed"] is True)
    assert ">Allowed<" in row(search_part, allowed["bot"]) and "can find, quote and recommend" in row(search_part, allowed["bot"])
    assert "doesn&#39;t stop AI search tools from citing you" in row(training_part, training[0]["bot"])
    assert ">Unknown<" in row(training_part, training[1]["bot"])
    assert "When we visited as an AI crawler" in sec and "may be turned away too" not in sec
    # a firewall turned our AI-crawler visit away: robots.txt "Allowed" alone would mislead
    view = next(c for c in a["sections"]["geo"]["checks"] if c["id"] == "crawler_view")
    view.update(status="fail", found="Visiting as OAI-SearchBot got a block page.", fix="Allow AI crawlers.")
    sec = body(render(a)).split('id="sec-crawlers"', 1)[1].split("</section>", 1)[0]
    assert sec.index("Visiting as OAI-SearchBot got a block page.") < sec.index("<table")
    assert "<strong>How to fix it:</strong> Allow AI crawlers." in sec
    search_part, training_part = sec.split("Crawlers that collect text to train AI models", 1)
    assert "may be turned away too" in row(search_part, allowed["bot"])
    assert "may be turned away too" not in row(search_part, blocked["bot"]) + training_part


def test_business_card_says_what_is_missing_and_names_the_platform_once():
    a = example("en")                                      # the sample bakery shows no email
    page = body(render(a))
    assert '<div class="missing"><dt>Not found on your site</dt><dd>Email</dd></div>' in page
    assert "What an AI assistant can learn about you from your site." in page
    a["business"]["platform"] = {"id": "wordpress", "name": "WordPress + Yoast SEO", "seo_plugin": "yoast"}
    page = body(render(a))
    assert "WordPress + Yoast SEO" in page and "SEO plugin:" not in page
    a["business"]["platform"] = {"id": "wordpress", "name": "WordPress", "seo_plugin": "The SEO Framework"}
    assert "WordPress · SEO plugin: The SEO Framework" in body(render(a))
    # behind a wall the facts are hidden, not missing; an unfinished analysis isn't judged either
    assert "Not found on your site" not in body(render(unreadable("blocked", "Refused with HTTP 403.")))
    running = example("en")
    running["status"] = "running"
    assert "Not found on your site" not in body(render(running))


@pytest.mark.parametrize("lang", ["he", "en"])
def test_explainer_glossary_and_next_steps_come_after_what_to_do(lang):
    a = example(lang)
    T = ex.TEXT[lang]
    page = body(render(a))
    assert f"<summary>{T['explain_title']}</summary>" in page and T["explain_2"] in page
    glossary = page.split('id="sec-glossary"', 1)[1].split("</section>", 1)[0]
    for term in ("GEO", "SEO", "schema.org", "robots.txt", "Core Web Vitals"):
        assert f'<bdi dir="ltr">{term}</bdi>' in glossary
    assert T["g_crawler"] in glossary and esc(T["g_robots"]) in glossary
    nxt = page.split('id="sec-next"', 1)[1].split("</section>", 1)[0]
    first = next(i for i in a["insights"] if not i["demo"])
    assert esc(first["title"]) in nxt
    assert '<bdi dir="ltr">demo-bakery.co.il</bdi>' in nxt and f'<bdi dir="ltr">{ex.fmt_date(a["created_at"])}</bdi>' in nxt
    assert f'<bdi dir="ltr">{a["meta"]["result_version"]}</bdi>' in page.split('class="export-foot"', 1)[1]
    # the busy owner still sees the scores and what to do first before any of the detail
    order = ['class="scores"', 'class="card explain"', 'id="fixes-title"', 'id="sec-crawlers"', 'id="sec-checked"',
             'id="sec-speed"', 'id="sec-ai"', 'id="sec-plan"', 'id="sec-glossary"', 'id="sec-next"']
    assert [page.index(x) for x in order] == sorted(page.index(x) for x in order)
    assert '<details class="why-score">' in page and "<details open" not in page     # detail starts folded


def test_new_parts_escape_site_text_and_show_no_codes():
    a = example("en")
    geo = a["sections"]["geo"]["checks"]
    view = next(c for c in geo if c["id"] == "crawler_view")
    view.update(status="fail", found=EVIL, fix=EVIL_ATTR)
    geo[0].update(why=EVIL, fix=EVIL_ATTR, note=EVIL, title=EVIL)
    seo_sd = next(c for c in a["sections"]["seo"]["checks"] if c["id"] == "structured_data")
    seo_sd.update(found=EVIL, title=EVIL_ATTR)
    a["sections"]["geo"]["crawlers"][1].update(purpose=EVIL, note=EVIL_ATTR)
    a["business"]["platform"] = {"id": "wordpress", "name": EVIL, "seo_plugin": EVIL_ATTR}
    a["meta"]["result_version"] = EVIL
    html = render(a)
    assert_standalone(html)
    assert EVIL not in html and EVIL_ATTR not in html and html.count("<script") == 1
    # ids and codes never show: plugin / platform ids, the AI question type
    b = example("en")
    b["business"]["platform"] = {"id": "wordpress", "name": "WordPress + Rank Math", "seo_plugin": "rankmath"}
    text = visible(render(b))
    assert not internal_ids(b, text), internal_ids(b, text)
    assert not re.search(r"\b(?:rankmath|yoast|wordpress|discovery|crawler_view|structured_data)\b", text)


def fake_export_md(monkeypatch) -> list:
    """web.export_md as another agent writes it: render_markdown(analysis, *, lang=None) -> str."""
    import sys
    import types
    calls: list = []

    def render_markdown(analysis: dict, *, lang: str | None = None) -> str:
        calls.append((analysis["lang"], lang))
        return f"# {analysis['business']['domain']} ({analysis['lang']})\n"
    fake = types.ModuleType("web.export_md")
    fake.render_markdown = render_markdown
    monkeypatch.setitem(sys.modules, "web.export_md", fake)
    return calls


def test_format_option_writes_markdown_through_export_md(tmp_path, monkeypatch, capsys):
    calls = fake_export_md(monkeypatch)
    src = tmp_path / "in"
    src.mkdir()
    for lang, path in EXAMPLES.items():
        (src / f"bakery.{lang}.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    out = tmp_path / "md"
    assert ex.main([str(src), "--out", str(out), "--format", "md"]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["bakery.en.md", "bakery.he.md", "index.md"]
    assert (out / "bakery.he.md").read_text(encoding="utf-8") == "# demo-bakery.co.il (he)\n"
    assert calls == [("en", None), ("he", None)]
    index = (out / "index.md").read_text(encoding="utf-8")
    assert index.startswith("# דוחות GEO\n") and "[bakery.he.md](bakery.he.md)" in index
    assert "[bakery.en.md](bakery.en.md)" in index and "מאפיית השקד (demo-bakery.co.il)" in index
    assert "bakery.he.md" in capsys.readouterr().out
    # both formats, --lang passed through; the default stays HTML only
    out2 = tmp_path / "both"
    assert ex.main([str(src), "--out", str(out2), "--format", "both", "--lang", "en"]) == 0
    assert sorted(p.name for p in out2.iterdir()) == ["bakery.en.html", "bakery.en.md", "bakery.he.html",
                                                       "bakery.he.md", "index.html", "index.md"]
    assert calls[-1] == ("he", "en") and "1 report." not in (out2 / "index.md").read_text(encoding="utf-8")
    out3 = tmp_path / "html"
    assert ex.main([str(src / "bakery.en.json"), "--out", str(out3)]) == 0
    assert sorted(p.name for p in out3.iterdir()) == ["bakery.en.html", "index.html"] and len(calls) == 4
    assert "1 report. Click the site to open it." in (out3 / "index.html").read_text(encoding="utf-8")


def test_format_md_without_export_md_says_so_and_writes_nothing(tmp_path, monkeypatch, capsys):
    import sys
    monkeypatch.setitem(sys.modules, "web.export_md", None)          # as if the module weren't there
    out = tmp_path / "o"
    assert ex.main([str(EXAMPLES["en"]), "--out", str(out), "--format", "md"]) == 2
    err = capsys.readouterr().err
    assert "web/export_md.py" in err and "--format html" in err and "Traceback" not in err
    assert not out.exists()
