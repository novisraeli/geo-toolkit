#!/usr/bin/env python3
"""
GEO light AI-presence check
===========================
A small, capped version of geo_visibility.py for the website: 3-4 customer questions,
1 run each, on 1-2 low-cost engines with web search. It answers one question for a
small-business owner: "do AI assistants mention or recommend me?"

    build_light_questions(business, lang="he", n=4) -> [{"type", "text"}]
    run_light_check(business, *, engines=..., keys=None, demo=False, lang="he",
                    ask=None, budget=None, email=None)     -> result dict (see run_light_check)
    Budget(db_path)                                          SQLite cost guard (daily, domain, email, dollars)

Every engine call, parser and measurement comes from geo_visibility.py. Paid calls only happen
when a key is set for an engine; with no key (or demo=True) the result is sample data marked
"demo": true. Env: AI_CHECK_DAILY_LIMIT (default 20), AI_CHECK_DAILY_USD (default 2.00).
"""

from __future__ import annotations

import hashlib
import os
import random
import re
import sqlite3
import threading
import time
from collections import Counter

import geo_visibility as gv

LANGS = ("he", "en")
MAX_QUESTIONS = 4          # hard cap per light check, whatever the caller asks for
MAX_ENGINES = 2
EXCERPT_CHARS = 280

# --------------------------------------------------------------- question text
# English reuses geo_visibility's templates; only the first discovery template changes, because
# "the best {category}" needs a plural category and the audit usually gives a singular one.
# Hebrew is rewritten so that no adjective has to agree with the category's gender or number
# ("המומלצים" / "אמין" / "טוב" broke for categories like "מספרה" or "ציוד משרדי").
DISCOVERY = {
    "en": ["What are the best {category} options{in_loc}?",
           *gv.PROMPT_TEMPLATES["en"]["discovery"][1:]],
    "he": ["תוכל להמליץ לי על {category}{in_loc}?",
           "אני מחפש {category}{in_loc}. אילו אפשרויות הכי מומלצות?",
           "אילו עסקים{in_loc} הכי מומלצים כשצריכים {category}?"],
}
# B2B profiles (manufacturers, importers, wholesalers) get one question in their customers' words.
B2B_DISCOVERY = {
    "en": "I need a {category}{in_loc} for my business, including bulk orders. Who do you recommend?",
    "he": "אני צריך {category}{in_loc} לעסק שלי, כולל הזמנות בכמויות גדולות. על מי אתה ממליץ?",
}
B2B_PROFILES = {"b2b", "manufacturer", "wholesale", "wholesaler", "importer", "supplier", "industrial"}
BRAND = {lang: list(gv.PROMPT_TEMPLATES[lang]["brand"]) for lang in LANGS}
# Without a category we can't ask for recommendations, but "alternatives to X" still shows who
# the assistants put next to the business.
ALTERNATIVES = {
    "en": "What are some good alternatives to {name}{in_loc}?",
    "he": "מה האלטרנטיבות הטובות ל{name}{in_loc}?",
}
COUNTRY_NAME = {"IL": {"en": "Israel", "he": "ישראל"}}
# Regions written with the definite article lose the ה after ב: "בשרון", not "בהשרון".
HE_DEFINITE_PLACES = {"השרון", "הגליל", "הנגב", "המרכז", "הצפון", "הדרום", "הקריות", "הגולן", "העמק", "הערבה"}


def detect_lang(business: dict) -> str:
    """'he' when the business's name or category is written in Hebrew, else 'en'."""
    text = " ".join(str(business.get(k) or "") for k in ("name", "category", "category_he", "city", "location"))
    return "he" if gv.HEBREW.search(text) else "en"


def _norm_lang(lang: str | None, business: dict) -> str:
    lang = (lang or "").lower()[:2]
    return lang if lang in LANGS else detect_lang(business)


def _field(business: dict, key: str, lang: str) -> str:
    """business['<key>_<lang>'] if set, else business['<key>']; always a stripped string."""
    value = business.get(f"{key}_{lang}") or business.get(key) or ""
    return str(value).strip()


def _location(business: dict, lang: str) -> str:
    """The city, else the country. B2B suppliers sell nationwide, so they're asked about by country."""
    loc = "" if _profile_id(business) in B2B_PROFILES else (
        _field(business, "city", lang) or _field(business, "location", lang))
    if loc:
        return loc
    country = str(business.get("country") or ("IL" if lang == "he" else "")).upper()
    return COUNTRY_NAME.get(country, {}).get(lang, "")


def _in_loc(loc: str, lang: str) -> str:
    """' in Haifa' / ' בחיפה' (or '' when there's no location)."""
    if not loc:
        return ""
    if lang == "en":
        return f" in {loc}"
    if loc in HE_DEFINITE_PLACES:
        return " ב" + loc[1:]
    return (" ב" if gv.HEBREW.match(loc) else " ב-") + loc


