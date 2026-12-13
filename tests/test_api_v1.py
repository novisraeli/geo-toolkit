"""Offline tests for the JSON API v1 (/api/v1): lifecycle, section statuses, insights (merge, ranking,
dedupe), languages, the example and OpenAPI files, CORS, the token gate, errors, rate limits, and the
default settings never spending money. The audit engine is faked with a real (offline) demo-site result."""

from __future__ import annotations

import copy
import json
import threading
import time
import types
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

warnings.filterwarnings("ignore", message=".*httpx.*")
from fastapi.testclient import TestClient  # noqa: E402

from web import insights as I  # noqa: E402
from web.app import create_app  # noqa: E402
from web.config import Settings, load_settings  # noqa: E402
from web.demo import DemoSession  # noqa: E402
from web.engine import Engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
EMAIL = "owner@example.co.il"
PLAN = {"status": "done", "demo": True, "summary": "Plan summary.", "quick_wins": ["Quick win."],
        "steps": [{"title": "Step one", "why": "Because.", "how": "Like this.", "effort": "easy"}],
        "model": None, "cost_usd": 0.0}


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    """A real audit result and demo AI result of the bundled bakery site (no network)."""
    engine = Engine(Settings(data_dir=tmp_path_factory.mktemp("real"), demo_site=True), plan_mod=None)
    with ThreadPoolExecutor(2) as pool:
        result = engine.run_audit("https://demo-bakery.co.il/", session=DemoSession(),
                                  pagespeed_session=DemoSession(), pool=pool)
    return {"result": result, "ai": engine.run_ai_check(result, email=EMAIL, lang="he")}


class FakeEngine:
    """web.engine.Engine's interface with canned results; records every call."""

    def __init__(self, real, *, ai=True, plan=True, plan_result=None, fail=False, gate=None, plan_gate=None):
        self.result, self.ai_result = real["result"], real["ai"]
        self.ai, self.plan, self.fail, self.gate, self.plan_gate = ai, plan, fail, gate, plan_gate
        self.plan_result = PLAN if plan_result is None else plan_result
        self.audit_calls, self.ai_calls, self.plan_calls = [], [], []

    def module(self, name):
        return None

    def capabilities(self):
        return {"geo": True, "seo": True, "pagespeed": False, "ai": self.ai}

    def plan_available(self):
        return self.plan

    def run_audit(self, url, *, session, pagespeed_session=None, progress=lambda *a: None, pool=None, **opts):
        self.audit_calls.append((url, opts))
        progress("fetch", "active")
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            raise RuntimeError("engine exploded")
        for step in ("fetch", "geo", "seo"):
            progress(step, "done")
        progress("speed", "skipped")
        out = copy.deepcopy(self.result)
        if opts.get("with_seo") is False:
            out["seo"] = {"available": False}
        return out

    def run_ai_check(self, result, *, email, lang, budget=None):
        self.ai_calls.append((email, lang, budget))
        return copy.deepcopy(self.ai_result)

    def run_ai_plan(self, analysis, *, lang, budget=None):
        self.plan_calls.append((analysis, lang, budget))
        if self.plan_gate is not None:
            self.plan_gate.wait(10)
        return copy.deepcopy(self.plan_result)


def make_client(tmp_path, engine, **kw):
    settings = Settings(**{"data_dir": tmp_path, "demo_site": True, "run_pagespeed": False, **kw})
    app = create_app(settings, engine=engine, session_factory=lambda deadline: DemoSession(deadline=deadline))
    return TestClient(app), app.state.ctx


def post(client, **body):
    return client.post("/api/v1/analyses", json={"url": "demo-bakery.co.il", **body})


def wait(client, analysis_id, timeout=10, lang=None):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        a = client.get(f"/api/v1/analyses/{analysis_id}", params={"lang": lang} if lang else None).json()
        if a["status"] in ("done", "error"):
            return a
        time.sleep(0.02)
    raise AssertionError("analysis didn't finish")


def statuses(a):
    return {k: (v["status"], v["reason"]) for k, v in a["sections"].items()}


# ------------------------------------------------------------------- lifecycle

