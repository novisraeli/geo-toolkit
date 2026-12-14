"""Hebrew and English words the v1 API adds on top of the modules' own texts: step labels, section
reasons, error messages, action titles for SEO insights, the AI-presence takeaways, crawler purposes
and the business-type reason. Keep "he" and "en" in sync (tests check the keys and placeholders)."""

from __future__ import annotations

import re

T = {
    "he": {
        "step_ai_presence": "בודקים אם עוזרי AI ממליצים עליכם",
        "step_ai_plan": "כותבים תוכנית GEO אישית",
        # section reasons
        "reason_not_requested": "החלק הזה לא התבקש.",
        "reason_email_required": "כדי להריץ את בדיקת הנוכחות ב-AI צריך להזין כתובת אימייל.",
        "reason_not_available": "החלק הזה עדיין לא זמין בשרת.",
        "reason_disabled": "החלק הזה כבוי בהגדרות השרת.",
        "reason_rate_limited": "הגעתם למכסת בדיקות ה-AI היומית מהכתובת הזו. נסו שוב מחר.",
        "reason_audit_failed": "בדיקת האתר נכשלה, ולכן החלק הזה לא רץ.",
        "reason_timeout": "החלק הזה לקח יותר מדי זמן ונעצר.",
        "reason_failed": "משהו השתבש בחלק הזה. נסו שוב מאוחר יותר.",
        "reason_module_error": "בדיקות ה-SEO נכשלו בגלל שגיאה פנימית.",
        "reason_no_site": "לא הצלחנו לקרוא את האתר, ולכן אין מה לבדוק.",
        "reason_budget": "הגענו למכסת הבדיקות של היום. נסו שוב מאוחר יותר.",
        "reason_recent": "האתר או האימייל האלה כבר נבדקו ב-24 השעות האחרונות.",
        "reason_needs_key": "מדידת המהירות צריכה מפתח PageSpeed של גוגל (חינמי), והוא לא מוגדר בשרת.",
        "reason_quota": "נגמרה המכסה היומית של גוגל למדידות מהירות. נסו שוב מחר.",
        "reason_pagespeed_failed": "גוגל לא החזיר מדידת מהירות הפעם. אפשר לבדוק בעצמכם ב-pagespeed.web.dev.",
        # errors
        "err_validation_error": "חלק מהשדות בבקשה לא תקינים.",
        "err_unauthorized": "חסר טוקן גישה תקין (Authorization: Bearer).",
        "err_analysis_not_found": "הבדיקה לא נמצאה. ייתכן שפג תוקפה (בדיקות נשמרות 30 יום).",
        "err_invalid_url": "זו לא נראית כתובת אתר שאפשר לבדוק.",
        "err_internal": "משהו השתבש בשרת.",
        "err_example_missing": "קובץ הדוגמה לא נמצא בשרת.",
        "err_unknown_path": "אין כתובת כזו ב-API.",
        "err_analysis_not_ready": "הבדיקה עוד לא הסתיימה. נסו שוב בעוד כמה שניות (גרסת ה-Markdown זמינה רק "
                                  "לבדיקה שהסתיימה).",
        # AI presence takeaways (insights)
        "ai_comp_title": "עוזרי AI ממליצים על עסקים אחרים במקומכם",
        "ai_comp_why": "כשלקוחות שואלים עוזר AI על {category}, הם מקבלים שמות של עסקים אחרים ולא את שלכם.",
        "ai_comp_how": "תקנו קודם את בעיות ה-GEO שברשימה (מה אתם עושים, איפה ולמי, כתוב בבירור באתר), ודאגו "
                       "שתופיעו באתרים שעוזרי ה-AI נשענים עליהם.",
        "ai_comp_ev": "הומלצתם ב-{k} מתוך {n} תשובות. הוזכרו במקומכם: {names}.",
        "ai_src_title": "להופיע באתרים שעוזרי AI נשענים עליהם",
        "ai_src_why": "עוזרי AI מצטטים מדריכים, אתרי ביקורות ורשימות. עסק שמופיע שם מומלץ יותר.",
        "ai_src_how": "פתחו או עדכנו פרופיל באתרים האלה, עם אותו שם, טלפון וכתובת כמו באתר שלכם, ובקשו "
                      "מלקוחות מרוצים לכתוב ביקורת: {sites}.",
        "ai_src_ev": "מקורות שצוטטו: {sites}.",
        "ai_own_title": "להפוך את האתר למקור שעוזרי AI מצטטים",
        "ai_own_why": "כשהאתר שלכם מצוטט, עוזר ה-AI מקשר אליכם ומשתמש בפרטים הנכונים.",
        "ai_own_how": "כתבו בטקסט של האתר את השירותים או המוצרים, אזור השירות ופרטי הקשר, והוסיפו עמוד "
                      "שאלות נפוצות עם תשובות קצרות.",
        "ai_own_ev": "האתר שלכם צוטט ב-{k} מתוך {n} תשובות.",
        "ai_brand_title": "ללמד את עוזרי ה-AI את שם העסק",
        "ai_brand_why": "חלק מעוזרי ה-AI לא הכירו את העסק כששאלנו עליו בשמו.",
        "ai_brand_how": "השתמשו באותו שם בדיוק בכל מקום: בטקסט של האתר, בפרופיל העסק בגוגל, במדריכים "
                        "וברשתות החברתיות, ונסו לקבל אזכורים באתרים אחרים (כתבות, שותפים, ספקים).",
        "ai_brand_ev": "לא הכירו את העסק: {engines}.",
        "ai_category_fallback": "התחום שלכם",
    },
    "en": {
        "step_ai_presence": "Checking whether AI assistants recommend you",
        "step_ai_plan": "Writing a personal GEO plan",
        "reason_not_requested": "This part wasn't requested.",
        "reason_email_required": "The AI presence check needs an email address.",
        "reason_not_available": "This part isn't available on the server yet.",
        "reason_disabled": "This part is turned off in the server settings.",
        "reason_rate_limited": "You've reached today's limit of AI checks from this address. Please try again tomorrow.",
        "reason_audit_failed": "The site check failed, so this part didn't run.",
        "reason_timeout": "This part took too long and was stopped.",
        "reason_failed": "Something went wrong in this part. Please try again later.",
        "reason_module_error": "The SEO checks failed with an internal error.",
        "reason_no_site": "We couldn't read the site, so there was nothing to check.",
        "reason_budget": "We've reached today's limit of checks. Please try again later.",
        "reason_recent": "This website or email was already checked in the last 24 hours.",
        "reason_needs_key": "Speed data needs a (free) Google PageSpeed key, and the server has none set.",
        "reason_quota": "Google's daily quota for speed tests is used up. Please try again tomorrow.",
        "reason_pagespeed_failed": "Google didn't return a speed test this time. You can test at pagespeed.web.dev.",
        "err_validation_error": "Some fields in the request aren't valid.",
        "err_unauthorized": "A valid access token is missing (Authorization: Bearer).",
        "err_analysis_not_found": "Analysis not found. It may have expired (analyses are kept for 30 days).",
        "err_invalid_url": "That doesn't look like a website address we can check.",
        "err_internal": "Something went wrong on the server.",
        "err_example_missing": "The example file is missing on the server.",
        "err_unknown_path": "There's no such address in the API.",
        "err_analysis_not_ready": "The analysis isn't finished yet. Try again in a few seconds (the Markdown "
                                  "version is only available for a finished analysis).",
        "ai_comp_title": "AI assistants recommend other businesses instead of you",
        "ai_comp_why": "When customers ask an AI assistant about {category}, they get other businesses' names, not yours.",
        "ai_comp_how": "Fix the GEO items in this list first (say plainly on your site what you do, where and for "
                       "whom), and get listed on the sites the assistants rely on.",
        "ai_comp_ev": "Recommended in {k} of {n} answers. Named instead: {names}.",
        "ai_src_title": "Get listed on the sites AI assistants rely on",
        "ai_src_why": "AI assistants quote directories, review sites and lists. Businesses listed there get "
                      "recommended more.",
        "ai_src_how": "Create or update your profile on these sites, with the same name, phone and address as on "
                      "your website, and ask happy customers for reviews: {sites}.",
        "ai_src_ev": "Sources cited: {sites}.",
        "ai_own_title": "Make your website a source AI assistants quote",
        "ai_own_why": "When your site is cited, the assistant links to you and uses your correct details.",
        "ai_own_how": "Write your services or products, the area you serve and your contact details in the site's "
                      "text, and add an FAQ page with short answers.",
        "ai_own_ev": "Your website was cited in {k} of {n} answers.",
        "ai_brand_title": "Teach AI assistants your business name",
        "ai_brand_why": "Some AI assistants didn't know your business when asked about it by name.",
        "ai_brand_how": "Use exactly the same name everywhere: your site's text, your Google Business Profile, "
                        "directories and social media, and look for mentions on other sites (press, partners, "
                        "suppliers).",
        "ai_brand_ev": "Didn't know the business: {engines}.",
        "ai_category_fallback": "your field",
    },
}