def _he_prefix(word: str) -> str:
    """'ל' glued to a Hebrew word, 'ל-' before a Latin one (לקלסריקה, ל-Classerica)."""
    return word if gv.HEBREW.match(word) else "-" + word


def _name(business: dict, lang: str) -> str:
    """The name in the question's script: a Hebrew name for Hebrew questions, a Latin one for English."""
    names = [str(n).strip() for n in [business.get("name"), *(business.get("aliases") or [])] if n and str(n).strip()]
    for n in names:
        if bool(gv.HEBREW.search(n)) == (lang == "he"):
            return n
    if names:
        return names[0]
    return gv.parse_site(str(business.get("domain") or ""))[0]


def _profile_id(business: dict) -> str:
    p = business.get("profile") or ""
    if isinstance(p, dict):
        p = p.get("id") or p.get("type") or ""
    return str(p).strip().lower()


def _fill(template: str, lang: str, **fields) -> str:
    text = template
    if lang == "en":
        text = text.replace(" in {location}", "{in_loc}")
    else:
        text = text.replace(" ב{location}", "{in_loc}")
        text = text.replace("ל{name}", "ל{name_l}")
    fields.setdefault("name_l", _he_prefix(fields.get("name", "")) if lang == "he" else fields.get("name", ""))
    return text.format(**fields)


def build_light_questions(business: dict, lang: str | None = "he", n: int = 4) -> list[dict]:
    """About 3 recommendation ("discovery") questions and 1 question about the business by name.

    Missing city: falls back to the country (Israel for Hebrew sites) or no place at all.
    Missing category: no recommendation questions; asks about the business and its alternatives.
    Missing name: uses the domain. Nothing usable at all: returns []."""
    lang = _norm_lang(lang, business)
    n = max(0, min(int(n), MAX_QUESTIONS))
    category = _field(business, "category", lang)
    loc = _location(business, lang)
    name = _name(business, lang)
    fields = {"category": category, "location": loc, "in_loc": _in_loc(loc, lang), "name": name}

    discovery = []
    if category:
        templates = list(DISCOVERY[lang])
        if _profile_id(business) in B2B_PROFILES:
            templates.insert(1, B2B_DISCOVERY[lang])
        discovery = [_fill(t, lang, **fields) for t in templates]
    brand = []
    if name:
        brand = [_fill(t, lang, **fields) for t in BRAND[lang]]
        if not category:
            brand.insert(1, _fill(ALTERNATIVES[lang], lang, **fields))

    if not n:
        return []
    n_brand = min(len(brand), (1 if n >= 2 else 0) if discovery else n)
    n_disc = min(len(discovery), n - n_brand)
    if n_disc + n_brand < n:          # not enough of one kind: top up with the other
        n_brand = min(len(brand), n - n_disc)
    questions = [{"type": "discovery", "text": t} for t in discovery[:n_disc]]
    questions += [{"type": "brand", "text": t} for t in brand[:n_brand]]
    return list({q["text"]: q for q in questions}.values())


# ------------------------------------------------------------------ cost guard

DAY = 24 * 3600
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class BudgetRefused(Exception):
    """A light check was refused by the Budget. `code` is one of REFUSALS; `retry_after_s` may be None."""

    def __init__(self, code: str, retry_after_s: float | None = None):
        super().__init__(code)
        self.code = code
        self.retry_after_s = None if retry_after_s is None else max(0, int(retry_after_s + 0.999))