def test_create_and_poll_lifecycle(tmp_path, real):
    gate = threading.Event()
    engine = FakeEngine(real, gate=gate)
    client, _ = make_client(tmp_path, engine)
    r = post(client)
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "queued" and body["lang"] == "he" and r.headers["Location"] == body["status_url"]
    assert body["status_url"] == f"/api/v1/analyses/{body['id']}"
    a = client.get(body["status_url"]).json()
    assert a["status"] in ("queued", "running") and a["insights"] == [] and a["business"] is None
    assert [p["id"] for p in a["progress"]] == ["fetch", "geo", "seo", "speed", "ai_presence", "ai_plan"]
    assert a["sections"]["geo"]["status"] == "pending" and a["sections"]["ai_plan"]["status"] == "pending"
    assert a["sections"]["ai_presence"]["status"] == "skipped"          # no email: known at once
    gate.set()
    a = wait(client, body["id"])
    assert a["status"] == "done" and a["error"] is None and a["url"] == "https://demo-bakery.co.il/"
    assert statuses(a) == {"geo": ("done", None), "seo": ("done", None), "ai_presence": ("skipped", "email_required"),
                           "ai_plan": ("done", None)}
    assert a["sections"]["ai_presence"]["message"] and a["scores"]["ai_presence"] is None
    assert a["scores"]["geo"] == real["result"]["geo"]["score"] and isinstance(a["scores"]["seo"], int)
    assert [i["priority"] for i in a["insights"]] == list(range(1, len(a["insights"]) + 1))
    assert a["business"]["name"] == "מאפיית השקד" and a["business"]["profile"] == "restaurant"
    assert a["sections"]["ai_plan"]["steps"][0]["title"] == "Step one" and a["meta"]["demo_flags"]["ai_plan"]
    assert a["created_at"].endswith("Z") and a["meta"]["api_version"] == "1.0.0"


def test_ai_presence_runs_with_email_and_keeps_the_email_private(tmp_path, real):
    engine = FakeEngine(real)
    client, ctx = make_client(tmp_path, engine)
    aid = post(client, email=EMAIL, consent=True).json()["id"]
    a = wait(client, aid)
    assert statuses(a)["ai_presence"] == ("done", None)
    ai = a["sections"]["ai_presence"]
    assert ai["demo"] is True and ai["engines"] and ai["verdict"] == a["scores"]["ai_presence"]["verdict"]
    assert a["meta"]["demo_flags"]["ai_presence"] is True
    assert engine.ai_calls == [(EMAIL, "he", None)]
    assert [(lead["email"], lead["consent"]) for lead in ctx.store.leads("ai_check")] == [(EMAIL, 1)]
    assert EMAIL not in json.dumps(a, ensure_ascii=False)                   # never echoed back
    assert any(i["source"] == "ai_presence" and i["demo"] for i in a["insights"])
    analysis, lang, budget = engine.plan_calls[0]          # the plan saw the finished AI check
    assert lang == "he" and budget is None and "ai_plan" not in analysis["sections"]
    assert analysis["sections"]["ai_presence"]["status"] == "done" and analysis["insights"]


def test_include_profile_and_skipped_sections(tmp_path, real):
    engine = FakeEngine(real)
    client, _ = make_client(tmp_path, engine)
    aid = post(client, include=["geo"], profile="b2b", email=EMAIL).json()["id"]
    a = wait(client, aid)
    assert statuses(a) == {"geo": ("done", None), "seo": ("skipped", "not_requested"),
                           "ai_presence": ("skipped", "not_requested"), "ai_plan": ("skipped", "not_requested")}
    assert engine.audit_calls[0][1] == {"profile": "b2b", "with_seo": False}
    assert {i["source"] for i in a["insights"]} == {"geo"} and a["scores"]["seo"] is None
    assert a["meta"]["include"] == ["geo"] and a["meta"]["profile_requested"] == "b2b"
    assert engine.ai_calls == [] and engine.plan_calls == []
    aid = post(client, include=["seo", "ai_presence"]).json()["id"]
    a = wait(client, aid)
    assert statuses(a)["geo"] == ("skipped", "not_requested") and a["scores"]["geo"] is None
    assert {i["source"] for i in a["insights"]} == {"seo"}


@pytest.mark.parametrize("engine_kw, settings_kw, reason", [
    ({"plan": False}, {}, "not_available"),
    ({}, {"ai_plan_mode": "off"}, "disabled"),
])
def test_ai_plan_skipped_when_missing_or_off(tmp_path, real, engine_kw, settings_kw, reason):
    engine = FakeEngine(real, **engine_kw)
    client, _ = make_client(tmp_path, engine, **settings_kw)
    a = wait(client, post(client).json()["id"])
    assert a["sections"]["ai_plan"]["status"] == "skipped" and a["sections"]["ai_plan"]["reason"] == reason
    assert engine.plan_calls == [] and a["sections"]["ai_plan"]["message"]


def test_real_engine_without_the_plan_module_skips_the_plan(tmp_path):
    client, _ = make_client(tmp_path, Engine(Settings(data_dir=tmp_path, demo_site=True, run_pagespeed=False),
                                             plan_mod=None))
    a = wait(client, post(client).json()["id"])
    assert a["status"] == "done" and statuses(a)["ai_plan"] == ("skipped", "not_available")


