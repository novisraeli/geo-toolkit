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
    required = [i for i in items if i["status"] != "optional"]
    assert items[:len(required)] == required                       # optional items last
    assert [i["rank_score"] for i in required] == sorted((i["rank_score"] for i in required), reverse=True)
    by_id = {i["id"]: i for i in items}
    assert "seo:structured_data" in by_id["geo:schema"]["related"] and "seo:structured_data" not in by_id
    assert "seo:thin_content" in by_id["geo:content"]["related"] and "seo:thin_content" not in by_id
    assert "seo:speed_lcp" not in by_id                            # speed checks become one item
    schema = by_id["geo:schema"]
    assert schema["snippet"]["type"] == "json-ld" and schema["snippet"]["dir"] == "ltr" and schema["where_to_put"]
    assert schema["evidence"] and ids[0].startswith("geo:")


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
    def item(iid, source, impact, effort, status="fail"):
        return {"id": iid, "source": source, "impact": impact, "effort": effort, "status": status, "related": []}
    out = I.rank([item("seo:a", "seo", "high", "easy"), item("ai_presence:b", "ai_presence", "high", "easy"),
                  item("geo:c", "geo", "high", "easy"), item("geo:opt", "geo", "high", "easy", "optional"),
                  item("geo:d", "geo", "medium", "easy"), item("geo:e", "geo", "high", "hard")])
    assert [i["id"] for i in out] == ["geo:c", "ai_presence:b", "seo:a", "geo:d", "geo:e", "geo:opt"]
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