# SEO check id -> (effort, Hebrew action title, English action title). Titles are actions, like GEO fixes.
SEO_ACTIONS = {
    "title": ("easy", "לכתוב לכל עמוד כותרת ברורה (title)", "Write a clear title for every page"),
    "meta_description": ("easy", "לכתוב לכל עמוד תיאור (meta description)", "Write a description for every page"),
    "headings": ("easy", "לסדר את הכותרות בעמודים (H1 אחת, ואחריה H2)", "Fix the page headings (one H1, then H2s)"),
    "canonical": ("medium", "להגדיר כתובת קנונית לכל עמוד", "Set a canonical address for each page"),
    "language": ("easy", "לסמן את שפת האתר ואת כיוון הכתיבה", "Mark the site's language and text direction"),
    "images": ("medium", "להוסיף טקסט חלופי (alt) לתמונות", "Add alt text to your images"),
    "social": ("easy", "להוסיף תצוגה מקדימה לשיתוף ברשתות (Open Graph)", "Add a social sharing preview (Open Graph)"),
    "links": ("medium", "לתקן קישורים שבורים", "Fix broken links"),
    "robots_meta": ("easy", "לאפשר לגוגל להציג את כל העמודים החשובים", "Let Google list all your important pages"),
    "favicon": ("easy", "להוסיף סמל אתר (favicon)", "Add a site icon (favicon)"),
    "structured_data": ("medium", "להוסיף נתונים מובנים (schema.org)", "Add structured data (schema.org)"),
    "url_hygiene": ("hard", "לקצר ולנקות את כתובות העמודים", "Make page addresses short and clean"),
    "mixed_content": ("easy", "לטעון הכול ב-https", "Load everything over https"),
    "thin_content": ("medium", "להוסיף טקסט לעמודים דלים", "Add text to thin pages"),
    "speed": ("hard", "להאיץ את האתר בנייד", "Make the site faster on phones"),
}