def test_audit_failure_is_an_error_with_skipped_follow_ups(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real, fail=True))
    a = wait(client, post(client, email=EMAIL).json()["id"])
    assert a["status"] == "error" and a["error"]["code"] == "failed" and a["error"]["message"]
    assert statuses(a) == {"geo": ("error", "failed"), "seo": ("error", "failed"),
                           "ai_presence": ("skipped", "audit_failed"), "ai_plan": ("skipped", "audit_failed")}
    assert a["insights"] == [] and {p["state"] for p in a["progress"][:2]} == {"error"}


def test_a_stuck_follow_up_times_out(tmp_path, real):
    plan_gate = threading.Event()
    engine = FakeEngine(real, plan_gate=plan_gate)
    client, ctx = make_client(tmp_path, engine, ai_stage_timeout_s=60)
    aid = post(client).json()["id"]
    end = time.monotonic() + 5
    while not engine.plan_calls and time.monotonic() < end:
        time.sleep(0.02)
    a = client.get(f"/api/v1/analyses/{aid}").json()
    assert a["status"] == "running" and a["sections"]["ai_plan"]["status"] == "pending"
    real_clock = ctx.store.clock
    ctx.store.clock = lambda: real_clock() + 3600
    a = client.get(f"/api/v1/analyses/{aid}").json()
    assert a["status"] == "done" and statuses(a)["ai_plan"] == ("error", "timeout")
    plan_gate.set()                                       # a late answer doesn't overwrite the timeout
    time.sleep(0.2)
    assert statuses(client.get(f"/api/v1/analyses/{aid}").json())["ai_plan"] == ("error", "timeout")


def test_plan_module_reasons_are_kept_as_messages(tmp_path, real):
    out = {"status": "skipped", "demo": False, "summary": "", "steps": [], "quick_wins": [], "model": None,
           "cost_usd": 0.0, "reason": "We've reached today's limit for AI-written plans."}
    client, _ = make_client(tmp_path, FakeEngine(real, plan_result=out))
    a = wait(client, post(client).json()["id"])
    plan = a["sections"]["ai_plan"]
    assert (plan["status"], plan["reason"]) == ("skipped", "plan_skipped") and "today's limit" in plan["message"]


@pytest.mark.parametrize("status, code", [("skipped", "daily_usd"), ("skipped", "refused"), ("error", "network"),
                                          ("error", "invalid_output")])
def test_plan_module_reason_codes_become_the_section_reason(tmp_path, real, status, code):
    out = {"status": status, "demo": False, "summary": "", "steps": [], "quick_wins": [], "model": "claude-haiku-5-5",
           "cost_usd": 0.0, "reason": "A sentence for the owner.", "reason_code": code}
    client, _ = make_client(tmp_path, FakeEngine(real, plan_result=out))
    plan = wait(client, post(client).json()["id"])["sections"]["ai_plan"]
    assert (plan["status"], plan["reason"], plan["message"]) == (status, code, "A sentence for the owner.")


def test_speed_step_mirrors_the_pagespeed_section(tmp_path, real):
    """Live: with no PageSpeed key, `speed` said done while sections.seo.pagespeed said error / needs_key."""
    result = copy.deepcopy(real["result"])
    result["pagespeed"] = {"available": True, "data": {"status": "error", "error": "bad_key"}, "has_key": False}
    client, _ = make_client(tmp_path, FakeEngine({"result": result, "ai": real["ai"]}))
    a = wait(client, post(client).json()["id"], lang="en")
    steps = {p["id"]: (p["state"], p["reason"]) for p in a["progress"]}
    ps = a["sections"]["seo"]["pagespeed"]
    assert (ps["status"], ps["reason"]) == ("error", "needs_key") and steps["speed"] == ("error", "needs_key")
    assert steps["seo"] == ("done", None) and steps["fetch"] == ("done", None)
    assert steps["ai_presence"] == ("skipped", "email_required") and steps["ai_plan"] == ("done", None)
    result["pagespeed"] = {"available": False, "data": None, "has_key": False}       # RUN_PAGESPEED=0
    client, _ = make_client(tmp_path, FakeEngine({"result": result, "ai": real["ai"]}))
    a = wait(client, post(client, include=["geo", "seo"]).json()["id"])
    steps = {p["id"]: (p["state"], p["reason"]) for p in a["progress"]}
    assert steps["speed"] == ("skipped", "disabled") and steps["ai_plan"] == ("skipped", "not_requested")
    client, _ = make_client(tmp_path, FakeEngine({"result": result, "ai": real["ai"]}))
    a = wait(client, post(client, include=["geo"]).json()["id"])
    steps = {p["id"]: (p["state"], p["reason"]) for p in a["progress"]}
    assert steps["seo"] == steps["speed"] == ("skipped", "not_requested")


