"""Export API v1 analyses as standalone, readable HTML reports: one file per analysis plus an index.html.

    python -m web.export_report reports/api_live/classerica.he.json ... --out reports/api_live/html [--lang he|en]
                                [--format html|md|both]

`--format md` (or `both`) also writes <site>.<lang>.md + index.md through web/export_md.py's render_markdown()
(Markdown for AI agents, a separate module loaded only then).

Each file opens by double-click, offline: the website's CSS (web/static/app.css) and export.css are inlined,
nothing is fetched, and the only script is an optional copy button (code is readable without it). Hebrew
pages are RTL; code snippets stay LTR. Every value from the analysis goes through Jinja's autoescape;
links are made only from http(s) addresses. `--lang` switches the page's labels; the analysis texts stay
in the language the analysis was created in (the page says so). Shape of the input: docs/API.md."""

from __future__ import annotations

import argparse
import glob
import importlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup, escape

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "templates" / "export"
CSS_FILES = (HERE / "static" / "app.css", TEMPLATES / "export.css")
LANGS = ("he", "en")
TOP_N = 5                       # "do these first"; the rest of the insights come below
STATUSES = ("fail", "warn", "unknown", "pass", "info")      # also the order checks are listed in
ICONS = {"pass": "✓", "warn": "!", "fail": "✕", "info": "i", "unknown": "?"}
IMPACTS, EFFORTS = ("high", "medium", "low"), ("easy", "medium", "hard")
SOURCES = ("geo", "seo", "ai_presence")
SECTION_STATES = ("done", "skipped", "error", "pending")
PROBLEM_KINDS = ("placeholder", "challenge", "blocked", "unreachable")     # sections.geo.problem.kind

