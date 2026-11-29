"""Where-to-put steps for the API, as a list of steps in Hebrew or English.

geo_fixes.WHERE holds the steps in English only (one string per platform and kind of fix). The API
finds which (platform, kind) a fix's English text came from and returns the Hebrew steps below for
lang=he. UI menu names stay as they appear in each builder's English interface (technical terms)."""

from __future__ import annotations

import re

from .i18n_checks import WHERE_HE as WHERE_HE_BY_SNIPPET

STEPS_HE: dict[str, dict[str, list[str]]] = {
    "wix": {
        "robots": ["ב-Wix: Dashboard → Marketing & SEO → SEO → Robots.txt Editor (תחת Tools and settings).",
                   "החליפו את הטקסט בקובץ המוצע ושמרו."],
        "jsonld": ["ב-Wix: Dashboard → Settings → Custom Code (תחת Advanced) → + Add Custom Code.",
                   "הדביקו את הקוד, בחרו All pages ו-Head, ולחצו Apply.",
                   "לעמוד אחד בלבד: הגדרות ה-SEO של העמוד → Advanced SEO → Structured data markup."],
        "meta": ["בעורך של Wix: Pages & Menu → תפריט ⋯ של העמוד → SEO basics.",
                 "מלאו את Title tag ואת Meta description."],
        "llms": ["Wix לא מאפשר להעלות קבצים לתיקייה הראשית של האתר.",
                 "חפשו אפשרות llms.txt תחת Marketing & SEO. אם אין, דלגו על הצעד הזה (הוא לא חובה)."],
        "content": ["בעורך של Wix: לחצו על תיבת הטקסט (בפוטר, בכותרת העליונה או באזור 'אודות') והקלידו את הטקסט."],
        "buttons": ["בעורך של Wix: לחצו על כל כפתור וואטסאפ או טלפון → Link (או בהגדרות אפליקציית הוואטסאפ) "
                    "ותקנו את המספר.",
                    "בדקו את הכותרת העליונה, את הפוטר ואת כל העמודים, ואחר כך את המספר שכתוב בטקסט."],
        "noindex": ["בעורך של Wix: Pages & Menu → תפריט ⋯ של העמוד → SEO basics.",
                    "הפעילו את Let search engines index this page."],
        "faq": ["בעורך של Wix: הוסיפו עמוד (Pages & Menu → + Add Page) עם אפליקציית FAQ של Wix, "
                "או עמוד טקסט שבו כל שאלה היא כותרת."],
    },
    "wordpress": {
        "robots": ["ב-WordPress: ערכו את robots.txt בעורך הקבצים של תוסף ה-SEO, או במנהל הקבצים של חברת "
                   "האחסון (הקובץ נמצא בתיקייה הראשית של האתר)."],
        "jsonld": ["ב-WordPress: הדביקו את הקוד עם תוסף לקוד בכותרת (למשל WPCode → Code Snippets → "
                   "Header & Footer → Header).",
                   "אפשר במקום זה למלא את פרטי העסק בהגדרות של תוסף ה-SEO."],
        "meta": ["ב-WordPress עם תוסף SEO (Yoast או Rank Math): ערכו את העמוד → תיבת ה-SEO → כותרת ותיאור "
                 "(meta description)."],
        "llms": ["ב-WordPress: העלו את llms.txt לתיקייה הראשית של האתר דרך מנהל הקבצים של חברת האחסון, "
                 "או השתמשו בתוסף SEO שיש בו הגדרה ל-llms.txt."],
        "content": ["ב-WordPress: Appearance → Widgets (לפוטר), או ערכו את העמוד בעורך הבלוקים."],
        "noindex": ["ב-WordPress: Settings → Reading → בטלו את הסימון ב-Discourage search engines from "
                    "indexing this site.",
                    "בדקו גם את הגדרות תוסף ה-SEO של העמוד."],
        "faq": ["ב-WordPress: הוסיפו עמוד שבו כל שאלה היא כותרת (גם בלוק Details בעורך הבלוקים מתאים)."],
    },
    "wordpress:yoast": {
        "robots": ["בתוסף Yoast SEO: Tools → File editor → robots.txt.", "הדביקו את הקובץ המוצע ושמרו."],
        "jsonld": ["Yoast SEO → Settings → Site representation מכסה את השם, הלוגו והרשתות החברתיות.",
                   "לפרטי העסק המלאים הדביקו את הקוד עם תוסף לקוד בכותרת (למשל WPCode → Header & Footer → "
                   "Header). גם התוסף Local SEO של Yoast יכול לעשות את זה."],
        "meta": ["ערכו את העמוד → תיבת Yoast SEO → SEO title ו-Meta description."],
        "noindex": ["ערכו את העמוד → תיבת Yoast SEO → Advanced → Allow search engines to show this page in "
                    "search results? → Yes."],
    },
    "wordpress:rankmath": {
        "robots": ["בתוסף Rank Math: General Settings → Edit robots.txt.", "הדביקו את הקובץ המוצע ושמרו."],
        "jsonld": ["Rank Math → Titles & Meta → Local SEO (סוג העסק, כתובת, טלפון ושעות).",
                   "או הדביקו את הקוד עם תוסף לקוד בכותרת (למשל WPCode → Header & Footer → Header)."],
        "meta": ["ערכו את העמוד → תיבת Rank Math → Edit Snippet → Title ו-Description."],
        "noindex": ["ערכו את העמוד → תיבת Rank Math → Advanced → Robots Meta → Index."],
    },
    "shopify": {
        "robots": ["ב-Shopify: Online Store → Themes → ⋯ → Edit code → Templates → Add a new template → robots.txt.",
                   "השאירו את כללי ברירת המחדל של Shopify והוסיפו את השורות החדשות."],
        "jsonld": ["ב-Shopify: Online Store → Themes → ⋯ → Edit code → layout/theme.liquid.",
                   "הדביקו את הקוד ממש לפני </head>."],
        "meta": ["ב-Shopify: Online Store → Preferences → Homepage title ו-meta description.",
                 "בשאר העמודים: Search engine listing בתחתית כל עמוד."],
        "llms": ["Shopify לא מגיש קבצים מהתיקייה הראשית של האתר. דלגו על הצעד הזה (הוא לא חובה) או בקשו "
                 "ממפתח/ת."],
        "content": ["ב-Shopify: Online Store → Themes → Customize, וערכו את הפוטר או אזור טקסט."],
    },
    "squarespace": {
        "robots": ["Squarespace כותב את robots.txt בעצמו.",
                   "ב-Settings → Crawlers ודאו שסורקי מנועי החיפוש וה-AI לא חסומים."],
        "jsonld": ["ב-Squarespace: Settings → Advanced → Code Injection → Header."],
        "meta": ["ב-Squarespace: Marketing → SEO (לכל האתר), או בהגדרות של כל עמוד → SEO."],
    },
    "weebly": {
        "robots": ["Weebly ו-Square Online כותבים את robots.txt בעצמם.",
                   "ב-Settings → SEO ודאו שהאתר לא מוסתר ממנועי חיפוש."],
        "jsonld": ["ב-Weebly: Settings → SEO → Header Code.",
                   "ב-Square Online: בהגדרות ה-SEO של האתר, אם החבילה שלכם כוללת קוד בכותרת."],
        "meta": ["ב-Weebly: Settings → SEO (לכל האתר), או Pages → העמוד → SEO Settings."],
    },
    "godaddy": {
        "robots": ["GoDaddy Website Builder מנהל את robots.txt בעצמו.",
                   "בדקו ב-Settings → SEO את הנראות במנועי חיפוש, או פנו לתמיכה של GoDaddy."],
        "jsonld": ["ב-GoDaddy Website Builder: Settings → Site-wide code (head), אם החבילה שלכם כוללת את זה.",
                   "אחרת פנו לתמיכה של GoDaddy."],
        "meta": ["ב-GoDaddy Website Builder: Settings → SEO, או בהגדרות של כל עמוד → SEO."],
    },
    "webflow": {
        "robots": ["ב-Webflow: Site settings → SEO → robots.txt."],
        "jsonld": ["ב-Webflow: Site settings → Custom code → Head code (או בהגדרות העמוד → Custom code)."],
        "meta": ["ב-Webflow: הגדרות העמוד → SEO settings → Title tag ו-Meta description."],
    },
    "custom": {
        "robots": ["העלו את הקובץ בשם robots.txt לתיקייה הראשית של האתר (הוא צריך להיפתח בכתובת "
                   "yoursite/robots.txt), או שלחו אותו למפתח/ת."],
        "jsonld": ["בקשו מהמפתח/ת להדביק את הקוד בתוך ה-head של דף הבית (אפשר גם בכל העמודים)."],
        "meta": ["בקשו מהמפתח/ת לעדכן את התגיות <title> ו-<meta name=\"description\"> של דף הבית."],
        "llms": ["העלו את הקובץ בשם llms.txt לתיקייה הראשית של האתר (הוא צריך להיפתח בכתובת yoursite/llms.txt)."],
        "content": ["ערכו את הטקסט של העמוד בעורך האתר, או שלחו את הטקסט למפתח/ת."],
        "buttons": ["בעורך האתר פתחו כל כפתור וואטסאפ או טלפון (כותרת עליונה, פוטר, עמוד יצירת קשר, כפתור צף) "
                    "ותקנו את המספר בקישור: tel:+972... או https://wa.me/972...",
                    "כתבו את קידומת המדינה, בלי 0 בהתחלה ובלי רווחים."],
        "noindex": ["הסירו מהעמוד את <meta name=\"robots\" content=\"noindex\"> (או את הכותרת X-Robots-Tag)."],
        "faq": ["הוסיפו עמוד שבו כל שאלה היא כותרת, והתשובה כתובה מתחתיה כטקסט רגיל."],
        "firewall": ["בהגדרות חומת האש או ההגנה מבוטים (Cloudflare, Wordfence, או 'הגנה מבוטים' של חברת "
                     "האחסון), אפשרו סורקי חיפוש AI מאומתים כמו OAI-SearchBot, Claude-SearchBot ו-PerplexityBot."],
    },
}

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")
_reverse: dict[str, tuple[str, str]] | None = None