def test_engine_speed_step_is_not_done_without_data(tmp_path):
    from web import engine as E

    class Seo:
        def fetch_pagespeed(self, url, strategy="mobile", key=None, session=None):
            return {"status": "error", "error": "bad_key"}

        def seo_from_snapshot(self, snap, pagespeed=None, lang="he"):
            return {"score": 50, "checks": []}

    steps = []
    eng = Engine(Settings(data_dir=tmp_path, demo_site=True), seo_mod=Seo(), plan_mod=None)
    with ThreadPoolExecutor(2) as pool:
        eng.run_audit("https://demo-bakery.co.il/", session=DemoSession(), pool=pool,
                      progress=lambda s, st: steps.append((s, st)))
    assert ("speed", "skipped") in steps and ("speed", "done") not in steps and E


# -------------------------------------------------------------------- insights

def test_insights_merge_rank_and_dedupe(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real))
    a = wait(client, post(client, email=EMAIL).json()["id"], lang="en")
    items = a["insights"]
    ids = [i["id"] for i in items]
    assert len(ids) == len(set(ids)) and {i["source"] for i in items} == {"geo", "seo", "ai_presence"}
    for i in items:
        assert i["rank_score"] == round(I.IMPACT[i["impact"]] * I.EASE[i["effort"]] * I.SOURCE[i["source"]], 3)
        assert i["title"] and i["why"] and i["how"]
    real = [i for i in items if not i["demo"]]
    assert items[:len(real)] == real and all(i["source"] == "ai_presence" for i in items[len(real):])
    required = [i for i in real if i["status"] != "optional"]
    assert real[:len(required)] == required                        # then optional items
    assert [i["rank_score"] for i in required] == sorted((i["rank_score"] for i in required), reverse=True)
    by_id = {i["id"]: i for i in items}
    assert "seo:structured_data" in by_id["geo:schema"]["related"] and "seo:structured_data" not in by_id
    assert "seo:thin_content" in by_id["geo:content"]["related"] and "seo:thin_content" not in by_id
    assert "seo:speed_lcp" not in by_id                            # speed checks become one item
    schema = by_id["geo:schema"]
    assert schema["snippet"]["type"] == "json-ld" and schema["snippet"]["dir"] == "ltr" and schema["where_to_put"]
    assert schema["evidence"] and ids[0].startswith("geo:")


def test_engine_gives_the_seo_fix_texts_this_business_as_the_example(real):
    fixes = {c["id"]: c["fix"] for c in real["result"]["seo"]["by_lang"]["he"]["checks"]}
    assert "„מאפייה ברעננה | מאפיית השקד”" in fixes["title"] and "קלסר" not in " ".join(fixes.values())


def test_mixed_content_is_an_easy_insight_of_its_own():
    checks = [{"id": "mixed_content", "status": "warn", "weight": 1, "why": "w", "fix": "f",
               "detail": "Images or scripts loaded over insecure http:// on secure pages: 1"},
              {"id": "url_hygiene", "status": "pass", "weight": 1, "detail": "Page addresses look clean."}]
    (item,) = I.seo_items(checks, "en", None)
    assert (item["id"], item["title"], item["effort"]) == ("seo:mixed_content", "Load everything over https", "easy")
    assert I.seo_items(checks, "he", None)[0]["title"] == "לטעון הכול ב-https"


def test_dedupe_keeps_the_geo_item_with_the_higher_impact():
    geo = [{"id": "geo:meta", "source": "geo", "impact": "low", "effort": "easy", "status": "warn", "related": [],
            "_overlaps": I.OVERLAPS["meta"], "_order": 0}]
    seo = [{"id": "seo:title", "source": "seo", "impact": "high", "effort": "easy", "status": "fail",
            "related": [], "_order": 0},
           {"id": "seo:favicon", "source": "seo", "impact": "low", "effort": "easy", "status": "warn",
            "related": [], "_order": 0}]
    out = I.merge(geo, seo, [])
    assert [i["id"] for i in out] == ["geo:meta", "seo:favicon"]
    assert out[0]["impact"] == "high" and out[0]["related"] == ["seo:title"] and out[0]["priority"] == 1


def test_ranking_formula_and_tie_breaks():
    def item(iid, source, impact, effort, status="fail", demo=False):
        return {"id": iid, "source": source, "impact": impact, "effort": effort, "status": status, "related": [],
                "demo": demo}
    out = I.rank([item("seo:a", "seo", "high", "easy"), item("ai_presence:b", "ai_presence", "high", "easy"),
                  item("geo:c", "geo", "high", "easy"), item("geo:opt", "geo", "high", "easy", "optional"),
                  item("geo:d", "geo", "medium", "easy"), item("geo:e", "geo", "high", "hard"),
                  item("ai_presence:demo", "ai_presence", "high", "easy", demo=True)])
    assert [i["id"] for i in out] == ["geo:c", "ai_presence:b", "seo:a", "geo:d", "geo:e", "geo:opt",
                                      "ai_presence:demo"]               # sample data never outranks real fixes
    assert [i["rank_score"] for i in out[:5]] == [3.0, 2.7, 2.1, 2.0, 1.05]