TEXT: dict[str, dict[str, str]] = {"en": {
    "site_name": "Business Visibility Check", "dir": "ltr", "lang_he": "Hebrew", "lang_en": "English",
    "doc_title": "Report for {domain}", "kicker": "AI visibility (GEO) and SEO report",
    "analysed_on": "Analysed on {date}", "all_reports": "All reports",
    "lang_note": "The texts of this analysis are in {lang}, the language it was created in; only the labels "
                 "on this page are in English.",
    "sample_site": "Sample site: this analysis read the bundled sample bakery, not the address that was asked for.",
    "not_finished": "This analysis isn't finished (status: {status}), so some parts may be missing.",
    "failed_title": "The analysis failed", "problem_title": "We couldn't read the site properly",
    "pk_placeholder": "Your site isn't live yet", "pk_challenge": "A bot check hides your site from AI assistants",
    "pk_blocked": "Your site turns automated visitors away", "pk_unreachable": "Your site didn't answer",
    "scores_na_both": "No AI readiness (GEO) or SEO score: they can't be measured until this is fixed.",
    "facts_title": "About the business", "f_name": "Name", "f_category": "Category", "f_city": "City",
    "f_country": "Country", "f_phone": "Phone", "f_email": "Email", "f_site": "Website",
    "f_final": "Ended up at", "f_platform": "Website platform", "f_seo_plugin": "SEO plugin: {name}",
    "f_profile": "Business type", "f_profile_reason": "Why this type",
    "src_detected": "detected", "src_chosen": "chosen", "src_default": "default",
    "scores_title": "Scores", "score_geo": "AI readiness (GEO)", "score_seo": "SEO", "out_of": "out of 100",
    "na_title": "Can't be measured", "geo_na": "The AI readiness score couldn't be calculated.",
    "seo_na": "No SEO check could run on this site.",
    "geo_good": "AI assistants can read and understand your site well.",
    "geo_ok": "A good base, but some details AI assistants look for are missing.",
    "geo_poor": "AI assistants struggle to find and understand your business.",
    "seo_good": "Your SEO basics are in good shape.", "seo_ok": "A few fixes will help you rank higher on Google.",
    "seo_poor": "Important basics are missing for showing up on Google.",
    "insights_title": "What to do, in order", "insights_top": "Do these first", "insights_rest": "Then these",
    "insights_none": "No fixes to suggest.",
    "src_geo": "AI readiness", "src_seo": "SEO", "src_ai_presence": "AI presence",
"impact_high": "High impact", "impact_medium": "Medium impact",
    "impact_low": "Low impact", "effort_easy": "Easy to do", "effort_medium": "Takes some work", "effort_hard": "A bigger job",
    "optional_tag": "Nice to have", "sample_tag": "Sample data", "why_label": "Why it matters",
    "how_label": "What to do", "found_label": "What we found",
    "related_label": "This also fixes", "copy": "Copy", "copied": "Copied",
    "details_title": "The details",
    "st_pass": "Good", "st_warn": "Partly", "st_fail": "Missing", "st_info": "For your information",
    "st_unknown": "Unknown", "less_note": "This matters less for your business type, so it isn't part of the score.",
    "sec_done": "Done", "sec_skipped": "Not run", "sec_error": "Didn't run", "sec_pending": "Not finished",
    "cnt_fail": "{n} to fix", "cnt_warn": "{n} to improve", "cnt_pass": "{n} fine",
    "cnt_unknown": "{n} couldn't be checked", "cnt_info": "{n} for your information",
    "sec_geo": "AI readiness (GEO)",
    "crawlers_title": "Can AI crawlers get in? (robots.txt)", "c_bot": "Crawler", "c_purpose": "Used for", "c_kind": "Kind",
    "c_allowed": "Allowed?", "kind_search": "search", "kind_training": "training (not scored)",
    "yes": "Yes", "no": "No", "unknown": "Unknown", "notes_title": "Good to know",
    "sec_seo": "SEO basics",
    "sec_speed": "Speed (Google PageSpeed)",
    "sec_speed_intro": "How fast the homepage loads on a phone, measured by Google PageSpeed.",
    "speed_perf": "Mobile performance score", "speed_lab": "Lab measurements",
    "speed_field": "Real visitors (Chrome data): {overall}", "speed_opps": "Biggest savings",
    "opp_line": "about {ms} faster", "cat_good": "fast", "cat_ok": "average", "cat_poor": "slow", "cat_na": "",
    "m_lcp": "Main content load (LCP)", "m_cls": "Layout stability (CLS)", "m_tbt": "Blocking time (TBT)",
    "m_fcp": "First content shown (FCP)", "m_si": "Speed index", "m_inp": "Response to taps (INP)",
    "sec_ai": "AI presence: do AI assistants recommend you?",
    "sec_ai_intro": "We asked AI assistants recommendation questions in your field, and one question by name.",
    "ai_demo_label": "Sample data — the real check runs when you connect an AI API key",
    "ai_demo_note": "These answers and the other businesses' names are made up, to show what this part will look like.",
    "ai_rate": "Named in {pct}% of the recommendation answers", "ai_no_rate": "No mention rate yet.",
    "ai_engines": "By assistant", "e_label": "Assistant", "e_asked": "Asked", "e_mentioned": "Named you",
    "e_recommended": "Recommended you", "e_cited": "Cited your site", "e_rank": "Best place",
    "e_brand": "Knows your name", "e_errors": "Errors", "ai_competitors": "Other businesses named",
    "ai_sources": "Sources the assistants relied on", "ai_own_site": "your site",
    "ai_questions": "The questions we asked", "q_discovery": "recommendation", "q_brand": "by name",
    "ai_answers": "The answers ({n})", "ans_named": "named you", "ans_not_named": "didn't name you",
    "ans_rank": "place {rank}", "ans_own": "cited your site", "ans_error": "no answer (error)",
    "ans_others": "Also named",
    "sec_plan": "AI-written plan", "sec_plan_intro": "A short plan written from the whole analysis.",
    "plan_demo_label": "Sample plan — built from a template. The AI-written plan runs when you connect an API key.",
    "plan_steps": "Steps", "quick_wins": "Quick wins",
    "f_analysed": "Analysis date: {date}", "f_updated": "Last updated: {date}", "f_api": "Report format: API v{v}",
"f_exported": "Exported {date}",
    "footer_poc": "Early preview. Exported from the GEO toolkit API v1.",
    "index_title": "GEO reports", "index_intro": "{n} reports. Click a site to open its report.",
    "index_intro_one": "1 report. Click the site to open it.",
    "col_site": "Business","col_profile": "Business type",
    "col_geo": "AI readiness (GEO)", "col_seo": "SEO",
    "band_good": "Good",
    "band_ok": "Fair",
    "band_poor": "Needs work",
    "na_placeholder": "We couldn't measure this because your homepage is still a 'coming soon' page.",
    "na_challenge": "We couldn't measure this because a bot check on your site keeps AI crawlers (and us) out.",
    "na_blocked": "We couldn't measure this because your site's firewall turns automated visitors away, AI crawlers included.",
    "na_unreachable": "We couldn't measure this because your site didn't answer.",
    "copy_code": "Copy this code",
    "copy_text": "Copy this text",
    "file_hint": "file: {name}",
    "speed_not_measured": "Not measured yet",
    "checked_title": "Everything we checked",
    "checked_intro": "Each check in one line: ✓ fine, ! could be better, ✕ missing, ? couldn't check, i for your information.",
    "country_IL": "Israel",
    "country_US": "United States",
    "col_first": "First thing to fix",
    "report_in": "{lang} report",
    "nothing_urgent": "Nothing urgent",
    "ai_other_lang": "The questions were asked in {lang}, the language this analysis was first run in.",
    "plan_other_lang": "This plan was written in {lang}, the language this analysis was first run in.",
    "na_cell": "n/a", "sample_short": "sample",
}, "he": {
    "site_name": "בדיקת נראות לעסקים", "dir": "rtl", "lang_he": "עברית", "lang_en": "אנגלית",
    "doc_title": "הדוח של {domain}", "kicker": "דוח נראות ב-AI (GEO) ו-SEO",
    "analysed_on": "נבדק ב-{date}", "all_reports": "כל הדוחות",
    "lang_note": "הטקסטים של הניתוח כתובים ב{lang}, השפה שבה הוא נוצר; רק הכותרות בעמוד הזה בעברית.",
    "sample_site": "אתר לדוגמה: הניתוח הזה קרא את אתר המאפייה לדוגמה, לא את הכתובת שהתבקשה.",
    "not_finished": "הניתוח הזה עוד לא הסתיים (מצב: {status}), ולכן ייתכן שחלקים חסרים.",
    "failed_title": "הניתוח נכשל", "problem_title": "לא הצלחנו לקרוא את האתר כמו שצריך",
    "pk_placeholder": "האתר שלכם עוד לא באוויר", "pk_challenge": "בדיקת רובוטים מסתירה את האתר מעוזרי AI",
    "pk_blocked": "האתר שלכם חוסם מבקרים אוטומטיים", "pk_unreachable": "האתר שלכם לא ענה",
    "scores_na_both": "אין ציון מוכנות ל-AI (GEO) ואין ציון SEO: אי אפשר למדוד אותם עד שזה יתוקן.",
    "facts_title": "על העסק", "f_name": "שם", "f_category": "תחום", "f_city": "עיר", "f_country": "מדינה",
    "f_phone": "טלפון", "f_email": "אימייל", "f_site": "אתר", "f_final": "הגענו בסוף אל",
    "f_platform": "פלטפורמת האתר", "f_seo_plugin": "תוסף SEO: {name}",
    "f_profile": "סוג העסק", "f_profile_reason": "למה הסוג הזה",
    "src_detected": "זוהה אוטומטית", "src_chosen": "נבחר", "src_default": "ברירת מחדל",
    "scores_title": "ציונים", "score_geo": "מוכנות ל-AI (GEO)", "score_seo": "SEO", "out_of": "מתוך 100",
    "na_title": "אי אפשר למדוד", "geo_na": "לא הצלחנו לחשב את ציון המוכנות ל-AI.",
    "seo_na": "אף בדיקת SEO לא הצליחה לרוץ על האתר הזה.",
    "geo_good": "עוזרי AI יכולים לקרוא ולהבין את האתר שלכם היטב.",
    "geo_ok": "בסיס טוב, אבל חסרים פרטים שעוזרי AI מחפשים.",
    "geo_poor": "לעוזרי AI קשה למצוא ולהבין את העסק שלכם.",
    "seo_good": "יסודות ה-SEO במצב טוב.", "seo_ok": "כמה תיקונים יעזרו לכם להופיע גבוה יותר בגוגל.",
    "seo_poor": "חסרים יסודות חשובים כדי להופיע בגוגל.",
    "insights_title": "מה לעשות, לפי הסדר", "insights_top": "התחילו מאלה", "insights_rest": "ואחר כך אלה",
    "insights_none": "אין תיקונים להציע.",
    "src_geo": "מוכנות ל-AI", "src_seo": "SEO", "src_ai_presence": "נוכחות ב-AI",
"impact_high": "השפעה גבוהה", "impact_medium": "השפעה בינונית",
    "impact_low": "השפעה נמוכה", "effort_easy": "קל לביצוע", "effort_medium": "דורש קצת עבודה", "effort_hard": "עבודה גדולה יותר",
    "optional_tag": "לא חובה", "sample_tag": "נתונים לדוגמה", "why_label": "למה זה חשוב",
    "how_label": "מה לעשות", "found_label": "מה מצאנו",
    "related_label": "זה מתקן גם", "copy": "העתקה", "copied": "הועתק",
    "details_title": "הפירוט",
    "st_pass": "תקין", "st_warn": "חלקי", "st_fail": "חסר", "st_info": "לידיעה", "st_unknown": "לא ידוע",
    "less_note": "הבדיקה הזו פחות חשובה לסוג העסק שלכם, ולכן היא לא נכללת בציון.",
    "sec_done": "הושלם", "sec_skipped": "לא בוצע", "sec_error": "לא רץ", "sec_pending": "לא הסתיים",
    "cnt_fail": "{n} לתיקון", "cnt_warn": "{n} לשיפור", "cnt_pass": "{n} תקינים",
    "cnt_unknown": "{n} לא נבדקו", "cnt_info": "{n} לידיעה",
    "sec_geo": "מוכנות ל-AI (GEO)",
    "crawlers_title": "האם סורקי AI יכולים להיכנס? (robots.txt)", "c_bot": "סורק", "c_purpose": "משמש ל", "c_kind": "סוג",
    "c_allowed": "מורשה?", "kind_search": "חיפוש", "kind_training": "אימון (לא נכלל בציון)",
    "yes": "כן", "no": "לא", "unknown": "לא ידוע", "notes_title": "שימו לב",
    "sec_seo": "יסודות SEO",
    "sec_speed": "מהירות (Google PageSpeed)",
    "sec_speed_intro": "כמה מהר דף הבית נטען בטלפון, לפי Google PageSpeed.",
    "speed_perf": "ציון ביצועים בנייד", "speed_lab": "מדידות מעבדה",
    "speed_field": "מבקרים אמיתיים (נתוני Chrome): {overall}", "speed_opps": "החיסכון הגדול ביותר",
    "opp_line": "מהיר יותר בכ-{ms}", "cat_good": "מהיר", "cat_ok": "בינוני", "cat_poor": "איטי", "cat_na": "",
    "m_lcp": "טעינת התוכן העיקרי (LCP)", "m_cls": "יציבות העמוד (CLS)", "m_tbt": "זמן חסימה (TBT)",
    "m_fcp": "הופעת התוכן הראשון (FCP)", "m_si": "מדד מהירות (Speed Index)", "m_inp": "תגובה ללחיצות (INP)",
    "sec_ai": "נוכחות ב-AI: האם עוזרי AI ממליצים עליכם?",
    "sec_ai_intro": "שאלנו עוזרי AI שאלות המלצה בתחום שלכם, ושאלה אחת לפי שם העסק.",
    "ai_demo_label": "נתונים לדוגמה — הבדיקה האמיתית רצה כשמחברים מפתח API של AI",
    "ai_demo_note": "התשובות והשמות של העסקים האחרים הומצאו, כדי להראות איך החלק הזה ייראה.",
    "ai_rate": "הוזכרתם ב-{pct}% מתשובות ההמלצה", "ai_no_rate": "עוד אין שיעור אזכורים.",
    "ai_engines": "לפי עוזר", "e_label": "עוזר", "e_asked": "נשאל", "e_mentioned": "הזכיר אתכם",
    "e_recommended": "המליץ עליכם", "e_cited": "ציטט את האתר", "e_rank": "המקום הכי גבוה",
    "e_brand": "מכיר את השם", "e_errors": "שגיאות", "ai_competitors": "עסקים אחרים שהוזכרו",
    "ai_sources": "מקורות שעוזרי ה-AI הסתמכו עליהם", "ai_own_site": "האתר שלכם",
    "ai_questions": "השאלות ששאלנו", "q_discovery": "המלצה", "q_brand": "לפי שם",
    "ai_answers": "התשובות ({n})", "ans_named": "הזכיר אתכם", "ans_not_named": "לא הזכיר אתכם",
    "ans_rank": "מקום {rank}", "ans_own": "ציטט את האתר שלכם", "ans_error": "אין תשובה (שגיאה)",
    "ans_others": "הוזכרו גם",
    "sec_plan": "תוכנית פעולה שנכתבה ב-AI", "sec_plan_intro": "תוכנית קצרה שנכתבה מתוך הניתוח כולו.",
    "plan_demo_label": "תוכנית לדוגמה — נבנתה מתבנית. התוכנית שנכתבת ב-AI רצה כשמחברים מפתח API.",
    "plan_steps": "צעדים", "quick_wins": "צעדים מהירים",
    "f_analysed": "תאריך הניתוח: {date}", "f_updated": "עודכן לאחרונה: {date}", "f_api": "פורמט הדוח: API v{v}",
"f_exported": "יוצא ב-{date}",
    "footer_poc": "גרסת ניסיון. יוצא מ-API v1 של ערכת ה-GEO.",
    "index_title": "דוחות GEO", "index_intro": "{n} דוחות. לחצו על אתר כדי לפתוח את הדוח שלו.",
    "index_intro_one": "דוח אחד. לחצו על האתר כדי לפתוח אותו.",
    "col_site": "עסק","col_profile": "סוג העסק",
    "col_geo": "מוכנות ל-AI (GEO)", "col_seo": "SEO",
    "band_good": "טוב",
    "band_ok": "סביר",
    "band_poor": "דורש עבודה",
    "na_placeholder": "לא הצלחנו למדוד, כי דף הבית עדיין דף „בקרוב”.",
    "na_challenge": "לא הצלחנו למדוד, כי בדיקת רובוטים באתר חוסמת את סורקי ה-AI (וגם אותנו).",
    "na_blocked": "לא הצלחנו למדוד, כי חומת האש של האתר דוחה מבקרים אוטומטיים, כולל סורקי AI.",
    "na_unreachable": "לא הצלחנו למדוד, כי האתר לא ענה.",
    "copy_code": "העתיקו את הקוד הזה",
    "copy_text": "העתיקו את הטקסט הזה",
    "file_hint": "קובץ: {name}",
    "speed_not_measured": "עוד לא נמדד",
    "checked_title": "כל מה שבדקנו",
    "checked_intro": "כל בדיקה בשורה אחת: ✓ תקין, ! אפשר לשפר, ✕ חסר, ? לא הצלחנו לבדוק, i לידיעה.",
    "country_IL": "ישראל",
    "country_US": "ארצות הברית",
    "col_first": "הדבר הראשון לתקן",
    "report_in": "דוח ב{lang}",
    "nothing_urgent": "אין משהו דחוף",
    "ai_other_lang": "השאלות נשאלו ב{lang}, השפה שבה הניתוח הורץ לראשונה.",
    "plan_other_lang": "התוכנית נכתבה ב{lang}, השפה שבה הניתוח הורץ לראשונה.",
    "na_cell": "לא נמדד", "sample_short": "לדוגמה",
}}

