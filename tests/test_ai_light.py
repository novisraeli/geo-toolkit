"""Offline tests for geo_ai_light.py. Run: .venv\\Scripts\\python.exe -m pytest -q tests/test_ai_light.py

No API keys, no network (see conftest.py). Answers come from a fake `ask` or from the
geo_visibility response fixtures run through the real parsers.
"""

import json
import threading
from collections import Counter
from pathlib import Path

import pytest

import geo_ai_light as light
import geo_visibility as gv

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ai_light"

CLASSERICA = {"name": "קלסריקה", "aliases": ["Classerica", "Klaserika"], "domain": "classerica.com",
              "category": "יצרן קלסרים וציוד משרדי", "category_en": "binder and office supplies manufacturer",
              "country": "IL", "profile": "b2b"}
SALON = {"name": "Bloom Hair Studio", "aliases": [], "domain": "https://www.bloomhair.com/",
         "category": "hair salon", "city": "Austin", "country": "US", "profile": "local"}


def hebrew(text):
    return bool(gv.HEBREW.search(text))


# ------------------------------------------------------------------ questions

def test_hebrew_questions_three_discovery_one_brand():
    qs = light.build_light_questions(CLASSERICA, "he")
    assert [q["type"] for q in qs] == ["discovery", "discovery", "discovery", "brand"]
    assert all(hebrew(q["text"]) and q["text"].endswith("?") for q in qs)
    assert "יצרן קלסרים וציוד משרדי בישראל" in qs[0]["text"]     # no city: falls back to the country
    assert qs[-1]["text"] == "מה אתה יודע על קלסריקה?"
    assert any("בכמויות גדולות" in q["text"] for q in qs)          # B2B profile wording


def test_hebrew_wording_needs_no_gender_agreement():
    """The old templates ('המומלצים', 'אמין', 'טוב') broke for a feminine or singular category."""
    qs = light.build_light_questions({"name": "מספרת שירן", "category": "מספרה", "city": "חיפה"}, "he")
    texts = " ".join(q["text"] for q in qs)
    assert "מספרה בחיפה" in texts
    for awkward in ("המומלצים ב", "אמין", "טוב ב"):
        assert awkward not in texts


def test_english_questions_use_latin_alias_and_language_fields():
    qs = light.build_light_questions(CLASSERICA, "en")
    assert not any(hebrew(q["text"]) for q in qs)
    assert qs[0]["text"] == "What are the best binder and office supplies manufacturer options in Israel?"
    assert qs[-1] == {"type": "brand", "text": "What do you know about Classerica in Israel?"}


def test_english_reuses_geo_visibility_templates():
    qs = [q["text"] for q in light.build_light_questions(dict(SALON, profile=""), "en")]
    assert qs[0] == "What are the best hair salon options in Austin?"
    assert qs[1] == gv.PROMPT_TEMPLATES["en"]["discovery"][1].format(category="hair salon", location="Austin")
    assert qs[2] == gv.PROMPT_TEMPLATES["en"]["discovery"][2].format(category="hair salon", location="Austin")


@pytest.mark.parametrize("n, kinds", [(0, []), (1, ["discovery"]),(2, ["discovery", "brand"]), (3, ["discovery"] * 2 + ["brand"]),
                                      (4, ["discovery"] * 3 + ["brand"]), (9, ["discovery"] * 3 + ["brand"])])
def test_question_count_is_capped(n, kinds):
    assert [q["type"] for q in light.build_light_questions(SALON, "en", n=n)] == kinds


def test_missing_city_and_country_drops_the_place():
    qs = light.build_light_questions({"name": "Bloom", "category": "hair salon"}, "en")
    assert qs[0]["text"] == "What are the best hair salon options?"
    assert qs[-1]["text"] == "What do you know about Bloom?"


def test_missing_category_asks_about_the_business_and_alternatives():
    he = light.build_light_questions({"name": "קלסריקה", "aliases": ["Classerica"]}, "he")
    assert {q["type"] for q in he} == {"brand"}
    assert "מה האלטרנטיבות הטובות לקלסריקה בישראל?" in [q["text"] for q in he]
    en = light.build_light_questions({"name": "קלסריקה", "aliases": ["Classerica"]}, "en")
    assert "What are some good alternatives to Classerica?" in [q["text"] for q in en]


def test_missing_name_uses_domain_and_nothing_gives_nothing():
    qs = light.build_light_questions({"domain": "https://www.x.co.il/", "city": "השרון", "category": "מספרה"}, "he")
    assert qs[0]["text"] == "תוכל להמליץ לי על מספרה בשרון?"
    assert qs[-1]["text"] == "מה אתה יודע על x.co.il?"
    assert light.build_light_questions({}, "he") == []
    assert light.build_light_questions({"category": "מספרה"}, "he", n=4)[0]["type"] == "discovery"


def test_lang_auto_detects_from_business():
    assert hebrew(light.build_light_questions(CLASSERICA, None)[0]["text"])
    assert not hebrew(light.build_light_questions(SALON, "auto")[0]["text"])


# ---------------------------------------------------------------------- budget

class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def budget(tmp_path, clock):
    return light.Budget(tmp_path / "data" / "app.db", daily_limit=3, daily_usd=1.00, clock=clock)


def refused(budget, domain, email, cost=0.1):
    with pytest.raises(light.BudgetRefused) as info:
        budget.reserve(domain, email, cost)
    return info.value