def hebrew(s) -> bool:
    return any("א" <= ch <= "ת" for ch in str(s or ""))


def test_language_switching_and_fully_hebrew_texts(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real))
    aid = post(client, email=EMAIL).json()["id"]
    he = wait(client, aid)
    en = client.get(f"/api/v1/analyses/{aid}", params={"lang": "en"}).json()
    assert he["lang"] == "he" and en["lang"] == "en"
    assert [i["id"] for i in he["insights"]] == [i["id"] for i in en["insights"]]
    for i in he["insights"]:
        assert hebrew(i["title"]) and hebrew(i["why"]) and hebrew(i["how"]), i["id"]
        assert all(hebrew(s) for s in i["where_to_put"] or []), i["id"]
    for i in en["insights"]:
        assert not hebrew(i["title"]) and not hebrew(i["how"]), i["id"]
    for c in he["sections"]["geo"]["checks"] + he["sections"]["seo"]["checks"]:
        assert hebrew(c["title"]) and hebrew(c["status_label"]), c["id"]
    assert hebrew(he["business"]["profile_label"]) and hebrew(he["business"]["profile_reason"])
    assert hebrew(he["sections"]["ai_presence"]["verdict_text"]) and not hebrew(en["sections"]["ai_presence"]["verdict_text"])
    assert all(hebrew(p["label"]) for p in he["progress"]) and not any(hebrew(p["label"]) for p in en["progress"])
    assert all(hebrew(c["purpose"]) or c["bot"] == "PerplexityBot" for c in he["sections"]["geo"]["crawlers"])
    assert he["business"]["category"] == "מאפייה" and en["business"]["category"] == "bakery"


def test_unreadable_site_has_no_geo_score(tmp_path, real):
    """Live: firestorm.coop (Anubis bot wall) got GEO 50 and mtdunnplumbing.com (Cloudflare 403) 45."""
    result = copy.deepcopy(real["result"])
    result["geo"].update(score=None, problem={"kind": "challenge", "message": "Your homepage shows a bot-check page.",
                                              "message_he": "דף הבית שלכם מציג דף בדיקת בוטים."})
    client, _ = make_client(tmp_path, FakeEngine({"result": result, "ai": real["ai"]}))
    a = wait(client, post(client).json()["id"], lang="en")
    assert a["scores"]["geo"] is None and a["sections"]["geo"]["score"] is None
    assert a["sections"]["geo"]["problem"] == {"kind": "challenge", "message": "Your homepage shows a bot-check page."}


def test_unreadable_site_has_no_readable_text_insight(tmp_path, real):
    """Older stored results of a bot-walled site carry a 'content' fix ('Add readable text'): the API drops it."""
    import geo_fixes as F
    from web.engine import plain
    result = copy.deepcopy(real["result"])
    result["geo"].update(score=None, problem={"kind": "blocked", "message": "Your homepage: HTTP 403.",
                                              "message_he": "דף הבית שלכם: HTTP 403."})
    result["geo"]["fixes"] = [plain(F.make_fix("content", "content", 9, "fail")),
                              plain(F.make_fix("crawler_view", "crawler_view", 8, "fail"))]
    client, _ = make_client(tmp_path, FakeEngine({"result": result, "ai": real["ai"]}))
    a = wait(client, post(client).json()["id"], lang="en")
    ids = [i["id"] for i in a["insights"]]
    assert "geo:content" not in ids and ids[0] == "geo:crawler_view"


def test_placeholder_site_leads_with_publish_your_site(tmp_path, real):
    """Live: pacificcrestplumbing.com ('Launching Soon') got schema, hours and phone as its top 5."""
    import geo_fixes as F
    from web.engine import plain
    result = copy.deepcopy(real["result"])
    result["geo"]["problem"] = {"kind": "placeholder", "message": "Your homepage is a placeholder page.",
                                "message_he": "דף הבית שלכם הוא דף זמני."}
    result["geo"]["fixes"] = [plain(F.make_fix("crawlers", "crawlers", 12, "fail")),     # ranks higher on its own
                              plain(F.make_fix("publish_site", "content", 9, "fail"))]
    client, _ = make_client(tmp_path, FakeEngine({"result": result, "ai": real["ai"]}))
    aid = wait(client, post(client).json()["id"])["id"]
    for lang in ("en", "he"):
        items = client.get(f"/api/v1/analyses/{aid}", params={"lang": lang}).json()["insights"]
        assert [i["id"] for i in items] == ["geo:publish_site", "geo:crawlers"], lang   # no SEO advice on a placeholder
        assert items[0]["priority"] == 1 and items[0]["title"] == (
            "Publish your real website" if lang == "en" else "לפרסם את האתר האמיתי שלכם")
        assert not any((i["snippet"] or {}).get("type") == "json-ld" for i in items)