# The fuller report: business card, why each score, crawler access, deeper insights, glossary, next steps.
TEXT["en"].update({
    "facts_intro": "What an AI assistant can learn about you from your site.",
    "f_missing": "Not found on your site",
    "why_score": "Why {score}?",
    "why_score_intro": "Each check is worth a share of the 100 points, by how much it matters for your kind of business. "
                       "A missing item loses its whole share; one that's partly there loses half.",
    "lost_title": "Where the points went", "pts_lost": "−{n}", "pts_tiny": "under 1",
    "earned_title": "Full marks ({n})", "not_counted_title": "Not counted in the score ({n})",
    "not_counted_note": "For your information, couldn't be checked, or matters less for your business type.",
    "sum_line": "100 − {lost} = {score}",
    "explain_title": "What is GEO?",
    "explain_1": "GEO (Generative Engine Optimization) is like SEO, but for AI assistants.",
    "explain_2": "When someone asks ChatGPT, Gemini, Claude or Perplexity to recommend a business, the assistant "
                 "answers from what it can read about businesses online, starting with their own websites.",
    "explain_3": "Your AI readiness (GEO) score shows how easy your site makes it for them to read, understand and "
                 "recommend you. The SEO score covers the basics Google looks at.",
    "expected_label": "Expected result",
    "gain_geo": "your AI readiness score goes from {now} to about {after}",
    "gain_seo": "your SEO score goes from {now} to about {after}",
    "also_found": "Also found", "where_on": "Where to do it on {platform}", "where_generic": "Where to do it",
    "fix_label": "How to fix it", "worth": "Worth about {n} of the 100 points.",
    "not_scored": "Not counted in the score.",
    "checked_more": "Click a line for what we found, why it matters and how to fix it.",
    "crawl_title": "Can AI assistants get in?",
    "crawl_intro": "Every AI assistant reads websites with its own crawler (a program that visits pages). Your "
                   "robots.txt file says which crawlers may come in.",
    "crawl_search": "Crawlers that find you for answers (part of the score)",
    "crawl_training": "Crawlers that collect text to train AI models (shown separately, not scored)",
    "c_robots": "robots.txt says", "c_means": "What it means", "c_allow": "Allowed", "c_block": "Blocked",
    "mean_search_yes": "It can read your site, so this tool can find, quote and recommend you.",
    "mean_search_no": "It can't read your site, so this tool can't quote or recommend what's on it.",
    "mean_train_yes": "Your text may be used to train future AI models.",
    "mean_train_no": "Your text isn't used for training. This doesn't stop AI search tools from citing you.",
    "mean_unknown": "We couldn't tell what your robots.txt allows for it.",
    "mean_search_wall": "robots.txt lets it in, but your firewall or bot protection turned away the AI crawlers "
                        "we tried (see above), so it may be turned away too.",
    "mean_search_diff": "robots.txt lets it in, but the AI crawlers we tried got a different version of your page "
                        "than visitors do (see above).",
    "crawl_view_title": "When we visited as an AI crawler",
    "ai_engines_intro": "Per assistant: how many questions we asked, and how often it named you, recommended you "
                        "or cited your website.",
    "glossary_title": "Words in this report",
    "g_geo": "Making your business easy for AI assistants (ChatGPT, Gemini, Claude, Perplexity, Google's AI "
             "Overviews) to find, understand and recommend.",
    "g_seo": "Search engine optimization: the basics that help your site show up in Google's results.",
    "g_schema": "A shared way to label facts on your site (name, address, phone, hours) in code that machines "
                "read reliably. Visitors don't see it.",
    "g_robots": "A small file at the root of your site that tells crawlers which parts they may read.",
    "g_crawler": "Crawler", "g_crawler_text": "A program that visits websites and reads them for a search engine "
                                              "or an AI assistant.",
    "g_cwv": "Google's measures of how a page feels to visitors: how fast the main content shows (LCP), how "
             "quickly it reacts to taps (INP) and how steady the layout is (CLS).",
    "next_title": "Next steps",
    "next_first": "Start with the first item in “What to do, in order”: {title}.",
    "next_recheck": "Re-check after you fix these: run a new analysis of {domain} once your changes are live, "
                    "and compare the scores with this report from {date}.",
    "next_wait": "AI assistants and Google read sites again from time to time, so it can take a while before "
                 "their answers change.",
    "f_result": "Data version: {v}",
})
TEXT["he"].update({
    "facts_intro": "מה עוזר AI יכול ללמוד עליכם מהאתר.",
    "f_missing": "לא מצאנו באתר",
    "why_score": "למה {score}?",
    "why_score_intro": "כל בדיקה שווה חלק מ-100 הנקודות, לפי כמה היא חשובה לסוג העסק שלכם. פריט שחסר מפסיד את "
                       "כל החלק שלו, ופריט שקיים חלקית מפסיד חצי.",
    "lost_title": "איפה הלכו הנקודות", "pts_lost": "−{n}", "pts_tiny": "פחות מ-1",
    "earned_title": "ציון מלא ({n})", "not_counted_title": "לא נכלל בציון ({n})",
    "not_counted_note": "לידיעה, לא הצלחנו לבדוק, או פחות חשוב לסוג העסק שלכם.",
    "sum_line": "100 − {lost} = {score}",
    "explain_title": "מה זה GEO?",
    "explain_1": "‏GEO ‏(Generative Engine Optimization) הוא כמו קידום אתרים, אבל לעוזרי AI.",
    "explain_2": "כשמישהו מבקש מ-ChatGPT, ‏Gemini, ‏Claude או Perplexity להמליץ על עסק, העוזר עונה ממה שהוא יכול "
                 "לקרוא על עסקים ברשת, ובראש ובראשונה מהאתרים שלהם.",
    "explain_3": "ציון המוכנות ל-AI (GEO) מראה כמה קל לו לקרוא את האתר שלכם, להבין אותו ולהמליץ עליכם. ציון "
                 "ה-SEO בודק את היסודות שגוגל מסתכל עליהם.",
    "expected_label": "התוצאה הצפויה",
    "gain_geo": "ציון המוכנות ל-AI עולה מ-{now} ל-{after} בערך",
    "gain_seo": "ציון ה-SEO עולה מ-{now} ל-{after} בערך",
    "also_found": "עוד מצאנו", "where_on": "איפה עושים את זה ב-{platform}", "where_generic": "איפה עושים את זה",
    "fix_label": "איך מתקנים", "worth": "שווה בערך {n} מתוך 100 הנקודות.",
    "not_scored": "לא נכלל בציון.",
    "checked_more": "לחצו על שורה כדי לראות מה מצאנו, למה זה חשוב ואיך מתקנים.",
    "crawl_title": "האם עוזרי AI יכולים להיכנס?",
    "crawl_intro": "כל עוזר AI קורא אתרים בעזרת סורק משלו (תוכנה שמבקרת בעמודים). קובץ ה-robots.txt שלכם קובע "
                   "אילו סורקים מורשים להיכנס.",
    "crawl_search": "סורקים שמוצאים אתכם כדי לענות על שאלות (נכללים בציון)",
    "crawl_training": "סורקים שאוספים טקסט לאימון מודלים של AI (מוצגים בנפרד, לא נכללים בציון)",
    "c_robots": "מה קובע robots.txt", "c_means": "מה זה אומר", "c_allow": "מורשה", "c_block": "חסום",
    "mean_search_yes": "הוא יכול לקרוא את האתר, כך שהכלי הזה יכול למצוא אתכם, לצטט אתכם ולהמליץ עליכם.",
    "mean_search_no": "הוא לא יכול לקרוא את האתר, כך שהכלי הזה לא יכול לצטט את מה שכתוב בו או להמליץ עליו.",
    "mean_train_yes": "ייתכן שהטקסט שלכם ישמש לאימון מודלים עתידיים של AI.",
    "mean_train_no": "הטקסט שלכם לא משמש לאימון. זה לא מונע מכלי חיפוש של AI לצטט אתכם.",
    "mean_unknown": "לא הצלחנו לדעת מה קובץ ה-robots.txt מתיר לו.",
    "mean_search_wall": "קובץ ה-robots.txt מתיר לו להיכנס, אבל חומת האש או ההגנה מפני רובוטים דחתה את סורקי ה-AI "
                        "שניסינו (ראו למעלה), ולכן ייתכן שגם הוא נדחה.",
    "mean_search_diff": "קובץ ה-robots.txt מתיר לו להיכנס, אבל סורקי ה-AI שניסינו קיבלו גרסה אחרת של העמוד ממה "
                        "שמקבלים המבקרים (ראו למעלה).",
    "crawl_view_title": "כשביקרנו באתר כסורק AI",
    "ai_engines_intro": "לכל עוזר: כמה שאלות שאלנו, וכמה פעמים הוא הזכיר אתכם, המליץ עליכם או ציטט את האתר שלכם.",
    "glossary_title": "מילים שמופיעות בדוח",
    "g_geo": "להפוך את העסק שלכם לקל למציאה, להבנה ולהמלצה בעוזרי AI (ChatGPT, ‏Gemini, ‏Claude, ‏Perplexity "
             "והסיכומים של גוגל).",
    "g_seo": "קידום אתרים במנועי חיפוש: היסודות שעוזרים לאתר להופיע בתוצאות של גוגל.",
    "g_schema": "דרך משותפת לסמן עובדות באתר (שם, כתובת, טלפון, שעות) בקוד שמכונות קוראות בצורה אמינה. המבקרים "
                "לא רואים אותו.",
    "g_robots": "קובץ קטן בתיקייה הראשית של האתר שאומר לסורקים אילו חלקים מותר להם לקרוא.",
    "g_crawler": "סורק", "g_crawler_text": "תוכנה שמבקרת באתרים וקוראת אותם עבור מנוע חיפוש או עוזר AI.",
    "g_cwv": "המדדים של גוגל לחוויית המבקרים: כמה מהר מופיע התוכן העיקרי (LCP), כמה מהר העמוד מגיב ללחיצות "
             "(INP) וכמה הפריסה יציבה (CLS).",
    "next_title": "הצעדים הבאים",
    "next_first": "התחילו מהפריט הראשון ב„מה לעשות, לפי הסדר”: {title}.",
    "next_recheck": "בדקו שוב אחרי התיקונים: הריצו ניתוח חדש של {domain} כשהשינויים באוויר, והשוו את הציונים "
                    "לדוח הזה מ-{date}.",
    "next_wait": "עוזרי AI וגוגל קוראים אתרים מחדש מדי פעם, ולכן ייתכן שיעבור זמן עד שהתשובות שלהם ישתנו.",
    "f_result": "גרסת נתונים: {v}",
})


