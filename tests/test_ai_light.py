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


# --------------------------------------------------------------- the check

ANSWERS = json.loads((FIXTURES / "answers.json").read_text(encoding="utf-8"))


def fake_ask(plan, calls=None):
    """ask(job) that answers from ANSWERS: plan maps (engine, "brand"|"discovery") -> fixture name or Exception."""
    def ask(job):
        if calls is not None:
            calls.append(job)
        brand = any(n in job["prompt"] for n in ("קלסריקה", "Classerica", "Bloom"))
        outcome = plan[(job["engine"], "brand" if brand else "discovery")]
        if isinstance(outcome, Exception):
            raise outcome
        return json.loads(json.dumps(ANSWERS[outcome]))
    return ask


HE_PLAN = {("gemini", "discovery"): "he_competitors_only", ("gemini", "brand"): "he_brand_unknown",
           ("perplexity", "discovery"): "he_recommended_own_site", ("perplexity", "brand"): "he_brand_known"}
KEYS = {"gemini": "test-key", "perplexity": "test-key"}


def test_run_light_check_measures_mentions_citations_ranks_and_competitors():
    calls = []
    r = light.run_light_check(CLASSERICA, keys=KEYS, ask=fake_ask(HE_PLAN, calls), lang="he")
    assert r["ok"] and r["demo"] is False and r["refused"] is None
    assert r["engines_used"] == ["gemini", "perplexity"]
    assert len(calls) == 8 and {c["run"] for c in calls} == {0}           # 4 questions x 2 engines, 1 run each
    assert {c["country"] for c in calls} == {"IL"}
    g, p = r["per_engine"]["gemini"], r["per_engine"]["perplexity"]
    assert (g["asked"], g["mentioned_count"], g["recommended_count"], g["cited_own_site"]) == (4, 1, 0, 0)
    assert g["best_rank"] is None and g["brand_known"] is False
    assert (p["asked"], p["mentioned_count"], p["recommended_count"], p["cited_own_site"]) == (4, 4, 3, 4)
    assert p["best_rank"] == 2 and p["brand_known"] is True
    assert r["overall"]["mention_rate"] == 0.5 and r["overall"]["verdict"] == "sometimes"
    assert r["answers"][0]["others"] == ["OfficePro", "נייר ועוד", "משרד פלוס"]          # in answer order
    names = [c["name"] for c in r["competitors_named"]]
    assert set(names) == {"OfficePro", "נייר ועוד", "משרד פלוס"} and "קלסריקה" not in names
    assert r["sources"][0] == {"domain": "zap.co.il", "count": 6, "own": False}
    assert {"domain": "classerica.com", "count": 4, "own": True} in r["sources"]
    assert r["cost_estimate_usd"] == light.estimate_check_cost(r["questions"], ["gemini", "perplexity"])["typical"] > 0
    assert all(len(a["excerpt"]) <= light.EXCERPT_CHARS + 2 for a in r["answers"])
    assert 2 <= len(r["insights"]) <= 4 and all(hebrew(i) for i in r["insights"])


def test_not_mentioned_anywhere_gives_competitor_and_source_insights():
    plan = {("gemini", "discovery"): "he_competitors_only", ("gemini", "brand"): "he_brand_unknown"}
    r = light.run_light_check(CLASSERICA, engines=("gemini",), keys={"gemini": "k"}, ask=fake_ask(plan), lang="he")
    assert r["overall"]["verdict"] == "not_visible" and r["overall"]["mention_rate"] == 0
    assert r["insights"][0] == "Gemini המליץ על 3 עסקים אחרים, אבל לא עליכם: OfficePro, נייר ועוד, משרד פלוס."
    assert r["insights"][1].startswith("Gemini נשען על האתרים האלה: zap.co.il, b144.co.il.")
    assert "אף תשובה לא ציטטה את האתר שלכם" in r["insights"][2]
    assert r["insights"][3] == "Gemini לא הכיר את העסק שלכם כששאלנו עליו בשמו."


