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
    loc = _field(business, "city", lang) or _field(business, "location", lang)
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