# ------------------------------------------------------------------ small helpers (defensive: any JSON goes)
def _s(v) -> str:
    return "" if v is None or isinstance(v, (dict, list)) else str(v)


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _l(v) -> list:
    return v if isinstance(v, list) else []


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _int(v):
    n = _num(v)
    return None if n is None else int(round(n))


def _one(v, allowed, default=""):
    v = _s(v)
    return v if v in allowed else default


def _http(url) -> str:
    """Only http(s) addresses become links (never javascript: or data:)."""
    url = _s(url).strip()
    return url if re.match(r"(?i)^https?://[^\s\"'<>]+$", url) else ""


def fmt_date(value) -> str:
    """ISO 8601 -> '2026-12-13 10:20 UTC'; anything else is shown as it is."""
    raw = _s(value).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def translator(lang: str):
    strings = TEXT[lang]

    def t(key: str, **kw) -> str:
        text = strings.get(key, TEXT["en"].get(key, key))
        return text.format(**kw) if kw else text
    t.lang = lang
    return t


def ltr_translator(lang: str):
    """Like translator(), but each value is an isolated LTR run (dates in a Hebrew sentence keep their order)."""
    strings = TEXT[lang]

    def tl(key: str, **kw) -> Markup:
        text = Markup(escape(strings.get(key, TEXT["en"].get(key, key))))
        return text.format(**{k: Markup('<bdi dir="ltr">{}</bdi>').format(v) for k, v in kw.items()})
    return tl


# ------------------------------------------------------------------ views (plain data for the templates)
def score_view(score, kind: str, t, problem_kind: str = "", detail: str = "") -> dict:
    """A big number with a plain verdict; null: one sentence on why it couldn't be measured (+ the API's words)."""
    n = _num(score)
    if n is None:
        if problem_kind:
            return {"score": None, "band": "na", "band_word": "", "text": t("na_" + problem_kind), "detail": detail}
        return {"score": None, "band": "na", "band_word": "", "text": detail or t(kind + "_na"), "detail": ""}
    n = max(0, min(100, int(round(n))))
    band = "good" if n >= 80 else "ok" if n >= 50 else "poor"
    return {"score": n, "band": band, "band_word": t("band_" + band), "text": t(f"{kind}_{band}"), "detail": ""}


def section_state(sec, t, not_done_label: str = "") -> dict:
    sec = _d(sec)
    status = _one(sec.get("status"), SECTION_STATES, "pending")
    label = not_done_label if not_done_label and status != "done" else t("sec_" + status)
    return {"status": status, "status_label": label, "message": _s(sec.get("message"))}


# ------------------------------------------------------------------ the scores, the way the audits compute them
POINTS = {"pass": 1.0, "warn": 0.5, "fail": 0.0}     # geo_audit.score() / geo_seo.score(); info and unknown don't count


def score_model(checks: list, api_score) -> dict | None:
    """The weights behind a GEO or SEO score: {total, earned, score}. None when the score is null or the checks don't
    add up to it: then no points are shown, rather than numbers that disagree with the score."""
    scored = [c for c in checks if c["weight"] > 0 and c["status"] in POINTS]
    total, n = sum(c["weight"] for c in scored), _num(api_score)
    if not total or n is None:
        return None
    earned = sum(POINTS[c["status"]] * c["weight"] for c in scored)
    if round(100 * earned / total) != round(n):
        return None
    return {"total": total, "earned": earned, "score": int(round(n))}