def _reverse_index() -> dict[str, tuple[str, str]]:
    """English step text -> (platform key, kind), from geo_fixes.WHERE."""
    global _reverse
    if _reverse is None:
        try:
            from geo_fixes import WHERE
        except Exception:  # noqa: BLE001 - without geo_fixes the English text is all we have
            WHERE = {}
        _reverse = {text: (plat, kind) for plat, kinds in WHERE.items() for kind, text in kinds.items()}
    return _reverse


def split_steps(text: str) -> list[str]:
    """'Do this. Then that.' -> ['Do this.', 'Then that.']"""
    return [s.strip() for s in _SENTENCE_END.split(text or "") if s.strip()]


def platform_steps(platform: dict | None, kind: str, lang: str) -> list[str] | None:
    """Steps for one kind of fix (robots, jsonld, meta, noindex ...) on the detected platform, in `lang`.
    Same fallback order as geo_fixes.where_to_put: platform + SEO plugin, platform, custom."""
    p = platform if isinstance(platform, dict) else {}
    pid, plugin = str(p.get("id") or "custom"), str(p.get("seo_plugin") or "")
    keys = ([f"{pid}:{plugin}"] if plugin else []) + [pid, "custom"]
    if lang == "he":
        return next((list(STEPS_HE[k][kind]) for k in keys if kind in STEPS_HE.get(k, {})), None)
    try:
        from geo_fixes import WHERE
    except Exception:  # noqa: BLE001
        return None
    return next((split_steps(WHERE[k][kind]) for k in keys if kind in WHERE.get(k, {})), None)


def where_steps(text: str, lang: str, snippet_type: str = "") -> list[str] | None:
    """A fix's where_to_put (English, from geo_fixes) as steps in `lang`; None when there's nothing to say."""
    text = str(text or "").strip()
    if lang != "he":
        return split_steps(text) or None
    key = _reverse_index().get(text)
    if key:
        plat, kind = key
        steps = STEPS_HE.get(plat, {}).get(kind) or STEPS_HE["custom"].get(kind)
        if steps:
            return list(steps)
    generic = WHERE_HE_BY_SNIPPET.get(snippet_type, "")
    return [generic] if generic and text else None