def test_city_follows_the_response_language(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real))
    aid = wait(client, post(client).json()["id"])["id"]
    he, en = (client.get(f"/api/v1/analyses/{aid}", params={"lang": x}).json()["business"] for x in ("he", "en"))
    assert (he["city"], en["city"]) == ("רעננה", "Ra'anana")
    result = copy.deepcopy(real["result"])                           # a town we can't transliterate stays as written
    result["business"].update(city="מושב בית זית", city_he="מושב בית זית", city_en="")
    client, _ = make_client(tmp_path, FakeEngine({"result": result, "ai": real["ai"]}))
    a = wait(client, post(client).json()["id"], lang="en")
    assert a["business"]["city"] == "מושב בית זית"


def test_english_ai_questions_use_the_english_city_name(tmp_path, real):
    engine = Engine(Settings(data_dir=tmp_path, demo_site=True), plan_mod=None)
    out = engine.run_ai_check(real["result"], email=EMAIL, lang="en")
    texts = " ".join(q["text"] for q in out["questions"])
    assert "Ra'anana" in texts and "רעננה" not in texts


def test_english_profile_reason_names_the_profile_not_its_id():
    """Live: flowriteplumbing.com said "Detected: home_service, from ..." in English (Hebrew used the label)."""
    from web.v1_text import profile_reason
    raw = "Detected: home_service, from schema type Plumber and the words “plumber” and “plumbing” on the site."
    assert profile_reason(raw, "en", "Home service (trades)", "detected") == (
        "Detected: Home service (trades), from schema type Plumber and the words “plumber” and “plumbing” on the site.")
    assert profile_reason("Detected: b2b.", "en", "B2B (manufacturer, wholesaler, importer)", "detected") == \
        "Detected: B2B (manufacturer, wholesaler, importer)."
    other = "No clear signs of one business type, so we used the general profile."
    assert profile_reason(other, "en", "General business", "detected") == other


def test_hebrew_where_to_put_covers_every_platform_step():
    import geo_fixes
    from web import where_he
    for plat, kinds in geo_fixes.WHERE.items():
        for kind, english in kinds.items():
            steps = where_he.where_steps(english, "he")
            assert steps and all(hebrew(s) for s in steps), (plat, kind)
            assert where_he.where_steps(english, "en") == where_he.split_steps(english)


def test_v1_text_tables_in_sync():
    import string
    from web.v1_text import SEO_ACTIONS, T
    assert set(T["he"]) == set(T["en"])
    for key in T["he"]:
        fields = [{f for _, f, _, _ in string.Formatter().parse(T[lang][key]) if f} for lang in ("he", "en")]
        assert fields[0] == fields[1], key
    assert all(e in I.EASE and hebrew(he) and en for e, he, en in SEO_ACTIONS.values())


# ------------------------------------------------------- example, OpenAPI, docs

@pytest.mark.parametrize("lang", ["he", "en"])
def test_example_endpoint_matches_the_docs_json(tmp_path, real, lang):
    from web.schemas import Analysis
    client, _ = make_client(tmp_path, FakeEngine(real))
    r = client.get("/api/v1/example", params={"lang": lang})
    saved = json.loads((DOCS / f"example-analysis.{lang}.json").read_text(encoding="utf-8"))
    assert r.status_code == 200 and r.json() == saved
    Analysis.model_validate(saved)
    assert saved["status"] == "done" and saved["lang"] == lang
    assert {s["status"] for s in saved["sections"].values()} == {"done"}
    assert all(saved["meta"]["demo_flags"].values())                   # every part is sample data, and says so
    assert client.get("/api/v1/example", params={"lang": "fr"}).status_code == 422


def test_openapi_json_in_docs_is_in_sync(tmp_path, real):
    """docs/openapi.json is generated by docs/build_docs.py: rerun it after changing the API."""
    client, _ = make_client(tmp_path, FakeEngine(real))
    live = client.get("/api/v1/openapi.json").json()
    assert json.loads((DOCS / "openapi.json").read_text(encoding="utf-8")) == live
    assert set(live["paths"]) == {"/api/v1/analyses", "/api/v1/analyses/{analysis_id}", "/api/v1/health",
                                  "/api/v1/example"}                   # the website's routes stay out
    assert "Insight" in live["components"]["schemas"]


def test_health_docs_page_and_docs_switch(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real))
    h = client.get("/api/v1/health").json()
    assert h["status"] == "ok" and h["ai_check_mode"] == "demo" and h["ai_plan_mode"] == "demo" and h["modules"]["ai_plan"]
    r = client.get("/api/v1/docs")
    assert r.status_code == 200 and "redoc" in r.text and "cdn.jsdelivr.net" in r.headers["Content-Security-Policy"]
    assert "unsafe-inline" not in client.get("/").headers["Content-Security-Policy"]     # website CSP unchanged
    assert client.get("/docs").status_code == 404
    client, _ = make_client(tmp_path / "off", FakeEngine(real), api_docs=False)
    for path in ("/api/v1/openapi.json", "/api/v1/docs"):
        r = client.get(path)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_website_reports_are_readable_through_v1(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real))
    job_id = client.post("/api/audit", json={"url": "demo-bakery.co.il", "lang": "en"}).json()["job_id"]
    a = wait(client, job_id)
    assert a["status"] == "done" and a["lang"] == "en" and a["insights"]
    assert statuses(a)["ai_presence"] == ("skipped", "not_requested") == statuses(a)["ai_plan"]