def _apportion(raw: list, target: int) -> list:
    """Whole numbers that add up to target (largest remainder), so '−9, −4, −3 ...' makes exactly 100 − score."""
    floors = [int(x) for x in raw]
    left = max(0, min(len(raw), target - sum(floors)))
    order = sorted(range(len(raw)), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in order[:left]:
        floors[i] += 1
    return floors


def breakdown_view(checks: list, model: dict | None, t) -> dict | None:
    """'Why 80?': the checks that cost points (most first), the ones with full marks, and the ones not counted."""
    if not model:
        return None
    losing = sorted((c for c in checks if c["lost"] > 0 and c["title"]), key=lambda c: -c["lost"])
    lost = 100 - model["score"]
    pts = _apportion([c["lost"] for c in losing], lost)
    return {"lost": [{"title": c["title"], "status": c["status"], "status_label": c["status_label"],
                      "points": t("pts_lost", n=p) if p else t("pts_tiny")} for c, p in zip(losing, pts)],
            "earned": [c["title"] for c in checks if c["status"] == "pass" and c["weight"] > 0 and c["title"]],
            "not_counted": [c["title"] for c in checks if (c["status"] not in POINTS or not c["weight"]) and c["title"]],
            "sum": t("sum_line", lost=lost, score=model["score"]), "score": model["score"]}


def score_after(checks: list, model: dict | None, fixed: set) -> int | None:
    """The score once the checks with these ids pass (what fixing an insight is worth); None if it changes nothing."""
    if not model or not fixed:
        return None
    extra = sum(c["weight"] * (1 - POINTS[c["status"]]) for c in checks
                if c["id"] in fixed and c["status"] in POINTS and c["weight"] > 0)
    after = round(100 * (model["earned"] + extra) / model["total"]) if extra else 0
    return after if after > model["score"] else None


def check_view(c: dict, t) -> dict:
    status = _one(c.get("status"), STATUSES, "unknown")
    less = bool(c.get("less_relevant"))
    return {"id": _s(c.get("id")), "status": status, "icon": ICONS[status],
            "status_label": _s(c.get("status_label")) or t("st_" + status),
            "title": _s(c.get("title")) or _s(c.get("id")), "found": _s(c.get("found")), "why": _s(c.get("why")),
            "fix": _s(c.get("fix")), "less": less, "note": _s(c.get("note")) or (t("less_note") if less else ""),
            "snippet": _s(c.get("snippet")), "weight": _num(c.get("weight")) or 0}


def check_line(c: dict) -> str:
    """The one plain line under a check in "Everything we checked"."""
    if c["less"]:
        return c["note"]
    return c["found"] or (c["why"] if c["status"] != "pass" else "")


def check_more(c: dict, t) -> list:
    """What a check's line opens to in "Everything we checked": found / why / fix, each only when it adds something."""
    more = [(t("found_label"), c["found"]) if c["found"] and c["found"] != c["line"] else None,
            (t("why_label"), c["why"]) if c["why"] and c["why"] != c["line"] else None,
            (t("fix_label"), c["fix"]) if c["fix"] and c["status"] != "pass" else None,
            ("", c["note"]) if c["note"] and c["note"] != c["line"] else None]
    return [{"label": label, "text": text} for label, text in filter(None, more)]


def checks_view(items, t, api_score=None) -> tuple[list, dict, dict | None]:
    """Checks for the page, worst first, each with its share of the score; plus counts and the score's weights."""
    checks = [check_view(c, t) for c in _l(items) if isinstance(c, dict)]
    model = score_model(checks, api_score)
    for c in checks:
        c["line"] = check_line(c)
        c["more"] = check_more(c, t)
        counted = model is not None and c["status"] in POINTS and c["weight"] > 0
        c["lost"] = 100 * c["weight"] * (1 - POINTS[c["status"]]) / model["total"] if counted else 0.0
        c["worth"] = (t("worth", n=max(1, round(100 * c["weight"] / model["total"]))) if counted
                      else t("not_scored") if model is not None else "")
    checks.sort(key=lambda c: (STATUSES.index(c["status"]), -c["weight"]))
    return checks, {k: sum(c["status"] == k for c in checks) for k in STATUSES}, model


def full_evidence(evidence: str, found: str) -> str:
    """The API shortens long evidence with '…'; the matching check has all of it (e.g. where each number appears)."""
    stem = evidence.rstrip().rstrip("…").rstrip(".").rstrip()
    return found if found and found.startswith(stem) and len(found) > len(evidence) else evidence


def insight_depth(i: dict, t, ctx: dict) -> dict:
    """More on one insight: the whole finding, what the merged checks found, and what fixing it does to the scores.
    ctx: {checks: {'geo:schema': check view}, views: {geo, seo: [check views]}, models: {geo, seo}}."""
    iid, related = _s(i.get("id")), [_s(r) for r in _l(i.get("related"))]
    own = ctx["checks"].get(iid)
    evidence = full_evidence(_s(i.get("evidence")), own["found"]) if own else _s(i.get("evidence"))
    also = [{"title": c["title"], "found": c["found"]} for c in (ctx["checks"][r] for r in dict.fromkeys(related)
                                                                 if r in ctx["checks"])
            if c["title"] and c["found"] and c["found"] != evidence]
    fixed: dict[str, set] = {}
    for full in [iid] + related:
        src, _, cid = full.partition(":")
        if src in ("geo", "seo") and cid:
            fixed.setdefault(src, set()).add(cid)
    gains = []
    for src in ("geo", "seo") if not i.get("demo") else ():
        after = score_after(ctx["views"][src], ctx["models"][src], fixed.get(src, set()))
        if after is not None:
            gains.append(t("gain_" + src, now=ctx["models"][src]["score"], after=after))
    return {"evidence": evidence, "also": also, "gains": "; ".join(gains)}


def insight_view(i: dict, t, titles: dict | None = None, ctx: dict | None = None) -> dict:
    impact, effort = _one(i.get("impact"), IMPACTS), _one(i.get("effort"), EFFORTS)
    source = _one(i.get("source"), SOURCES, "geo")
    snip = _d(i.get("snippet"))
    code = _s(snip.get("code"))
    # Code is always LTR, even on a Hebrew page; text for the site (language he/en) keeps its own direction.
    is_code = _s(snip.get("language")) == "code"
    sdir = "ltr" if is_code else _one(snip.get("dir"), ("rtl", "ltr"), "ltr")
    stype = _s(snip.get("type"))
    label = t("copy_code") if is_code or stype not in ("text", "") else t("copy_text")
    if stype in ("robots.txt", "llms.txt"):                 # a real file name the owner needs, not an id
        label += " · " + t("file_hint", name=stype)
    depth = insight_depth(i, t, ctx) if ctx else {"evidence": _s(i.get("evidence")), "also": [], "gains": ""}
    return {"id": _s(i.get("id")), "source": source, "source_label": t("src_" + source),
            "title": _s(i.get("title")), "why": _s(i.get("why")), "how": _s(i.get("how")),
            "evidence": depth["evidence"], "also": depth["also"], "gains": depth["gains"],
            "where_title": (ctx or {}).get("where_title") or t("where_generic"), "impact": impact, "effort": effort,
            "impact_label": t("impact_" + impact) if impact else "",
            "effort_label": t("effort_" + effort) if effort else "",
            "priority": _int(i.get("priority")), "optional": _s(i.get("status")) == "optional",
            "demo": bool(i.get("demo")),
            "snippet": {"label": label, "dir": sdir, "code": code} if code else None,
            "where": [_s(w) for w in _l(i.get("where_to_put")) if _s(w).strip()],
            "related": [titles[_s(r)] for r in _l(i.get("related")) if _s(r) in (titles or {})]}


def insights_view(items, t, titles: dict | None = None, ctx: dict | None = None) -> list:
    out = [insight_view(i, t, titles, ctx) for i in _l(items) if isinstance(i, dict)]
    out.sort(key=lambda i: i["priority"] if i["priority"] is not None else 10 ** 6)     # stable: API order on ties
    return out


# Lighthouse thresholds (good up to the first number, poor above the second).
LAB = (("lcp_ms", "m_lcp", "s", 2500, 4000), ("fcp_ms", "m_fcp", "s", 1800, 3000),
       ("tbt_ms", "m_tbt", "ms", 200, 600), ("cls", "m_cls", "", 0.1, 0.25), ("si_ms", "m_si", "s", 3400, 5800))
FIELD = (("lcp_ms", "m_lcp", "s"), ("inp_ms", "m_inp", "ms"), ("cls", "m_cls", ""))
CATEGORY = {"FAST": "good", "AVERAGE": "ok", "SLOW": "poor"}
# PageSpeed opportunity ids in plain words (en, he); others: the id's words in English, a general phrase in Hebrew.
OPPORTUNITIES = {
    "render-blocking-resources": ("Remove files that hold up the first paint", "להסיר קבצים שמעכבים את הצגת העמוד"),
    "unused-javascript": ("Remove unused JavaScript", "להסיר JavaScript שלא בשימוש"),
    "unused-css-rules": ("Remove unused CSS", "להסיר CSS שלא בשימוש"),
    "uses-optimized-images": ("Compress images", "לדחוס תמונות"),
    "modern-image-formats": ("Use modern image formats (WebP / AVIF)", "להשתמש בפורמטים חדשים של תמונות (WebP / AVIF)"),
    "offscreen-images": ("Load images further down the page later", "לטעון מאוחר יותר תמונות שלא נראות במסך הראשון"),
    "uses-responsive-images": ("Serve images at the size they're shown", "להגיש תמונות בגודל שבו הן מוצגות"),
    "uses-text-compression": ("Turn on text compression", "להפעיל דחיסת טקסט"),
    "server-response-time": ("Make the server answer faster", "לגרום לשרת לענות מהר יותר"),
    "redirects": ("Avoid extra redirects", "להימנע מהפניות מיותרות"),
    "unminified-javascript": ("Minify JavaScript", "לכווץ JavaScript"),
    "unminified-css": ("Minify CSS", "לכווץ CSS"),
    "efficient-animated-content": ("Use video instead of animated GIFs", "להשתמש בווידאו במקום GIF מונפש"),
    "legacy-javascript": ("Drop JavaScript meant for old browsers", "להסיר JavaScript שנועד לדפדפנים ישנים"),
    "duplicated-javascript": ("Remove duplicate JavaScript", "להסיר JavaScript כפול"),
}


def opportunity_label(oid: str, lang: str) -> str:
    known = OPPORTUNITIES.get(oid)
    if known:
        return known[1] if lang == "he" else known[0]
    return "שיפור נוסף בזמן הטעינה" if lang == "he" else oid.replace("-", " ").capitalize()


def _measure(v, unit: str) -> str:
    if unit == "s":
        return f"{v / 1000:.1f} s"
    return f"{int(round(v))} ms" if unit == "ms" else f"{v:.2f}"


def pagespeed_view(ps, t, demo: bool) -> dict:
    ps = _d(ps)
    out = section_state(ps, t, t("speed_not_measured"))
    perf = _int(ps.get("performance"))
    lab, field = _d(ps.get("lab")), _d(ps.get("field"))
    metrics = []
    for key, label, unit, good, poor in LAB:
        v = _num(lab.get(key))
        if v is not None:
            band = "good" if v <= good else "poor" if v > poor else "ok"
            metrics.append({"label": t(label), "value": _measure(v, unit), "band": band})
    real = []
    for key, label, unit in FIELD:
        m = _d(_d(field.get("metrics")).get(key))
        if _num(m.get("value")) is not None:
            real.append({"label": t(label), "value": _measure(m["value"], unit),
                         "band": CATEGORY.get(_s(m.get("category")), "na")})
    overall = CATEGORY.get(_s(field.get("overall")), "na")
    opps = [{"label": opportunity_label(_s(o.get("id")), getattr(t, "lang", "en")),
             "savings": _measure(_num(o.get("savings_ms")) or 0, "ms")}
            for o in _l(ps.get("opportunities")) if isinstance(o, dict) and _s(o.get("id"))][:6]
    out.update(performance=None if perf is None else max(0, min(100, perf)), metrics=metrics, field=real,
               field_overall=t("cat_" + overall), opportunities=opps, demo=demo)
    out["band"] = "na" if perf is None else "good" if perf >= 90 else "ok" if perf >= 50 else "poor"
    return out


def _yes_no(v, t) -> str:
    return t("yes") if v is True else t("no") if v is False else t("unknown")


def _other_lang(text_lang, data_lang: str, t, key: str) -> dict:
    """The AI questions / answers and the AI plan are written once, in the language the analysis was first run in
    (docs/API.md): shown in that language and direction, with a plain note when it isn't the report's."""
    lang = _one(text_lang, LANGS, data_lang)
    return {"lang": lang, "dir": TEXT[lang]["dir"],
            "note": t(key, lang=t("lang_" + lang)) if lang != data_lang else ""}


def ai_presence_view(sec, t, flag: bool, data_lang: str = "he") -> dict:
    sec = _d(sec)
    out = section_state(sec, t)
    out["asked_in"] = _other_lang(sec.get("questions_lang"), data_lang, t, "ai_other_lang")
    rate = _num(sec.get("mention_rate"))
    qtype = lambda v: t("q_brand") if _s(v) == "brand" else t("q_discovery")   # noqa: E731
    engines = [{"label": _s(e.get("label")) or _s(e.get("id")), "asked": _int(e.get("asked")) or 0,
                "mentioned": _int(e.get("mentioned")) or 0, "recommended": _int(e.get("recommended")) or 0,
                "cited": _int(e.get("cited_own_site")) or 0, "rank": _int(e.get("best_rank")),
                "brand": _yes_no(e.get("brand_known"), t), "errors": _int(e.get("errors")) or 0}
               for e in _l(sec.get("engines")) if isinstance(e, dict)]
    answers = [{"label": _s(a.get("label")) or _s(a.get("engine")), "type": qtype(a.get("type")),
                "question": _s(a.get("question")), "mentioned": bool(a.get("mentioned")),
                "own": bool(a.get("own_cited")), "rank": _int(a.get("rank")), "error": bool(a.get("error")),
                "others": [_s(o) for o in _l(a.get("others")) if _s(o)], "excerpt": _s(a.get("excerpt"))}
               for a in _l(sec.get("answers")) if isinstance(a, dict)]
    cost = _num(sec.get("cost_estimate_usd")) or 0
    out.update(demo=bool(sec.get("demo")) or flag,
               pct=None if rate is None else int(round(rate * 100 if rate <= 1 else rate)),
               verdict=_s(sec.get("verdict_text")), summary=[_s(x) for x in _l(sec.get("summary")) if _s(x)],
               engines=engines, answers=answers,
               competitors=[{"name": _s(c.get("name")), "count": _int(c.get("count"))}
                            for c in _l(sec.get("competitors")) if isinstance(c, dict) and _s(c.get("name"))],
               sources=[{"domain": _s(s.get("domain")), "count": _int(s.get("count")), "own": bool(s.get("own"))}
                        for s in _l(sec.get("sources")) if isinstance(s, dict) and _s(s.get("domain"))],
               questions=[{"type": qtype(q.get("type")), "text": _s(q.get("text"))}
                          for q in _l(sec.get("questions")) if isinstance(q, dict) and _s(q.get("text"))],
               cost=f"{cost:.4f}".rstrip("0").rstrip(".") if cost else "")
    return out


def ai_plan_view(sec, t, flag: bool, data_lang: str = "he") -> dict:
    sec = _d(sec)
    out = section_state(sec, t)
    out["written_in"] = _other_lang(sec.get("lang"), data_lang, t, "plan_other_lang")
    cost = _num(sec.get("cost_usd")) or 0
    out.update(demo=bool(sec.get("demo")) or flag, summary=_s(sec.get("summary")), model=_s(sec.get("model")),
               steps=[{"title": _s(s.get("title")), "why": _s(s.get("why")), "how": _s(s.get("how")),
                       "effort": _one(s.get("effort"), EFFORTS),
                       "effort_label": t("effort_" + s["effort"]) if _s(s.get("effort")) in EFFORTS else ""}
                      for s in _l(sec.get("steps")) if isinstance(s, dict) and _s(s.get("title"))],
               quick_wins=[_s(w) for w in _l(sec.get("quick_wins")) if _s(w)],
               cost=f"{cost:.4f}".rstrip("0").rstrip(".") if cost else "")
    return out


def domain_of(a: dict) -> str:
    domain = _s(_d(a.get("business")).get("domain")).strip()
    if not domain:
        try:
            domain = urlsplit(_s(a.get("final_url")) or _s(a.get("url"))).hostname or ""
        except ValueError:
            domain = ""
    return domain or _s(a.get("id")) or "?"


def crawlers_view(geo: dict, checks: list, t) -> dict:
    """AI crawlers by robots.txt, search ones (scored) apart from training ones, each with what its rule means;
    plus what we saw when we visited as an AI crawler (the crawler-view check)."""
    rows: dict[str, list] = {"search": [], "training": []}
    view = next((c for c in checks if c["id"] == "crawler_view" and c["found"]), None)
    # robots.txt may let a crawler in while the firewall turns it away: then "allowed" alone would mislead.
    caveat = {"fail": "mean_search_wall", "warn": "mean_search_diff"}.get(view["status"] if view else "")
    for c in _l(geo.get("crawlers")):
        if not isinstance(c, dict) or not _s(c.get("bot")):
            continue
        kind, allowed = "training" if _s(c.get("kind")) == "training" else "search", c.get("allowed")
        known = allowed is True or allowed is False
        mean = f"mean_{'train' if kind == 'training' else 'search'}_{'yes' if allowed else 'no'}" if known else \
            "mean_unknown"
        if caveat and kind == "search" and allowed is True:
            mean = caveat
        rows[kind].append({"bot": _s(c.get("bot")), "purpose": _s(c.get("purpose")), "note": _s(c.get("note")),
                           "state": "pass" if allowed is True else "fail" if allowed is False else "unknown",
                           "allowed": t("c_allow") if allowed is True else t("c_block") if allowed is False
                           else t("unknown"), "means": t(mean)})
    return {"search": rows["search"], "training": rows["training"], "view": view,
            "view_first": bool(caveat)}


def glossary(t) -> list:
    """The few technical words the report uses, in plain words (terms stay as they are, LTR)."""
    return [{"term": term, "dir": "ltr" if term.isascii() else "auto", "text": t(key)} for term, key in
            (("GEO", "g_geo"), ("SEO", "g_seo"), ("schema.org", "g_schema"), ("robots.txt", "g_robots"),
             (t("g_crawler"), "g_crawler_text"), ("Core Web Vitals", "g_cwv"))]


def facts_view(a: dict, t, data_dir: str, show_missing: bool = False) -> dict:
    b, gp = _d(a.get("business")), _d(_d(_d(a.get("sections")).get("geo")).get("profile"))
    names = [n for n in dict.fromkeys(_s(b.get(k)).strip() for k in ("name_he", "name_en")) if n]
    country = _s(b.get("country")).strip()
    if "country_" + country in TEXT["en"]:
        country = t("country_" + country)                   # "IL" -> "Israel" / "ישראל"
    rows = [("f_name", " / ".join(names) or _s(b.get("name")), False), ("f_category", _s(b.get("category")), False),
            ("f_city", _s(b.get("city")), False), ("f_country", country, False),
            ("f_phone", _s(b.get("phone")), True), ("f_email", _s(b.get("email")), True)]
    platform = _d(b.get("platform")) or _d(_d(_d(a.get("sections")).get("geo")).get("platform"))
    plat, plugin = _s(platform.get("name")), _s(platform.get("seo_plugin"))
    squash = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())                      # noqa: E731
    if plat and plugin and squash(plugin) not in squash(plat):    # "WordPress + Yoast SEO" already names it
        plat += " · " + t("f_seo_plugin", name=plugin)
    rows.append(("f_platform", plat, False))
    # Facts an AI assistant looks for that the site doesn't give (only when the site was read: a wall hides them).
    missing = [t(k) for k, f in (("f_name", "name"), ("f_category", "category"), ("f_city", "city"),
                                 ("f_phone", "phone"), ("f_email", "email")) if not _s(b.get(f)).strip()] \
        if show_missing and b else []
    source = _one(gp.get("source"), ("detected", "chosen", "default"))
    url, final = _http(a.get("url")), _http(a.get("final_url"))
    # Names may be in either language (auto); other site facts are in the analysis's language, never 'auto':
    # "B2B (יצרן, סיטונאי)" must stay RTL although it starts with Latin letters.
    dirs = {"f_name": "auto"}
    return {"rows": [{"label": t(k), "value": v, "dir": "ltr" if ltr else dirs.get(k, data_dir)}
                     for k, v, ltr in rows if v.strip()],
            "url": url, "final_url": final if final and final.rstrip("/") != url.rstrip("/") else "",
            "profile": _s(b.get("profile_label")) or _s(gp.get("label")),
            "profile_source": t("src_" + source) if source else "",
            "profile_reason": _s(b.get("profile_reason")) or _s(gp.get("reason")), "missing": missing}


