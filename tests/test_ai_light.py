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


def never_called(job):
    raise AssertionError("a paid ask was made")


# ------------------------------------------------------------------------ demo

@pytest.mark.parametrize("kwargs", [{}, {"keys": {}}, {"keys": KEYS, "demo": True}])
def test_demo_without_keys_or_when_asked(kwargs, tmp_path, offline):
    budget = light.Budget(tmp_path / "app.db", daily_limit=1, daily_usd=0.01)
    r = light.run_light_check(CLASSERICA, ask=never_called, budget=budget, email="a@x.com", lang="he", **kwargs)
    assert r["ok"] and r["demo"] is True and r["cost_estimate_usd"] == 0
    assert r["engines_used"] == ["gemini", "perplexity"] and len(r["answers"]) == 8
    assert r["competitors_named"] and r["sources"] and 2 <= len(r["insights"]) <= 4
    assert all(hebrew(a["excerpt"]) for a in r["answers"])
    assert budget.usage()["checks"] == 0          # demo runs don't count
    assert offline == []                          # and nothing touched the network


def test_demo_is_deterministic_and_english_for_english_sites():
    a = light.run_light_check(SALON, demo=True, lang="en")
    b = light.run_light_check(SALON, demo=True, lang="en")
    assert a == b and not any(hebrew(i) for i in a["insights"])


# ------------------------------------------------------------- budget in a check

def test_check_is_refused_when_a_cap_is_hit(tmp_path):
    budget = light.Budget(tmp_path / "app.db", daily_limit=10, daily_usd=2)
    calls = []
    first = light.run_light_check(CLASSERICA, keys=KEYS, ask=fake_ask(HE_PLAN, calls), budget=budget, email="a@x.com")
    assert first["ok"] and len(calls) == 8
    again = light.run_light_check(dict(CLASSERICA, domain="https://www.classerica.com/he"), keys=KEYS,
                                  ask=never_called, budget=budget, email="b@x.com", lang="he")
    assert again == {"ok": False, "refused": "domain_recent", "retry_after_s": 24 * 3600, "demo": False,
                     "reason": "האתר הזה כבר נבדק ב-24 השעות האחרונות. אפשר לבדוק אותו שוב בעוד כ-24 שעות."}
    other = light.run_light_check(SALON, keys=KEYS, ask=never_called, budget=budget, email="A@x.com", lang="en")
    assert other["refused"] == "email_recent" and other["reason"].endswith("in about 24 hours.")
    assert budget.usage()["usd"] == first["cost_estimate_usd"]


def test_dollar_cap_uses_the_check_estimate(tmp_path):
    one = light.estimate_check_cost(light.build_light_questions(CLASSERICA, "he"), light.DEFAULT_ENGINES)["typical"]
    budget = light.Budget(tmp_path / "app.db", daily_limit=10, daily_usd=one * 1.5)
    assert light.run_light_check(CLASSERICA, keys=KEYS, ask=fake_ask(HE_PLAN), budget=budget, email="a@x.com")["ok"]
    r = light.run_light_check(SALON, keys=KEYS, ask=never_called, budget=budget, email="b@x.com", lang="en")
    assert r["refused"] == "daily_usd" and "limit of free AI checks" in r["reason"]


def test_paid_check_with_budget_needs_an_email(tmp_path):
    budget = light.Budget(tmp_path / "app.db")
    r = light.run_light_check(CLASSERICA, keys=KEYS, ask=never_called, budget=budget)
    assert r["refused"] == "email_required" and hebrew(r["reason"])
    r = light.run_light_check(dict(CLASSERICA, email="owner@classerica.com"), keys=KEYS, ask=fake_ask(HE_PLAN),
                              budget=budget)
    assert r["ok"]


def test_concurrent_checks_for_one_site_run_once(tmp_path):
    """The website runs checks in a thread pool: a double-submitted form must not pay twice."""
    budget = light.Budget(tmp_path / "app.db")
    calls, results = [], []
    start = threading.Barrier(6)

    def go(i):
        start.wait()
        results.append(light.run_light_check(CLASSERICA, keys=KEYS, ask=fake_ask(HE_PLAN, calls), budget=budget,
                                             email=f"u{i}@x.com"))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r["ok"] for r in results) == 1 and len(calls) == 8
    assert {r["refused"] for r in results if not r["ok"]} == {"domain_recent"}