# ------------------------------------------------------------ CORS and the token

def test_cors_for_allowed_frontends_only(tmp_path, real, monkeypatch):
    client, _ = make_client(tmp_path, FakeEngine(real))
    pre = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,authorization"}
    r = client.options("/api/v1/analyses", headers={"Origin": "http://localhost:3000", **pre})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "authorization" in r.headers["access-control-allow-headers"].lower()
    r = client.options("/api/v1/analyses", headers={"Origin": "https://evil.example", **pre})
    assert r.status_code == 400 and "access-control-allow-origin" not in r.headers
    r = client.post("/api/v1/analyses", json={"url": "demo-bakery.co.il"}, headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 202 and r.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "Retry-After" in r.headers["access-control-expose-headers"]
    assert r.headers["Cross-Origin-Resource-Policy"] == "cross-origin"
    r = client.post("/api/v1/analyses", json={"url": "demo-bakery.co.il"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    r = client.get("/api/audit/doesnotexist123", headers={"Origin": "http://localhost:3000"})
    assert "access-control-allow-origin" not in r.headers                  # the website's API stays same-origin
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com/, https://www.example.com")
    assert load_settings().cors_origins == ("https://app.example.com", "https://www.example.com")
    monkeypatch.delenv("CORS_ORIGINS")
    assert load_settings().cors_origins == ("http://localhost:3000", "http://localhost:5173")


def test_api_token_gate_on_posts(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real), api_token="s3cret-token")
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret-token"}):
        r = client.post("/api/v1/analyses", json={"url": "demo-bakery.co.il"}, headers=headers)
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
        assert r.headers["WWW-Authenticate"] == "Bearer"
    r = client.post("/api/v1/analyses", json={"url": "demo-bakery.co.il"},
                    headers={"Authorization": "Bearer s3cret-token"})
    assert r.status_code == 202
    assert client.get(r.json()["status_url"]).status_code == 200          # polling needs only the id


# ---------------------------------------------------------- errors and limits

def error_of(r, status, code):
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"error"} and body["error"]["code"] == code and body["error"]["message"], body
    return body["error"]


def test_error_shapes_and_codes(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real))
    e = error_of(post(client, url="http://127.0.0.1/"), 400, "invalid_url")
    assert e["reason"] == "ip_literal" and hebrew(e["message"])
    e = error_of(post(client, url="ftp://example.com/", lang="en"), 400, "invalid_url")
    assert e["reason"] == "scheme" and not hebrew(e["message"])
    for body in ({"lang": "fr"}, {"include": ["everything"]}, {"include": []}, {"email": "not-an-email"},
                 {"profile": "spaceship"}, {"unknown_field": 1}, {"url": ""}):
        e = error_of(post(client, **body), 422, "validation_error")
        assert e["fields"] and e["fields"][0]["field"]
    error_of(client.post("/api/v1/analyses", json=["not", "an", "object"]), 422, "validation_error")
    error_of(client.post("/api/v1/analyses", content=b"{bad json", headers={"Content-Type": "application/json"}),
             422, "validation_error")
    error_of(client.post("/api/v1/analyses", content="url=x.com", headers={"Content-Type": "text/plain"}),
             415, "unsupported_media_type")
    big = json.dumps({"url": "demo-bakery.co.il", "pad": "x" * 20_000})
    error_of(client.post("/api/v1/analyses", content=big, headers={"Content-Type": "application/json"}),
             413, "payload_too_large")
    error_of(client.get("/api/v1/analyses/doesnotexist123"), 404, "analysis_not_found")
    e = error_of(client.get("/api/v1/analyses/bad id!", params={"lang": "en"}), 404, "analysis_not_found")
    assert not hebrew(e["message"])
    e = error_of(client.get("/api/v1/nothing-here"), 404, "not_found")
    assert "API" in e["message"] and "30" not in e["message"]      # not "analysis not found ... 30 days"
    e = error_of(client.get("/api/v1/nothing-here", params={"lang": "en"}), 404, "not_found")
    assert e["message"] == "There's no such address in the API."
    error_of(client.delete("/api/v1/analyses"), 405, "method_not_allowed")