def report_view(a: dict, lang: str | None = None, index_href: str = "", now: datetime | None = None) -> dict:
    """Everything one report page shows. `lang` sets the labels (default: the analysis's own language)."""
    a = _d(a)
    data_lang = _one(a.get("lang"), LANGS, "he")
    ui = lang if lang in LANGS else data_lang
    t = translator(ui)
    secs, meta = _d(a.get("sections")), _d(a.get("meta"))
    geo, seo, flags = _d(secs.get("geo")), _d(secs.get("seo")), _d(meta.get("demo_flags"))
    scores = _d(a.get("scores"))
    problem = _d(geo.get("problem"))
    problem_msg, error_msg = _s(problem.get("message")), _s(_d(a.get("error")).get("message"))
    status = _one(a.get("status"), ("queued", "running", "done", "error"), "done")
    seo_score = scores["seo"] if "seo" in scores else seo.get("score")
    geo_score = scores["geo"] if "geo" in scores else geo.get("score")
    geo_checks, geo_counts, geo_model = checks_view(geo.get("checks"), t, geo_score)
    seo_checks, seo_counts, seo_model = checks_view(seo.get("checks"), t, seo_score)
    # Ids in insights[].related -> the titles of those checks (ids are never shown).
    by_id = {f"{src}:{c['id']}": c for src, cs in (("geo", geo_checks), ("seo", seo_checks)) for c in cs if c["id"]}
    titles = {k: c["title"] for k, c in by_id.items() if c["title"]}
    platform = _d(_d(a.get("business")).get("platform")) or _d(geo.get("platform"))
    pname = _s(platform.get("name"))
    ctx = {"checks": by_id, "views": {"geo": geo_checks, "seo": seo_checks},
           "models": {"geo": geo_model, "seo": seo_model},
           "where_title": t("where_on", platform=pname) if pname and _s(platform.get("id")) not in ("", "custom")
           else t("where_generic")}
    insights = insights_view(a.get("insights"), t, titles, ctx)
    ai = ai_presence_view(secs.get("ai_presence"), t, bool(flags.get("ai_presence")), data_lang)
    domain = domain_of(a)
    first_real = next((i for i in insights if not i["demo"] and i["title"]), None)
    kind = _one(problem.get("kind"), PROBLEM_KINDS)
    # An unreadable or placeholder site has no GEO / SEO score: its problem goes first, in the scores' place.
    scores_hidden = bool(problem_msg) and status != "error" and _num(geo_score) is None and _num(seo_score) is None
    return {
        # The page follows the content's language and direction; --lang only changes our labels.
        "lang": data_lang, "dir": TEXT[data_lang]["dir"], "ui": ui, "data_lang": data_lang,
        "lang_note": t("lang_note", lang=t("lang_" + data_lang)) if ui != data_lang else "",
        "title": t("doc_title", domain=domain), "domain": domain, "index_href": index_href,
        "date": fmt_date(a.get("created_at")), "status": status,
        "not_finished": t("not_finished", status=status) if status in ("queued", "running") else "",
        "error": error_msg if status == "error" else "", "problem": problem_msg,
        "problem_kind": kind, "problem_title": t("pk_" + kind) if kind else t("problem_title"),
        "scores_hidden": scores_hidden,
        "sample_site": bool(flags.get("site")), "business_name": _s(_d(a.get("business")).get("name")),
        "facts": facts_view(a, t, TEXT[data_lang]["dir"], show_missing=status == "done" and not problem_msg),
        "geo_score": dict(score_view(geo_score, "geo", t, "" if error_msg else kind,
                                     error_msg or problem_msg or _s(geo.get("message"))),
                          why=breakdown_view(geo_checks, geo_model, t)),
        "seo_score": dict(score_view(seo_score, "seo", t, kind, problem_msg or _s(seo.get("message"))),
                          why=breakdown_view(seo_checks, seo_model, t)),
        "ai_pct": ai["pct"] if ai["status"] == "done" else None, "ai_demo": ai["demo"],
        "top": insights[:TOP_N], "rest": insights[TOP_N:],
        "geo": dict(section_state(geo, t), checks=geo_checks, counts=geo_counts,
                    crawlers=crawlers_view(geo, geo_checks, t),
                    notes=[_s(n) for n in _l(geo.get("notes")) if _s(n)]),
        "seo": dict(section_state(seo, t), checks=seo_checks, counts=seo_counts,
                    na=_num(seo_score) is None,
                    na_text=t("na_" + kind) if kind else problem_msg or _s(seo.get("message")) or t("seo_na")),
        "speed": pagespeed_view(seo.get("pagespeed"), t, bool(flags.get("pagespeed"))),
        "ai": ai, "plan": ai_plan_view(secs.get("ai_plan"), t, bool(flags.get("ai_plan")), data_lang),
        "glossary": glossary(t),
        "next": {"first": t("next_first", title=first_real["title"]) if first_real else "",
                 "recheck": ltr_translator(ui)("next_recheck", domain=domain, date=fmt_date(a.get("created_at")) or "-"),
                 "wait": t("next_wait")},
        "footer": {"analysed": fmt_date(a.get("created_at")), "updated": fmt_date(a.get("updated_at")),
                   "api_version": _s(meta.get("api_version")),
                   "result_version": _s(meta.get("result_version")),
                   "exported": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")},
    }


# ------------------------------------------------------------------ rendering
_ENV: Environment | None = None


def env() -> Environment:
    global _ENV
    if _ENV is None:
        _ENV = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True, trim_blocks=True,
                           lstrip_blocks=True, undefined=StrictUndefined)
    return _ENV