CRAWLER_PURPOSE_HE = {
    "Googlebot": "חיפוש גוגל ו-AI Overviews", "Bingbot": "בינג ו-Microsoft Copilot",
    "OAI-SearchBot": "החיפוש של ChatGPT", "ChatGPT-User": "ChatGPT פותח קישור עבור משתמש",
    "Claude-SearchBot": "החיפוש של Claude", "Claude-User": "Claude פותח קישור עבור משתמש",
    "PerplexityBot": "Perplexity", "GPTBot": "אימון המודלים של OpenAI", "ClaudeBot": "אימון המודלים של Anthropic",
    "Google-Extended": "Google Gemini (אימון)", "Applebot-Extended": "Apple Intelligence (אימון)",
    "CCBot": "Common Crawl, שמשמש מודלים רבים",
}

PLATFORM_HE = {"custom": "אתר מותאם אישית או פלטפורמה לא מזוהה"}

_REASON_PARTS_HE = (
    (re.compile(r"schema type (\w+)"), r"סוג schema.org \1"),
    (re.compile(r"the words (.+?) on the site"), r"המילים \1 באתר"),
    (re.compile(r"online-shop features"), "תכונות של חנות אונליין"),
    (re.compile(r"product data"), "נתוני מוצרים"),
    (re.compile(r"(\d+) prices"), r"\1 מחירים"),
    (re.compile(r"catalog pages"), "עמודי קטלוג"),
)


def text(lang: str, key: str, **fields) -> str:
    entry = T.get(lang, T["en"]).get(key) or T["en"].get(key) or key
    return entry.format(**fields) if fields else entry


def _he_list(s: str) -> str:
    """English 'a, b and c' joins inside a reason -> Hebrew 'a, b ו-c'."""
    return re.sub(r" and (?=[“\"\w])", " ו", s)


def profile_reason(reason: str, lang: str, label: str, source: str) -> str:
    """geo_audit's (English) profile reason for the API, in `lang`. The CLI's '--type' becomes the API's
    `profile` field."""
    reason = str(reason or "")
    if source == "chosen":
        return f"נבחר ידנית: {label}." if lang == "he" else f"Chosen in the request: {label}."
    if lang != "he":
        # "Detected: home_service, from ..." -> "Detected: Home service (trades), from ...": the label, not the id
        reason = re.sub(r"^Detected: [a-z0-9_]+(?=[,.]|$)", lambda _m: f"Detected: {label}", reason)
        return reason.replace("Choose one with --type.", "Choose one with the `profile` field.")
    if reason.startswith("Detected:"):
        parts = reason.split(", from ", 1)[1].rstrip(".") if ", from " in reason else ""
        for rx, repl in _REASON_PARTS_HE:
            parts = rx.sub(repl, parts)
        return f"זוהה: {label}, לפי {_he_list(parts)}." if parts else f"זוהה: {label}."
    if reason.startswith("Signs of both"):
        return "נמצאו סימנים לכמה סוגי עסקים, ולכן השתמשנו בפרופיל הכללי. אפשר לבחור סוג עסק בשדה profile."
    if reason.startswith("We couldn't read"):
        return "לא הצלחנו לקרוא את האתר, ולכן השתמשנו בפרופיל הכללי."
    return "לא נמצאו סימנים ברורים לסוג עסק אחד, ולכן השתמשנו בפרופיל הכללי."


def crawler_note(note: str, lang: str) -> str:
    note = str(note or "")
    if lang != "he" or not note:
        return note
    m = re.match(r"blocked from (\d+) of the key pages we checked", note)
    if m:
        return f"חסום ב-{m.group(1)} מהעמודים החשובים שבדקנו"
    if "server error" in note:
        return "קובץ robots.txt מחזיר שגיאת שרת"
    return ""