def test_private_addresses_are_refused_before_any_job(tmp_path, real, monkeypatch):
    import socket
    from web import urlcheck
    monkeypatch.setattr(urlcheck, "_getaddrinfo",
                        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))])
    engine = FakeEngine(real)
    client, _ = make_client(tmp_path, engine, demo_site=False)
    assert error_of(post(client, url="intranet.example.com"), 400, "invalid_url")["reason"] == "private"
    assert engine.audit_calls == []


def test_rate_limit_with_retry_after(tmp_path, real):
    client, _ = make_client(tmp_path, FakeEngine(real), audits_per_ip_per_hour=2)
    assert post(client).status_code == 202 and post(client).status_code == 202
    r = post(client, lang="en")
    e = error_of(r, 429, "rate_limited")
    assert int(r.headers["Retry-After"]) == e["retry_after"] > 0 and "minutes" in e["message"]


def test_concurrency_cap_is_busy_with_retry_after(tmp_path, real):
    gate = threading.Event()
    client, _ = make_client(tmp_path, FakeEngine(real, gate=gate), max_active_per_ip=1)
    try:
        assert post(client).status_code == 202
        r = post(client)
        assert error_of(r, 429, "ip_busy")["retry_after"] == 30 and r.headers["Retry-After"] == "30"
    finally:
        gate.set()


def test_ai_check_rate_limit_skips_only_that_section(tmp_path, real):
    engine = FakeEngine(real)
    client, _ = make_client(tmp_path, engine, ai_checks_per_ip_per_day=1)
    first = wait(client, post(client, email=EMAIL).json()["id"])
    second = wait(client, post(client, email=EMAIL).json()["id"])
    assert statuses(first)["ai_presence"] == ("done", None)
    assert second["status"] == "done" and statuses(second)["ai_presence"] == ("skipped", "rate_limited")
    assert len(engine.ai_calls) == 1


# ------------------------------------------------------------------- money

def test_default_config_never_makes_paid_calls(tmp_path, monkeypatch):
    """Keys in the environment are ignored unless AI_CHECK_MODE=live / AI_PLAN_MODE=live are set."""
    for var in ("GEMINI_API_KEY", "PERPLEXITY_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "sk-fake-not-a-real-key")
    for var in ("AI_CHECK_MODE", "AI_PLAN_MODE", "API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GEO_WEB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_SITE", "1")
    monkeypatch.setenv("RUN_PAGESPEED", "0")
    s = load_settings()
    assert (s.ai_mode, s.ai_keys, s.ai_live) == ("demo", {}, False)
    assert (s.ai_plan_mode, s.ai_plan_key, s.ai_plan_live) == ("demo", "", False)

    import geo_ai_light
    import geo_visibility
    seen = {}
    real_check = geo_ai_light.run_light_check

    def check_spy(business, **kw):
        seen["check"] = kw
        return real_check(business, **kw)

    def no_paid_calls(*a, **k):
        raise AssertionError("a paid API call was attempted")

    monkeypatch.setattr(geo_ai_light, "run_light_check", check_spy)
    monkeypatch.setattr(geo_visibility, "live_ask", no_paid_calls)
    plan_mod = types.SimpleNamespace(generate_plan=lambda analysis, **kw: seen.setdefault("plan", kw) and PLAN)
    with TestClient(create_app(s, engine=Engine(s, plan_mod=plan_mod))) as client:
        a = wait(client, post(client, email=EMAIL).json()["id"])
    assert a["status"] == "done" and {v["status"] for v in a["sections"].values()} == {"done"}
    assert seen["check"]["keys"] == {} and seen["check"]["demo"] is True and seen["check"]["budget"] is None
    assert seen["plan"] == {"lang": "he", "mode": "demo", "key": None, "budget": None}
    assert a["sections"]["ai_presence"]["demo"] is True and a["meta"]["demo_flags"]["ai_presence"] is True


def test_live_plan_gets_the_key_only_in_live_mode(tmp_path, monkeypatch):
    calls = []
    plan_mod = types.SimpleNamespace(generate_plan=lambda analysis, **kw: calls.append(kw) or PLAN)
    live = Engine(Settings(data_dir=tmp_path, ai_plan_mode="live", ai_plan_key="sk-test"), plan_mod=plan_mod)
    demo = Engine(Settings(data_dir=tmp_path, ai_plan_mode="demo", ai_plan_key="sk-test"), plan_mod=plan_mod)
    live.run_ai_plan({}, lang="en", budget="B")
    demo.run_ai_plan({}, lang="en", budget="B")
    assert calls == [{"lang": "en", "mode": "live", "key": "sk-test", "budget": "B"},
                     {"lang": "en", "mode": "demo", "key": None, "budget": None}]
    monkeypatch.setenv("AI_PLAN_MODE", "live")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-live")
    assert load_settings().ai_plan_live is True
    monkeypatch.setenv("AI_PLAN_MODE", "nonsense")
    assert (load_settings().ai_plan_mode, load_settings().ai_plan_key) == ("demo", "")