def inline_css() -> Markup:
    """The website's stylesheet plus the export's own, to put in a <style> block (our files, not site data)."""
    css = "\n".join(p.read_text(encoding="utf-8") for p in CSS_FILES)
    return Markup(css.replace("</", "<\\/"))


def render_report(analysis: dict, lang: str | None = None, index_href: str = "",
                  now: datetime | None = None) -> str:
    r = report_view(analysis, lang, index_href, now)
    return env().get_template("report.html").render(r=r, t=translator(r["ui"]), tl=ltr_translator(r["ui"]),
                                                    css=inline_css())


def index_entry(a: dict, href: str, lang: str | None = None) -> dict:
    """One row of the index page: who, business type, both scores and the #1 thing to fix."""
    r = report_view(a, lang)
    t = translator(r["ui"])
    data_dir, ui_dir = r["dir"], t("dir")      # the analysis's own texts vs. our labels
    problem = r["problem_title"] if r["problem"] else ""
    notes = [{"text": x, "dir": d} for x, d in ((r["error"], data_dir), (problem, ui_dir), (r["not_finished"], ui_dir),
                                                 (t("sample_site") if r["sample_site"] else "", ui_dir)) if x]
    first = r["top"][0] if r["top"] else None
    return {"href": href, "domain": r["domain"], "business": r["business_name"], "dir": data_dir,
            "report_in": t("report_in", lang=t("lang_" + r["data_lang"])), "profile": r["facts"]["profile"],
            "geo": r["geo_score"], "seo": r["seo_score"], "first": first["title"] if first else "",
            "first_demo": bool(first and first["demo"]), "date": r["date"], "notes": notes}