def test_budget_defaults_and_env(tmp_path, monkeypatch):
    b = light.Budget(tmp_path / "a.db")
    assert (b.daily_limit, b.daily_usd) == (20, 2.00)
    monkeypatch.setenv("AI_CHECK_DAILY_LIMIT", "5")
    monkeypatch.setenv("AI_CHECK_DAILY_USD", "0.75")
    b = light.Budget(tmp_path / "a.db")
    assert (b.daily_limit, b.daily_usd) == (5, 0.75)
    monkeypatch.setenv("AI_CHECK_DAILY_LIMIT", "lots")
    with pytest.raises(ValueError, match="AI_CHECK_DAILY_LIMIT"):
        light.Budget(tmp_path / "a.db")


def test_budget_one_check_per_domain_per_24h(budget, clock):
    budget.reserve("https://www.shop.co.il/", "a@x.com", 0.1)
    err = refused(budget, "shop.co.il", "b@x.com")
    assert err.code == "domain_recent" and err.retry_after_s == 24 * 3600
    clock.t += 23 * 3600
    assert refused(budget, "http://SHOP.co.il/about", "c@x.com").retry_after_s == 3600
    clock.t += 3601
    budget.reserve("shop.co.il", "d@x.com", 0.1)


def test_budget_one_check_per_email_per_24h(budget, clock):
    budget.reserve("one.com", "Dana.Levi+test@Gmail.com", 0.1)
    assert refused(budget, "two.com", "danalevi@gmail.com").code == "email_recent"
    assert refused(budget, "two.com", " DANA.LEVI+other@googlemail.com ").code == "email_recent"
    clock.t += 24 * 3600 + 1
    budget.reserve("two.com", "danalevi@gmail.com", 0.1)


def test_budget_daily_count_cap(budget, clock):
    for i in range(3):
        budget.reserve(f"d{i}.com", f"u{i}@x.com", 0.01)
    err = refused(budget, "d9.com", "u9@x.com")
    assert err.code == "daily_limit" and err.retry_after_s == 24 * 3600
    assert budget.usage()["checks"] == 3
    clock.t += 24 * 3600 + 1
    budget.reserve("d9.com", "u9@x.com", 0.01)


def test_budget_daily_dollar_cap(budget):
    budget.reserve("a.com", "a@x.com", 0.60)
    assert refused(budget, "b.com", "b@x.com", 0.41).code == "daily_usd"
    budget.reserve("b.com", "b@x.com", 0.40)                 # exactly at the cap is fine
    assert budget.usage()["usd"] == pytest.approx(1.00)


def test_budget_needs_domain_and_valid_email(budget):
    assert refused(budget, "", "a@x.com").code == "domain_required"
    assert refused(budget, "a.com", "not-an-email").code == "email_required"
    assert refused(budget, "a.com", None).code == "email_required"


def test_failed_check_frees_domain_and_email_but_still_counts(budget):
    check = budget.reserve("a.com", "a@x.com", 0.3)
    budget.finish(check, failed=True)
    budget.reserve("a.com", "a@x.com", 0.3)
    assert budget.usage() == {"checks": 2, "usd": 0.6, "daily_limit": 3, "daily_usd": 1.0}


def test_would_allow_does_not_reserve(budget):
    assert budget.would_allow("a.com", "a@x.com", 0.1) == (None, None)
    assert budget.would_allow("a.com", "a@x.com", 0.1) == (None, None)
    budget.reserve("a.com", "a@x.com", 0.1)
    assert budget.would_allow("a.com", "b@x.com")[0] == "domain_recent"


def test_emails_are_stored_hashed(budget, tmp_path):
    import sqlite3
    budget.reserve("a.com", "secret.person@x.com", 0.1)
    with sqlite3.connect(budget.db_path) as db:
        dump = "\n".join(db.iterdump())
    assert "secret" not in dump and "a.com" in dump


def test_budget_is_safe_under_concurrency(tmp_path, clock):
    """Many threads, two Budget objects on one file (like two worker processes): caps still hold exactly."""
    path = tmp_path / "app.db"
    budgets = [light.Budget(path, daily_limit=20, daily_usd=1.50, clock=clock) for _ in range(2)]

    def race(jobs):
        start, ok, codes, lock = threading.Barrier(len(jobs)), [], [], threading.Lock()

        def worker(i, domain, email):
            start.wait()
            try:
                budgets[i % 2].reserve(domain, email, 0.05)
                with lock:
                    ok.append(domain)
            except light.BudgetRefused as exc:
                with lock:
                    codes.append(exc.code)

        threads = [threading.Thread(target=worker, args=(i, *job)) for i, job in enumerate(jobs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return ok, Counter(codes)

    ok, codes = race([("same.com", f"u{i}@x.com") for i in range(25)])           # one domain
    assert ok == ["same.com"] and codes == {"domain_recent": 24}
    ok, codes = race([(f"s{i}.com", "same@x.com") for i in range(25)])           # one email
    assert len(ok) == 1 and codes == {"email_recent": 24}
    ok, codes = race([(f"d{i}.com", f"d{i}@x.com") for i in range(50)])          # daily count
    assert len(ok) == 18 and codes == {"daily_limit": 32}
    assert budgets[1].usage()["checks"] == 20


def test_dollar_cap_is_safe_under_concurrency(tmp_path, clock):
    budget = light.Budget(tmp_path / "app.db", daily_limit=100, daily_usd=1.00, clock=clock)
    start, ok = threading.Barrier(40), []

    def worker(i):
        start.wait()
        try:
            budget.reserve(f"d{i}.com", f"d{i}@x.com", 0.15)
            ok.append(i)
        except light.BudgetRefused as exc:
            assert exc.code == "daily_usd"

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 6 and budget.usage()["usd"] <= 1.00