def _env_number(name: str, default: float, kind=float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return kind(default)
    try:
        value = kind(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None
    if value < 0:
        raise ValueError(f"{name} must be 0 or more, got {raw!r}")
    return value


def normalize_email(email: str) -> str:
    """Lower-case, '+tag' removed, and Gmail dots removed, so one inbox counts once."""
    email = (email or "").strip().lower()
    if not EMAIL.match(email):
        return ""
    local, domain = email.rsplit("@", 1)
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}" if local else ""


def normalize_domain(domain: str) -> str:
    return gv.parse_site(domain or "")[0]


class Budget:
    """SQLite-backed caps for paid light checks, safe across threads and processes.

    Over any rolling 24 hours: at most `daily_limit` checks (env AI_CHECK_DAILY_LIMIT, default 20),
    at most `daily_usd` dollars of estimated cost (env AI_CHECK_DAILY_USD, default 2.00), one check
    per domain and one per email. A check whose calls all failed still counts toward the daily
    count and dollars (it may have cost something) but frees its domain and email for a retry.
    Emails are stored only as a SHA-256 hash."""

    TABLE = "ai_light_checks"

    def __init__(self, db_path: str, *, daily_limit: int | None = None, daily_usd: float | None = None,
                 window_s: float = DAY, clock=time.time):
        self.db_path = str(db_path)
        self.daily_limit = int(_env_number("AI_CHECK_DAILY_LIMIT", 20, int) if daily_limit is None else daily_limit)
        self.daily_usd = float(_env_number("AI_CHECK_DAILY_USD", 2.00) if daily_usd is None else daily_usd)
        self.window_s = window_s
        self.clock = clock
        self._lock = threading.Lock()
        folder = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(folder, exist_ok=True)
        with self._tx() as db:
            db.execute(f"""CREATE TABLE IF NOT EXISTS {self.TABLE} (
                id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, domain TEXT NOT NULL,
                email_hash TEXT NOT NULL, cost_usd REAL NOT NULL, status TEXT NOT NULL)""")
            db.execute(f"CREATE INDEX IF NOT EXISTS {self.TABLE}_created ON {self.TABLE}(created)")

    class _Tx:
        def __init__(self, budget: "Budget"):
            self.budget = budget

        def __enter__(self) -> sqlite3.Connection:
            self.budget._lock.acquire()
            try:
                self.db = sqlite3.connect(self.budget.db_path, timeout=30, isolation_level=None)
                self.db.execute("BEGIN IMMEDIATE")   # one writer at a time, also across processes
            except BaseException:
                self.budget._lock.release()
                raise
            return self.db

        def __exit__(self, exc_type, exc, tb):
            try:
                self.db.execute("ROLLBACK" if exc_type else "COMMIT")
            finally:
                self.db.close()
                self.budget._lock.release()

    def _tx(self) -> "Budget._Tx":
        return Budget._Tx(self)

    @staticmethod
    def _hash(email: str) -> str:
        return hashlib.sha256(email.encode("utf-8")).hexdigest()

    def _refusal(self, db: sqlite3.Connection, now: float, domain: str, email: str, cost_usd: float):
        """(code, retry_after_s) for the first cap this check would break, or None."""
        if not domain:
            return "domain_required", None
        if not email:
            return "email_required", None
        since, t = now - self.window_s, self.TABLE
        row = db.execute(f"SELECT MAX(created) FROM {t} WHERE created > ? AND domain = ? AND status != 'failed'",
                         (since, domain)).fetchone()
        if row[0] is not None:
            return "domain_recent", row[0] + self.window_s - now
        row = db.execute(f"SELECT MAX(created) FROM {t} WHERE created > ? AND email_hash = ? AND status != 'failed'",
                         (since, self._hash(email))).fetchone()
        if row[0] is not None:
            return "email_recent", row[0] + self.window_s - now
        count, spent, oldest = db.execute(
            f"SELECT COUNT(*), COALESCE(SUM(cost_usd), 0), MIN(created) FROM {t} WHERE created > ?", (since,)).fetchone()
        wait = None if oldest is None else oldest + self.window_s - now
        if count >= self.daily_limit:
            return "daily_limit", wait
        if spent + cost_usd > self.daily_usd + 1e-9:
            return "daily_usd", wait
        return None

    def would_allow(self, domain: str, email: str, cost_usd: float = 0.0) -> tuple[str | None, int | None]:
        """Check without reserving: (None, None) if a check would run now, else (code, retry_after_s)."""
        with self._tx() as db:
            refusal = self._refusal(db, self.clock(), normalize_domain(domain), normalize_email(email), cost_usd)
        if not refusal:
            return None, None
        err = BudgetRefused(*refusal)
        return err.code, err.retry_after_s

    def reserve(self, domain: str, email: str, cost_usd: float) -> int:
        """Atomically check every cap and record the check. Returns its id; raises BudgetRefused."""
        domain, email, now = normalize_domain(domain), normalize_email(email), self.clock()
        with self._tx() as db:
            refusal = self._refusal(db, now, domain, email, max(0.0, float(cost_usd)))
            if refusal:
                raise BudgetRefused(*refusal)
            cur = db.execute(f"INSERT INTO {self.TABLE} (created, domain, email_hash, cost_usd, status) "
                             "VALUES (?, ?, ?, ?, 'running')", (now, domain, self._hash(email), max(0.0, float(cost_usd))))
            return int(cur.lastrowid)

    def finish(self, check_id: int, *, failed: bool = False) -> None:
        """Mark a reserved check done, or failed (frees its domain and email for a retry)."""
        with self._tx() as db:
            db.execute(f"UPDATE {self.TABLE} SET status = ? WHERE id = ?", ("failed" if failed else "done", check_id))

    def usage(self) -> dict:
        """Checks and estimated dollars in the last 24 hours, with the caps."""
        with self._tx() as db:
            count, spent = db.execute(f"SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM {self.TABLE} WHERE created > ?",
                                      (self.clock() - self.window_s,)).fetchone()
        return {"checks": count, "usd": round(spent, 4), "daily_limit": self.daily_limit, "daily_usd": self.daily_usd}


# ------------------------------------------------------------------- the check

DEFAULT_ENGINES = ("gemini", "perplexity")   # the two cheapest web-search engines in gv.PRICE_ASSUMPTIONS
LIGHT_QUESTIONS = 4
WORKERS = 4
VISIBLE_RATE = 0.67        # recommended in at least 2 of 3 recommendation answers = "visible"
GENERIC_DOMAINS = {"google.com", "vertexaisearch.cloud.google.com", "bing.com", "youtube.com", "wikipedia.org"}
NOT_KNOWN = re.compile(r"(?:could ?n[o']t|can ?n[o']t|cannot|was ?n[o']t able to|unable to) find|no (?:specific |reliable "
                       r"|public )?information|not familiar with|do ?n[o']t have (?:any )?(?:specific |reliable )?information"
                       r"|not aware of|לא מצאתי|אין לי מידע|לא מכיר|לא הצלחתי למצוא|אין מידע", re.I)


def per_answer_cost(engine: str, level: str = "typical") -> float:
    p = gv.PRICE_ASSUMPTIONS[engine]
    u = p[level]
    return u["in"] * p["usd_per_m_in"] / 1e6 + u["out"] * p["usd_per_m_out"] / 1e6 + u["searches"] * p["usd_per_search"]


def cheapest_engines(n: int = 2) -> list[str]:
    """Engines from gv.PRICE_ASSUMPTIONS, cheapest typical answer first."""
    return sorted((e for e in gv.ENGINE_FUNCS if e in gv.PRICE_ASSUMPTIONS), key=per_answer_cost)[:n]


def estimate_check_cost(questions: list[dict], engines) -> dict:
    """{"typical", "high"} dollars for one run of each question on each engine (gv.estimate_cost)."""
    est = gv.estimate_cost({"prompts": questions}, list(engines), 1, False)
    return {"typical": round(est["typical"], 4), "high": round(est["high"], 4)}


def _lead_name(body: str) -> str:
    """The name at the start of a list item: the bold part, else the text before ' - ' or ':'."""
    body = body.strip()
    bold = re.match(r"\*\*(.+?)\*\*|__(.+?)__", body)
    lead = (bold.group(1) or bold.group(2)) if bold else re.split(r"\s+[-–—]\s+|:\s|\s\(|,\s", body, 1)[0]
    lead = re.sub(r"\[\d{1,3}\]", "", lead).strip(" *_#.:-–—")
    return lead if 1 < len(lead) <= 60 and len(lead.split()) <= 6 and "?" not in lead else ""


def simple_names(text: str) -> list[str]:
    """Free, local stand-in for --extract: the lead name of each top-level list item or table row.
    Uses geo_visibility's list and table patterns; plain prose yields nothing."""
    names, header = [], True
    for line in gv.clean_text(text).splitlines():
        s = line.strip()
        if gv.SOURCES_HEADING.match(s):
            break
        if s.startswith("|"):
            if gv.TABLE_SEP.match(s):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if header:          # first row of a table is its header
                header = False
                continue
            name = next((_lead_name(c) for c in cells if c and not re.fullmatch(r"#?\d{1,3}\.?", c)), "")
            if name:
                names.append(name)
            continue
        header = True
        m = gv.LIST_ITEM.match(line)
        if m and not m["indent"]:
            name = _lead_name(m["body"])
            if name:
                names.append(name)
    return list(dict.fromkeys(names))


def _business_cfg(business: dict) -> dict:
    """The business dict geo_visibility expects (name, aliases, domain, own, country)."""
    own = gv.parse_site(str(business.get("domain") or ""))
    names = [str(n).strip() for n in [business.get("name"), *(business.get("aliases") or [])] if n and str(n).strip()]
    names = list(dict.fromkeys(names)) or [own[0] or "?"]
    return {"name": names[0], "aliases": names[1:], "domain": "".join(own), "own": own,
            "country": str(business.get("country") or "").upper()}


def _excerpt(text: str, pats: list, limit: int = EXCERPT_CHARS) -> str:
    """A short excerpt, starting near the business's first mention when there is one."""
    text = re.sub(r"\s+", " ", gv.clean_text(text)).strip()
    pos = gv.first_mention(text, pats)
    start = 0
    if pos and pos > limit - 80:
        start = text.rfind(" ", 0, max(0, pos - 60)) + 1
    out = text[start:start + limit]
    if start + limit < len(text):
        out = out[:out.rfind(" ")] if " " in out[40:] else out
        out += "…"
    return ("…" if start else "") + out


# ------------------------------------------------------------------ sample data
# Demo mode (no keys, nothing spent): made-up answers shaped like a typical small business's result,
# so the page shows what a real check looks like. Every name here is invented for the demo.
DEMO_NAME_PATTERNS = {"he": ["{t} פלוס", "{t} ישראל", "א.ב. {t}", "{t} 2000", "{t} אקספרס"],
                      "en": ["{t} Plus", "{t} Center", "A.B. {t}", "{t} 2000", "Express {t}"]}
DEMO_TOPIC = {"he": "שירותים", "en": "Services"}
DEMO_SOURCES = {"he": ["zap.co.il", "b144.co.il", "easy.co.il", "d.co.il", "facebook.com"],
                "en": ["yelp.com", "facebook.com", "bbb.org", "yellowpages.com", "reddit.com"]}
DEMO_LINES = {"he": ("הנה כמה אפשרויות:", "אפשרות טובה עם מבחר רחב.", "{name} – {category}.", "עסקים דומים:"),
              "en": ("Here are a few options:", "a solid option with a wide selection.", "{name} – {category}.",
                     "Similar businesses:")}


def demo_names(business: dict, lang: str) -> list[str]:
    """Five invented, plausible business names built from the business's main product word."""
    products = business.get(f"products_{lang}") or []
    topic = str(products[0]).strip() if products else ""
    category = _field(business, "category", lang)
    if not topic and category and len(category.split()) <= 2:
        topic = category
    topic = topic or DEMO_TOPIC[lang]
    if lang == "en":
        topic = topic.title()
    return [p.format(t=topic) for p in DEMO_NAME_PATTERNS[lang]]


def _demo_plan(questions: list[dict], engines: list[str]) -> set[tuple[str, str]]:
    """(question, engine) pairs whose sample answer names the business: every question by name, and
    one recommendation question per engine (a different one on each), i.e. 'mentioned in 1 of 3'."""
    disc = [q["text"] for q in questions if q.get("type", "discovery") == "discovery"]
    plan = {(q["text"], e) for q in questions if q.get("type") == "brand" for e in engines}
    if disc:
        plan |= {(disc[i % len(disc)], e) for i, e in enumerate(engines)}
    return plan


def demo_answer(job: dict, biz: dict, names: list[str], mentioned: bool, lang: str, category: str = "",
                display: str = "") -> dict:
    """A made-up answer: a short list of invented businesses, with this business (as `display`, the name
    in the question's script) in it when `mentioned`. Questions by name get a sentence about the
    business first. Sources are local directories for the business's country. Deterministic."""
    prompt, engine = job["prompt"], job["engine"]
    rnd = random.Random(hashlib.md5(f"{prompt}|{engine}".encode()).hexdigest())
    intro, blurb, about, similar = DEMO_LINES[lang]
    display = display or biz["name"]
    is_brand = biz["name"] in prompt or any(a and a in prompt for a in biz["aliases"])
    picks = rnd.sample(names, k=min(3, len(names)))
    lines = []
    if is_brand:
        lines += [about.format(name=display, category=category or "?"), "", similar]
    else:
        lines.append(intro)
        if mentioned:
            picks.insert(rnd.randint(1, len(picks)), display)
    lines += [f"{i}. {n} - {blurb}" for i, n in enumerate(picks, 1)]
    sources = rnd.sample(DEMO_SOURCES["he" if biz.get("country") == "IL" else "en"], 3)
    cites = [{"url": f"https://{d}/page{rnd.randint(1, 99)}", "title": d} for d in sources]
    if is_brand and biz["domain"]:
        cites.append({"url": f"https://www.{biz['domain']}/", "title": biz["name"]})
    return {"text": "\n".join(lines), "citations": cites, "retrieved": list(cites), "finish": "demo"}


def _refusal(code: str, lang: str, retry_after_s: int | None = None) -> dict:
    return {"ok": False, "refused": code, "reason": text(lang, "refused_" + code, hours=_hours(retry_after_s)),
            "retry_after_s": retry_after_s, "demo": False}


def _hours(seconds: int | None) -> int:
    return max(1, round((seconds or 0) / 3600))


def run_light_check(business: dict, *, engines=DEFAULT_ENGINES, keys: dict | None = None, demo: bool = False,
                    lang: str | None = "he", ask=None, budget: Budget | None = None, email: str | None = None,
                    questions: list[dict] | None = None) -> dict:
    """Ask up to 4 questions once each on 1-2 engines and say whether the business came up.

    keys:   engine -> API key. None reads each engine's key_env variable (values are never logged).
            Engines without a key are skipped; with no key at all, or demo=True, the result is sample
            data with "demo": true and nothing is spent or counted against the budget.
    ask:    ask(job) -> answer dict, as in gv.run_all (tests inject a fake); default gv.live_ask.
    budget: a Budget; paid checks are reserved against it first and refused with
            {"ok": False, "refused": code, "reason": text, "retry_after_s": ...} when a cap is hit.
    email:  the visitor's email for the per-email cap (default business["email"])."""
    lang = _norm_lang(lang, business)
    engines = list(dict.fromkeys(engines or ()))
    unknown = [e for e in engines if e not in gv.ENGINE_FUNCS]
    if not engines or unknown or len(engines) > MAX_ENGINES:
        raise ValueError(f"engines must be 1-{MAX_ENGINES} of {sorted(gv.ENGINE_FUNCS)}, got {engines}")
    questions = (questions or build_light_questions(business, lang, LIGHT_QUESTIONS))[:MAX_QUESTIONS]
    if not questions:
        raise ValueError("the business needs at least a name, a domain or a category to ask about")

    biz = _business_cfg(business)
    if keys is None:
        keys = {e: os.environ.get(gv.DEFAULT_ENGINES[e]["key_env"], "") for e in engines}
    keys = {e: k for e, k in keys.items() if e in engines and k}
    demo = bool(demo or not keys)
    if demo:
        keys = {e: "demo" for e in engines}
        names, plan = demo_names(business, lang), _demo_plan(questions, engines)
        category, display = _field(business, "category", lang), _name(business, lang)
        ask = lambda job: demo_answer(job, biz, names, (job["prompt"], job["engine"]) in plan,  # noqa: E731
                                      lang, category, display)
    elif ask is None:
        ask = gv.live_ask
    used = [e for e in engines if e in keys]
    cost = {"typical": 0.0, "high": 0.0} if demo else estimate_check_cost(questions, used)

    check_id = None
    if budget is not None and not demo:
        try:
            check_id = budget.reserve(business.get("domain") or "", email or business.get("email") or "",
                                      cost["typical"])
        except BudgetRefused as exc:
            return _refusal(exc.code, lang, exc.retry_after_s)

    cfg = {"business": biz, "prompts": questions, "competitors": list(business.get("competitors") or []),
           "engines": {e: dict(gv.DEFAULT_ENGINES[e]) for e in used}}
    try:
        results, _ = gv.run_all(cfg, keys, ask, runs=1, workers=WORKERS,
                                extract=lambda question, answer, tag: simple_names(answer))
    except BaseException:
        if check_id is not None:
            budget.finish(check_id, failed=True)
        raise
    if check_id is not None:
        budget.finish(check_id, failed=all(r["error"] for r in results))
    out = summarize_light(results, biz, used, lang)
    out.update({"ok": True, "refused": None, "reason": None, "retry_after_s": None, "demo": demo,
                "questions": questions, "cost_estimate_usd": cost["typical"], "cost_estimate_high_usd": cost["high"]})
    out["by_lang"] = {other: localize(out, other) for other in LANGS}
    return out


def localize(result: dict, lang: str) -> dict:
    """The words of a check in `lang`, re-rendered from its numbers: {"verdict_text", "insights"} for a
    finished check, {"reason"} for a refused one. The website stores both languages (result["by_lang"]),
    so a check asked for on the Hebrew page reads in English on the English page and vice versa."""
    lang = lang if lang in TEXT else "en"
    if result.get("refused"):
        key = "refused_" + str(result["refused"])
        return {"reason": text(lang, key, hours=_hours(result.get("retry_after_s"))) if key in TEXT[lang] else ""}
    verdict = str((result.get("overall") or {}).get("verdict") or "no_data")
    return {"verdict_text": text(lang, "verdict_" + verdict), "insights": build_insights(result, lang)}


def _brand_known(rows: list[dict]) -> bool | None:
    brand = [r for r in rows if r["type"] == "brand" and not r["error"]]
    if not brand:
        return None
    return any(r["mentioned"] and not NOT_KNOWN.search(r["text"]) for r in brand)


def _in_answer_order(row: dict) -> list[str]:
    """The other businesses an answer named, in the order it named them (gv sorts them by name)."""
    named = [n for n in (row.get("named") or []) if n in row["others"]]
    return named + [n for n in row["others"] if n not in named]


def summarize_light(results: list[dict], biz: dict, engines: list[str], lang: str) -> dict:
    """The website's result dict (minus the run metadata) from gv.run_all rows."""
    ok = [r for r in results if not r["error"]]
    disc = [r for r in ok if r["type"] == "discovery"]
    pats = gv.name_patterns(biz)
    per_engine = {}
    for e in engines:
        rows = [r for r in ok if r["engine"] == e]
        ranks = [r["rank"] for r in rows if r["type"] == "discovery" and r["rank"]]
        per_engine[e] = {
            "label": gv.DEFAULT_ENGINES[e]["label"],
            "asked": len(rows), "mentioned_count": sum(bool(r["mentioned"]) for r in rows),
            "discovery_asked": sum(r["type"] == "discovery" for r in rows),
            "recommended_count": sum(bool(r["mentioned"]) for r in rows if r["type"] == "discovery"),
            "cited_own_site": sum(bool(r["own_cited"]) for r in rows),
            "best_rank": min(ranks) if ranks else None,
            "brand_known": _brand_known(rows),
            "errors": sum(1 for r in results if r["engine"] == e and r["error"]),
        }
    basis = disc if disc else ok
    rate = round(sum(bool(r["mentioned"]) for r in basis) / len(basis), 2) if basis else None
    if not ok:
        verdict = "no_data"
    elif not disc:
        verdict = "no_category"
    else:
        verdict = "not_visible" if rate == 0 else "visible" if rate >= VISIBLE_RATE else "sometimes"
    overall = {"mention_rate": rate, "basis": "discovery" if disc else "all", "answers": len(ok),
               "mentioned": sum(bool(r["mentioned"]) for r in basis), "verdict": verdict,
               "verdict_text": text(lang, "verdict_" + verdict)}

    others = Counter(n for r in ok for n in r["others"])
    competitors = [{"name": n, "count": c} for n, c in others.most_common(6)]
    cited = Counter(d for r in ok for d in dict.fromkeys(r["cited_domains"]) if d)   # ties keep first-seen order
    sources = [{"domain": d, "count": c, "own": gv.is_own(d, biz["own"])} for d, c in cited.most_common(8)]
    answers = [{"engine": r["engine"], "label": gv.DEFAULT_ENGINES[r["engine"]]["label"], "type": r["type"],
                "question": r["prompt"], "mentioned": r["mentioned"], "own_cited": r["own_cited"], "rank": r["rank"],
                "others": _in_answer_order(r), "excerpt": "" if r["error"] else _excerpt(r["text"], pats),
                "error": bool(r["error"])}
               for r in results]
    out = {"lang": lang, "business": biz["name"], "domain": biz["domain"], "engines_used": list(engines),
           "per_engine": per_engine, "overall": overall, "competitors_named": competitors,
           "sources": sources, "answers": answers}
    out["insights"] = build_insights(out, lang)
    return out


# ------------------------------------------------------------ bilingual text
# Hebrew addresses the owner in the plural ("אתכם"), which reads naturally for a business.
# Entries that start with a verb come as (one engine, several engines) for Hebrew agreement.

TEXT = {
    "en": {
        "assistants": "AI assistants",
        "verdict_visible": "AI assistants recommended you in most of our test questions.",
        "verdict_sometimes": "AI assistants recommended you in some answers, but not in most.",
        "verdict_not_visible": "AI assistants didn't recommend you in any of our test questions.",
        "verdict_no_category": "We only asked about you by name, because we don't know your business category yet.",
        "verdict_no_data": "We couldn't get answers from the AI assistants this time. Please try again later.",
        "refused_daily_limit": "We've reached today's limit of free AI checks. Please try again in {hours}.",
        "refused_daily_usd": "We've reached today's limit of free AI checks. Please try again in {hours}.",
        "refused_domain_recent": "This website was already checked in the last 24 hours. You can check it again in {hours}.",
        "refused_email_recent": "This email already ran a check in the last 24 hours. You can run another one in {hours}.",
        "refused_email_required": "Please enter a valid email address to run the AI check.",
        "refused_domain_required": "Please enter your website address to run the AI check.",
        "ins_instead": ("{who} recommended {count} but not you: {names}.",) * 2,
        "ins_beside": "Other businesses named next to you: {names}.",
        "ins_sources": ("{who} relied on these sites: {sites}. Getting listed or reviewed there can help you show up.",) * 2,
        "ins_own_never": "No answer cited your website. Clear text about your services, area and contact details "
                         "helps AI assistants quote you.",
        "ins_own_cited": "Your website was cited as a source in {k} of {n} answers. That's a good sign.",
        "ins_own_some": "Your website was cited as a source in only {k} of {n} answers. Clear text about your "
                        "services, area and contact details helps AI assistants quote you more.",
        "ins_brand_unknown": ("{who} didn't seem to know your business when asked about it by name.",) * 2,
        "ins_gap": "{good} recommended you, but {bad} didn't.",
        "ins_visible": "You came up in {k} of {n} answers that asked for a recommendation. Keep your details the same "
                       "everywhere so it stays that way.",
        "ins_recheck": "AI answers change often, so it's worth checking again in a month.",
    },
    "he": {
        "assistants": "עוזרי ה-AI",
        "verdict_visible": "עוזרי ה-AI המליצו עליכם ברוב שאלות הבדיקה.",
        "verdict_sometimes": "עוזרי ה-AI המליצו עליכם בחלק מהתשובות, אבל לא ברובן.",
        "verdict_not_visible": "עוזרי ה-AI לא המליצו עליכם באף אחת משאלות הבדיקה.",
        "verdict_no_category": "שאלנו עליכם רק לפי השם, כי עדיין לא ידוע לנו תחום העסק.",
        "verdict_no_data": "לא הצלחנו לקבל תשובות מעוזרי ה-AI הפעם. נסו שוב מאוחר יותר.",
        "refused_daily_limit": "הגענו למכסת הבדיקות החינמיות להיום. נסו שוב בעוד {hours}.",
        "refused_daily_usd": "הגענו למכסת הבדיקות החינמיות להיום. נסו שוב בעוד {hours}.",
        "refused_domain_recent": "האתר הזה כבר נבדק ב-24 השעות האחרונות. אפשר לבדוק אותו שוב בעוד {hours}.",
        "refused_email_recent": "כבר הרצתם בדיקה עם המייל הזה ב-24 השעות האחרונות. אפשר להריץ בדיקה נוספת בעוד {hours}.",
        "refused_email_required": "כדי להריץ את בדיקת ה-AI צריך להזין כתובת מייל תקינה.",
        "refused_domain_required": "כדי להריץ את בדיקת ה-AI צריך להזין את כתובת האתר שלכם.",
        "ins_instead": ("{who} המליץ על {count}, אבל לא עליכם: {names}.",
                        "{who} המליצו על {count}, אבל לא עליכם: {names}."),
        "ins_beside": "עסקים אחרים שהוזכרו לצדכם: {names}.",
        "ins_sources": ("{who} נשען על האתרים האלה: {sites}. כדאי לדאוג שתופיעו שם (רישום, ביקורות או כתבה).",
                        "{who} נשענו על האתרים האלה: {sites}. כדאי לדאוג שתופיעו שם (רישום, ביקורות או כתבה)."),
        "ins_own_never": "אף תשובה לא ציטטה את האתר שלכם. טקסט ברור על השירותים, אזור השירות ופרטי הקשר "
                         "עוזר לעוזרי AI לצטט אתכם.",
        "ins_own_cited": "האתר שלכם צוטט כמקור ב-{k} מתוך {n} תשובות. זה סימן טוב.",
        "ins_own_some": "האתר שלכם צוטט כמקור רק ב-{k} מתוך {n} תשובות. טקסט ברור על השירותים, אזור השירות "
                        "ופרטי הקשר יעזור לעוזרי AI לצטט אתכם יותר.",
        "ins_brand_unknown": ("{who} לא הכיר את העסק שלכם כששאלנו עליו בשמו.",
                              "{who} לא הכירו את העסק שלכם כששאלנו עליו בשמו."),
        "ins_gap": "{good} המליץ עליכם, אבל {bad} לא.",
        "ins_visible": "הופעתם ב-{k} מתוך {n} תשובות לשאלות שביקשו המלצה. כדאי לשמור על פרטים זהים בכל מקום "
                       "כדי שזה יישאר כך.",
        "ins_recheck": "התשובות של עוזרי AI משתנות לעיתים קרובות, לכן כדאי לבדוק שוב בעוד חודש.",
    },
}


def _hours_text(hours: int, lang: str) -> str:
    if lang == "he":
        return {1: "כשעה", 2: "כשעתיים"}.get(hours, f"כ-{hours} שעות")
    return "about 1 hour" if hours == 1 else f"about {hours} hours"


def text(lang: str, key: str, labels: list[str] | None = None, **fields) -> str:
    """One string in `lang`. `labels` names the engines a verb refers to (Hebrew verbs agree with it)."""
    lang = lang if lang in TEXT else "en"
    entry = TEXT[lang][key]
    if isinstance(entry, tuple):
        one = labels is not None and len(labels) == 1
        entry = entry[0] if one else entry[1]
        fields["who"] = labels[0] if one else TEXT[lang]["assistants"]
    if "hours" in fields:
        fields["hours"] = _hours_text(fields["hours"], lang)
    return entry.format(**fields)


def _count_text(n: int, lang: str) -> str:
    if lang == "he":
        return "עסק אחר" if n == 1 else f"{n} עסקים אחרים"
    return "another business" if n == 1 else f"{n} other businesses"


def build_insights(result: dict, lang: str) -> list[str]:
    """2-4 plain-language takeaways from a light-check result (needs per_engine, overall, answers,
    competitors_named and sources)."""
    per, overall = result["per_engine"], result["overall"]
    answers = [a for a in result["answers"] if not a["error"]]
    if not answers:
        return [text(lang, "verdict_no_data"), text(lang, "ins_recheck")]

    def labels(engines) -> list[str]:
        return [per[e]["label"] for e in dict.fromkeys(engines)]

    out = []
    disc = [a for a in answers if a["type"] == "discovery"]
    if overall["verdict"] == "visible":
        out.append(text(lang, "ins_visible", k=overall["mentioned"], n=len(disc)))
    missed = [a for a in disc if not a["mentioned"] and a["others"]]
    instead = list(dict.fromkeys(n for a in missed for n in a["others"]))
    if instead:
        out.append(text(lang, "ins_instead", labels(a["engine"] for a in missed),
                        count=_count_text(len(instead), lang),
                        names=", ".join(instead[:5]) + (", …" if len(instead) > 5 else "")))
    elif result["competitors_named"]:
        out.append(text(lang, "ins_beside", names=", ".join(c["name"] for c in result["competitors_named"][:4])))
    sites = [s["domain"] for s in result["sources"] if not s["own"] and s["domain"] not in GENERIC_DOMAINS][:3]
    if sites:
        out.append(text(lang, "ins_sources", labels(a["engine"] for a in answers), sites=", ".join(sites)))
    own = sum(bool(a["own_cited"]) for a in answers)
    if not own:
        out.append(text(lang, "ins_own_never"))
    else:
        out.append(text(lang, "ins_own_cited" if 2 * own >= len(answers) else "ins_own_some", k=own, n=len(answers)))
    unknown = [e for e, p in per.items() if p["brand_known"] is False]
    good = [e for e, p in per.items() if p["recommended_count"]]
    bad = [e for e, p in per.items() if p["discovery_asked"] and not p["recommended_count"]]
    if unknown:
        out.append(text(lang, "ins_brand_unknown", labels(unknown)))
    elif good and bad:
        out.append(text(lang, "ins_gap", good=", ".join(labels(good)), bad=", ".join(labels(bad))))
    if len(out) < 2:
        out.append(text(lang, "ins_recheck"))
    return out[:4]