# ------------------------------------------------------------- engines and caps

def test_default_engines_are_the_two_cheapest():
    assert set(light.DEFAULT_ENGINES) == set(light.cheapest_engines(2))
    est = light.estimate_check_cost([{"text": "q"}] * 4, light.DEFAULT_ENGINES)
    assert est["typical"] == round(4 * (light.per_answer_cost("gemini") + light.per_answer_cost("perplexity")), 4)
    assert est["typical"] < est["high"] < 0.5


@pytest.mark.parametrize("engines", [(), ("gemini", "perplexity", "openai"), ("bard",)])
def test_engine_choice_is_validated(engines):
    with pytest.raises(ValueError, match="engines"):
        light.run_light_check(CLASSERICA, engines=engines, keys=KEYS, ask=never_called)


def test_other_engines_can_be_chosen():
    plan = {("openai", k): v for (_, k), v in HE_PLAN.items() if _ == "perplexity"}
    r = light.run_light_check(CLASSERICA, engines=["openai"], keys={"openai": "k"}, ask=fake_ask(plan))
    assert r["engines_used"] == ["openai"] and r["per_engine"]["openai"]["label"] == "ChatGPT"


def test_questions_are_capped_at_four():
    many = [{"type": "discovery", "text": f"q{i}?"} for i in range(9)]
    calls = []
    r = light.run_light_check(CLASSERICA, keys={"gemini": "k"}, engines=["gemini"], questions=many,
                              ask=lambda job: calls.append(job) or {"text": "x", "citations": []})
    assert len(r["questions"]) == 4 and len(calls) == 4


def test_nothing_to_ask_about_is_an_error():
    with pytest.raises(ValueError, match="name"):
        light.run_light_check({}, demo=True)


# --------------------------------------------------------------------- wording

def test_refusal_text_in_both_languages():
    assert light._refusal("daily_limit", "he", 3600)["reason"] == "הגענו למכסת הבדיקות החינמיות להיום. נסו שוב בעוד כשעה."
    assert light._refusal("daily_limit", "he", 7200)["reason"].endswith("בעוד כשעתיים.")
    assert light._refusal("daily_usd", "en", 5 * 3600)["reason"] == \
        "We've reached today's limit of free AI checks. Please try again in about 5 hours."
    for code in ("daily_limit", "daily_usd", "domain_recent", "email_recent", "email_required", "domain_required"):
        assert hebrew(light._refusal(code, "he", 60)["reason"])
        assert not hebrew(light._refusal(code, "en", 60)["reason"])


def test_every_text_key_exists_in_both_languages():
    assert light.TEXT["he"].keys() == light.TEXT["en"].keys()
    for key, value in light.TEXT["he"].items():
        assert type(value) is type(light.TEXT["en"][key])


def test_insight_wording_agrees_with_one_or_several_engines():
    assert light.text("he", "ins_brand_unknown", ["Gemini"]) == "Gemini לא הכיר את העסק שלכם כששאלנו עליו בשמו."
    assert light.text("he", "ins_brand_unknown", ["Gemini", "Perplexity"]) == \
        "עוזרי ה-AI לא הכירו את העסק שלכם כששאלנו עליו בשמו."
    assert light.text("en", "ins_sources", ["Gemini", "Perplexity"], sites="zap.co.il").startswith(
        "AI assistants relied on these sites: zap.co.il.")
    assert light._count_text(1, "he") == "עסק אחר" and light._count_text(1, "en") == "another business"


def test_visible_business_gets_praise_and_recheck_hint():
    plan = {("gemini", "discovery"): "he_recommended_own_site", ("gemini", "brand"): "he_brand_known"}
    r = light.run_light_check(CLASSERICA, engines=["gemini"], keys={"gemini": "k"}, ask=fake_ask(plan), lang="he")
    assert r["overall"]["verdict"] == "visible"
    assert r["insights"][0].startswith("הופעתם ב-3 מתוך 3 תשובות")
    assert r["overall"]["verdict_text"] == "עוזרי ה-AI המליצו עליכם ברוב שאלות הבדיקה."
    assert "האתר שלכם צוטט כמקור ב-4 מתוך 4 תשובות. זה סימן טוב." in r["insights"]