def render_index(entries: list[dict], lang: str = "he", now: datetime | None = None) -> str:
    lang = lang if lang in LANGS else "he"
    t = translator(lang)
    exported = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")
    return env().get_template("index.html").render(entries=entries, t=t, tl=ltr_translator(lang), lang=lang,
                                                   dir=t("dir"),
                                                   css=inline_css(), exported=exported)


# ------------------------------------------------------------------ files and CLI
def load_analysis(path: Path) -> dict:
    """Read one API v1 analysis JSON; ValueError when it isn't one (e.g. _errors.json)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"can't read {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("sections"), dict) or "lang" not in data:
        raise ValueError(f"{path} is not an API v1 analysis (no 'lang' / 'sections')")
    return data


def expand_inputs(args: list[str]) -> list[Path]:
    """Files as given; a directory or a wildcard (PowerShell and cmd don't expand them) -> its *.json files,
    leaving out the ones whose name starts with '_' (run logs, not analyses)."""
    out: list[Path] = []
    for arg in args:
        p = Path(arg)
        if p.is_dir():
            found = sorted(p.glob("*.json"))
        elif not p.exists() and any(ch in arg for ch in "*?["):
            found = sorted(Path(x) for x in glob.glob(arg))
        else:
            out.append(p)
            continue
        out += [f for f in found if not f.name.startswith("_")]
    return list(dict.fromkeys(out))


def _out_stem(src: Path, taken: set[str]) -> str:
    """A safe, unique file stem from the input name ('classerica.he.json' -> 'classerica.he'); never 'index'."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", src.name[:-5] if src.name.lower().endswith(".json") else src.name)
    stem = stem.strip("._") or "report"
    name, n = stem, 2
    while name.lower() in taken or name.lower() == "index":
        name, n = f"{stem}-{n}", n + 1
    taken.add(name.lower())
    return name


def _out_name(src: Path, taken: set[str]) -> str:
    return _out_stem(src, taken) + ".html"


FORMATS = ("html", "md", "both")
MD_MISSING = ("Markdown export needs web/export_md.py with render_markdown(analysis, lang=...), and it isn't "
              "there yet. Use --format html for now.")


class MarkdownUnavailable(RuntimeError):
    pass


def markdown_renderer():
    """render_markdown from web.export_md (a separate module), loaded only when Markdown is asked for."""
    try:
        module = importlib.import_module("web.export_md")
    except ModuleNotFoundError as e:
        if e.name not in ("web.export_md",):     # something missing *inside* export_md is a real error: show it
            raise
        raise MarkdownUnavailable(MD_MISSING) from e
    fn = getattr(module, "render_markdown", None)
    if not callable(fn):
        raise MarkdownUnavailable(MD_MISSING)
    return fn


def _md_text(s: str) -> str:
    return re.sub(r"([\\`*_\[\]<>|])", r"\\\1", s)


def render_index_md(rows: list[dict], lang: str = "he") -> str:
    """index.md: one line per Markdown report, with who it's about and both scores."""
    t = translator(lang if lang in LANGS else "he")
    score = lambda s: str(s["score"]) if s["score"] is not None else t("na_cell")      # noqa: E731
    intro = t("index_intro_one") if len(rows) == 1 else t("index_intro", n=len(rows))
    lines = [f"# {t('index_title')}", "", intro, ""]
    for e in rows:
        who = _md_text(f"{e['business']} ({e['domain']})" if e["business"] else e["domain"])
        lines.append(f"- [{e['href']}]({e['href']}): {who} · {e['report_in']} · {t('col_geo')}: {score(e['geo'])}"
                     f" · {t('col_seo')}: {score(e['seo'])}")
    return "\n".join(lines) + "\n"


def export(paths: list[Path], out_dir: Path, lang: str | None = None, now: datetime | None = None,
           fmt: str = "html") -> tuple[list[Path], list[str]]:
    """Write one report per analysis plus an index into out_dir: HTML, Markdown (web.export_md) or both.
    Returns (written files, problems). Raises MarkdownUnavailable when Markdown is asked for without its module."""
    fmt = fmt if fmt in FORMATS else "html"
    want_html, want_md = fmt in ("html", "both"), fmt in ("md", "both")
    render_md = markdown_renderer() if want_md else None
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written, problems, entries, taken, langs = [], [], [], set(), []
    for src in paths:
        try:
            analysis = load_analysis(src)
        except ValueError as e:
            problems.append(str(e))
            continue
        stem = _out_stem(Path(src), taken)
        if want_html:
            html = render_report(analysis, lang, index_href="index.html", now=now)
            (out_dir / f"{stem}.html").write_text(html, encoding="utf-8", newline="\n")
            written.append(out_dir / f"{stem}.html")
        if want_md:
            (out_dir / f"{stem}.md").write_text(render_md(analysis, lang=lang), encoding="utf-8", newline="\n")
            written.append(out_dir / f"{stem}.md")
        entries.append((analysis, stem))
        langs.append(_one(analysis.get("lang"), LANGS, "he"))
    if entries:
        # The index uses --lang; without it, the reports' shared language, or Hebrew (the site's default) if mixed.
        index_lang = lang if lang in LANGS else langs[0] if len(set(langs)) == 1 else "he"
        for ext, wanted in (("html", want_html), ("md", want_md)):
            if not wanted:
                continue
            rows = [index_entry(a, f"{stem}.{ext}", index_lang) for a, stem in entries]
            text = render_index(rows, index_lang, now) if ext == "html" else render_index_md(rows, index_lang)
            (out_dir / f"index.{ext}").write_text(text, encoding="utf-8", newline="\n")
            written.append(out_dir / f"index.{ext}")
    return written, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m web.export_report",
                                 description="Export API v1 analysis JSONs as standalone HTML reports + index.html "
                                             "(or Markdown for AI agents: --format md|both).")
    ap.add_argument("inputs", nargs="+", help="analysis JSON files (or a folder / a wildcard: files starting "
                                              "with '_' are skipped)")
    ap.add_argument("--out", required=True, help="output folder (created if missing)")
    ap.add_argument("--lang", choices=LANGS, help="label language (default: each analysis's own 'lang')")
    ap.add_argument("--format", choices=FORMATS, default="html", dest="fmt",
                    help="html (default), md (<site>.<lang>.md + index.md, via web/export_md.py) or both")
    args = ap.parse_args(argv)
    paths = expand_inputs(args.inputs)
    if not paths:
        print("No analysis files found.", file=sys.stderr)
        return 2
    try:
        written, problems = export(paths, Path(args.out), args.lang, fmt=args.fmt)
    except MarkdownUnavailable as e:
        print(str(e), file=sys.stderr)
        return 2
    for p in written:
        print(p)
    for msg in problems:
        print("skipped: " + msg, file=sys.stderr)
    return 0 if not problems else 1 if written else 2


if __name__ == "__main__":
    sys.exit(main())