def test_english_check_with_table_answers_and_markdown_links():
    plan = {("perplexity", "discovery"): "en_competitors_only", ("perplexity", "brand"): "en_brand_unknown",
            ("gemini", "discovery"): "en_recommended_own_site", ("gemini", "brand"): "en_brand_unknown"}
    r = light.run_light_check(SALON, keys=KEYS, ask=fake_ask(plan), lang="en")
    assert r["per_engine"]["gemini"]["best_rank"] == 2 and r["per_engine"]["gemini"]["cited_own_site"] == 3
    assert r["per_engine"]["perplexity"]["recommended_count"] == 0
    assert {c["name"] for c in r["competitors_named"]} == {"Velvet Chair", "Shear Joy Salon"}
    assert r["insights"][0] == "Perplexity recommended 2 other businesses but not you: Velvet Chair, Shear Joy Salon."
    assert "AI assistants relied on these sites: yelp.com, maps.google.com." in r["insights"][1]
    assert r["insights"][3] == "AI assistants didn't seem to know your business when asked about it by name."
    assert "bloomhair.com/book" not in r["answers"][0]["excerpt"]        # markdown link targets removed


def test_real_parsers_on_geo_visibility_fixtures(load):
    """The full path through gv.ask_gemini / gv.ask_perplexity with their response fixtures."""
    replies = {"gemini": load("gemini", "hebrew"), "perplexity": load("perplexity", "agent_normal")}

    def ask(job):
        post = lambda *a: json.loads(json.dumps(replies[job["engine"]]))  # noqa: E731
        if job["engine"] == "gemini":
            return gv.ask_gemini(job["prompt"], "m", job["key"], job["country"], post=post, head=lambda u: "")
        return gv.ask_perplexity(job["prompt"], "", job["key"], job["country"], post=post)

    r = light.run_light_check(CLASSERICA, keys=KEYS, ask=ask, lang="he")
    g, p = r["per_engine"]["gemini"], r["per_engine"]["perplexity"]
    assert g["mentioned_count"] == 4 and g["best_rank"] == 2 and g["cited_own_site"] == 4
    assert p["mentioned_count"] == 4 and p["cited_own_site"] == 4 and p["best_rank"] is None
    assert r["competitors_named"] == [{"name": "OfficePro", "count": 4}]
    assert r["overall"]["verdict"] == "visible"


def test_failed_calls_are_not_misses():
    plan = {("gemini", "discovery"): gv.APIError("HTTP 500"), ("gemini", "brand"): gv.APIError("HTTP 500"),
            ("perplexity", "discovery"): "he_recommended_own_site", ("perplexity", "brand"): "he_brand_known"}
    r = light.run_light_check(CLASSERICA, keys=KEYS, ask=fake_ask(plan), lang="he")
    assert r["per_engine"]["gemini"] == {"label": "Gemini", "asked": 0, "mentioned_count": 0, "discovery_asked": 0,
                                         "recommended_count": 0, "cited_own_site": 0, "best_rank": None,
                                         "brand_known": None, "errors": 4}
    assert r["overall"]["mention_rate"] == 1.0
    assert sum(a["error"] for a in r["answers"]) == 4


def test_all_calls_failing_gives_no_data_and_frees_the_budget_slot(tmp_path):
    budget = light.Budget(tmp_path / "app.db", daily_limit=5, daily_usd=2)
    plan = {k: gv.EngineError("empty answer") for k in HE_PLAN}
    r = light.run_light_check(CLASSERICA, keys=KEYS, ask=fake_ask(plan), budget=budget, email="a@x.com")
    assert r["overall"]["verdict"] == "no_data" and r["overall"]["mention_rate"] is None
    assert r["insights"][0] == light.TEXT["he"]["verdict_no_data"]
    assert budget.would_allow("classerica.com", "a@x.com") == (None, None)     # can retry
    assert budget.usage()["checks"] == 1                                       # but it still counted


def test_only_engines_with_a_key_run():
    r = light.run_light_check(CLASSERICA, keys={"gemini": "", "perplexity": "k"}, ask=fake_ask(HE_PLAN), lang="he")
    assert r["engines_used"] == ["perplexity"] and list(r["per_engine"]) == ["perplexity"]
    assert r["cost_estimate_usd"] == light.estimate_check_cost(r["questions"], ["perplexity"])["typical"]


def test_keys_come_from_env_when_not_given(monkeypatch):
    monkeypatch.setenv("PERPLEXITY_API_KEY", "env-test-key")
    calls = []
    r = light.run_light_check(CLASSERICA, ask=fake_ask(HE_PLAN, calls), lang="he")
    assert r["demo"] is False and r["engines_used"] == ["perplexity"]
    assert {c["key"] for c in calls} == {"env-test-key"}
    assert "env-test-key" not in json.dumps(r, ensure_ascii=False)