def test_no_category_verdict():
    plan = {("gemini", "brand"): "en_brand_unknown"}
    r = light.run_light_check({"name": "Bloom Hair Studio", "domain": "bloomhair.com"}, engines=["gemini"],
                              keys={"gemini": "k"}, ask=fake_ask(plan), lang="en")
    assert r["overall"]["verdict"] == "no_category" and r["overall"]["basis"] == "all"
    assert {q["type"] for q in r["questions"]} == {"brand"}


# --------------------------------------------------------------- name extraction

@pytest.mark.parametrize("answer, names", [
    ("1. **OfficePro** - big\n2. Paper & Co: cheap\n   - sub item\n3. Metro (Haifa)", ["OfficePro", "Paper & Co", "Metro"]),
    ("| # | Name | Notes |\n|---|---|---|\n| 1 | Velvet Chair | color |\n| 2 | **Shear Joy** | cuts |",
     ["Velvet Chair", "Shear Joy"]),
    ("Try OfficePro or Paper & Co.", []),
    ("- [Velvet Chair](https://velvet.com) - good\n\nSources:\n- yelp.com\n- google.com", ["Velvet Chair"]),
    ("- Is it worth it? Probably.\n- This is a very long sentence that is clearly not a business name at all", []),
])
def test_simple_names(answer, names):
    assert light.simple_names(answer) == names


# ------------------------------------------------------------------- demo data

AUDITED = dict(CLASSERICA, category="", category_he="יצרן קלסרים וציוד משרדי", city="קיבוץ עין השלושה",
               products_he=["קלסרים", "ציוד משרדי"], products_en=["binder", "office supplies"])


@pytest.mark.parametrize("lang", ["he", "en"])
def test_demo_for_a_business_with_a_category_asks_for_recommendations(lang):
    r = light.run_light_check(AUDITED, demo=True, lang=lang)
    assert [q["type"] for q in r["questions"]] == ["discovery"] * 3 + ["brand"]
    assert r["overall"]["verdict"] == "sometimes" and r["overall"]["basis"] == "discovery"
    for engine in r["engines_used"]:                         # named in 1 of 3 recommendation answers
        p = r["per_engine"][engine]
        assert (p["discovery_asked"], p["recommended_count"], p["brand_known"]) == (3, 1, True)
    names = [c["name"] for c in r["competitors_named"]]
    assert names and all(("קלסרים" if lang == "he" else "Binder") in n for n in names)
    assert all(hebrew(a["excerpt"]) == (lang == "he") for a in r["answers"])     # Classerica in English
    assert all(s["domain"].endswith((".co.il", ".com")) for s in r["sources"])


def test_b2b_is_asked_about_by_country_not_city():
    qs = [q["text"] for q in light.build_light_questions(AUDITED, "he")]
    assert "בישראל" in qs[0] and "עין השלושה" not in " ".join(qs)
    local = light.build_light_questions(dict(AUDITED, profile="local_shop"), "he")
    assert "בקיבוץ עין השלושה" in local[0]["text"]


def test_demo_names_fall_back_to_a_generic_word():
    assert light.demo_names({"category": "hair salon"}, "en")[0] == "Hair Salon Plus"
    assert light.demo_names({"category": "יצרן קלסרים וציוד משרדי"}, "he")[0] == "שירותים פלוס"


def test_result_carries_its_words_in_both_languages():
    r = light.run_light_check(AUDITED, demo=True, lang="he")
    assert r["by_lang"]["he"] == {"verdict_text": r["overall"]["verdict_text"], "insights": r["insights"]}
    en = r["by_lang"]["en"]
    assert en["verdict_text"] == light.TEXT["en"]["verdict_sometimes"]
    assert en["insights"] and all(i.split(":")[0].isascii() for i in en["insights"])   # names may stay Hebrew
    assert light.localize({"refused": "daily_limit", "retry_after_s": 3600}, "en")["reason"].endswith("about 1 hour.")


def test_light_check_uses_geo_visibility_helpers_and_prints_nothing(capsys):
    assert light.per_answer_cost is gv.per_answer_cost and light.simple_names is gv.simple_names
    light.run_light_check(AUDITED, demo=True, lang="he")
    assert capsys.readouterr().out == ""
