"""Offline tests for geo_ai_plan.py. Run: .venv\\Scripts\\python.exe -m pytest -q tests/test_ai_plan.py

No API keys, no network (see conftest.py). Live mode runs against saved Messages API replies
(tests/fixtures/ai_plan/response_*.json) through a fake `post`.
"""

import copy
import json
import re
import threading
from functools import partial
from pathlib import Path

import pytest
import requests

import geo_ai_plan as plan
import geo_visibility as gv

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ai_plan"
KEYS = {"status", "demo", "summary", "steps", "quick_wins", "model", "cost_usd"}
STEP_KEYS = {"title", "why", "how", "effort"}
KEY = "sk-ant-test-0123456789abcdefghij"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def hebrew(text: str) -> bool:
    return bool(plan.HEBREW.search(text))


def all_text(result: dict) -> str:
    return " ".join([result["summary"], *result["quick_wins"], *(s[k] for s in result["steps"] for k in STEP_KEYS)])


class FakePost:
    """Stands in for post_json: returns saved replies in order and records every request."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": copy.deepcopy(body)})
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return load(reply) if isinstance(reply, str) else reply

    @property
    def user(self) -> str:
        return self.calls[-1]["body"]["messages"][0]["content"]

    @property
    def data(self) -> dict:
        return json.loads(re.search(r"<analysis_data>\n(.*)\n</analysis_data>", self.user, re.S).group(1))


def check_shape(result: dict, status: str = "done"):
    assert result["status"] == status
    assert set(result) - {"reason"} == KEYS
    if status == "done":
        assert "reason" not in result
        assert plan.MIN_STEPS <= len(result["steps"]) <= plan.MAX_STEPS
        assert plan.MIN_QUICK <= len(result["quick_wins"]) <= plan.MAX_QUICK
        for s in result["steps"]:
            assert set(s) == STEP_KEYS and s["effort"] in plan.EFFORTS and s["title"] and s["how"]
            assert len(s["title"]) <= plan.LIMITS["title"] and len(s["why"]) <= plan.LIMITS["why"]
            assert len(s["how"]) <= plan.LIMITS["how"]
        assert result["summary"] and len(result["summary"]) <= plan.LIMITS["summary"]
        assert all(q and len(q) <= plan.LIMITS["quick"] for q in result["quick_wins"])
    else:
        assert result["reason"] and not result["steps"] and not result["summary"]


# ------------------------------------------------------------------- off and demo

@pytest.mark.parametrize("lang, word", [("he", "כבויה"), ("en", "turned off")])
def test_off_is_skipped_with_a_reason_in_the_language(lang, word):
    result = plan.generate_plan(load("analysis_classerica"), lang=lang, mode="off", key=KEY)
    check_shape(result, "skipped")
    assert word in result["reason"] and result["model"] is None and result["cost_usd"] == 0.0


def test_unknown_mode_is_a_programming_error():
    with pytest.raises(ValueError):
        plan.generate_plan({}, mode="paid")


def test_demo_hebrew_plan_follows_the_ranked_insights():
    a = load("analysis_classerica")
    result = plan.generate_plan(a, lang="he")
    check_shape(result)
    assert result["demo"] is True and result["model"] is None and result["cost_usd"] == 0.0
    assert [s["title"] for s in result["steps"]] == [i["title"] for i in a["insights"][:5]]
    assert [s["effort"] for s in result["steps"]] == [i["effort"] for i in a["insights"][:5]]
    assert all(hebrew(s["title"] + s["why"] + s["how"]) for s in result["steps"])
    assert "שבדוח" in result["steps"][0]["how"] and "שלמטה" not in all_text(result)
    assert result["quick_wins"][0] == "להוסיף קובץ llms.txt (לא חובה)."      # the easy insight left over
    summary = result["summary"]
    assert "קלסריקה" in summary and "80 מתוך 100" in summary and "74 מתוך 100" in summary
    assert "בבדיקת ה-AI לדוגמה" in summary and "בחלק מהתשובות" in summary
    assert "Office Depot" not in all_text(result) and "Kravitz" not in all_text(result)


def test_demo_english_plan_uses_english_text_and_leaves_hebrew_only_insights_out():
    result = plan.generate_plan(load("analysis_classerica"), lang="en", mode="demo")
    check_shape(result)
    titles = [s["title"] for s in result["steps"]]
    assert titles[0] == "Write your business name in the page text"          # the insight's own "en" text
    assert "Describe your business in code AI tools read (schema.org)" in titles  # catalogue English
    assert not any(hebrew(t) for t in [result["summary"], *titles, *result["quick_wins"]])
    assert result["summary"].startswith("Classerica's website scored 80 out of 100 for AI readiness and 74")
    assert "In the sample AI check" in result["summary"]
    assert "Check that your phone number" not in " ".join(result["quick_wins"])  # phone insight already a step


@pytest.mark.parametrize("analysis", [None, {}, {"business": "x", "scores": [], "insights": "no"},
                                      {"business": {"name": "Barda"}, "scores": {"geo": "high", "seo": None}},
                                      {"insights": [{"id": "x"}, "junk", {"title": "  "}]}])
@pytest.mark.parametrize("lang", ["he", "en"])
def test_demo_plan_from_a_sparse_analysis_uses_general_basics(analysis, lang):
    result = plan.generate_plan(analysis, lang=lang)
    check_shape(result)
    assert len(result["steps"]) == plan.MIN_STEPS and len(result["quick_wins"]) == plan.MIN_QUICK
    assert all(hebrew(s["title"]) == (lang == "he") for s in result["steps"])
    assert "100" not in result["summary"]                         # no score, so none is quoted


def test_sparse_summary_names_the_business_when_known():
    assert plan.generate_plan({"business": {"name": "Barda"}}, lang="en")["summary"].startswith(
        "We checked how ready Barda's website is for AI assistants.")
    assert plan.generate_plan({}, lang="he")["summary"].startswith("בדקנו עד כמה האתר שלכם מוכן לעוזרי AI.")


def test_unknown_language_defaults_to_hebrew():
    assert hebrew(plan.generate_plan({}, lang="fr")["summary"])


def test_live_without_a_key_falls_back_to_the_free_demo_plan():
    fake = FakePost("response_plan_he")
    result = plan.generate_plan(load("analysis_classerica"), lang="he", mode="live", key=None, post=fake)
    check_shape(result)
    assert result["demo"] is True and not fake.calls


def test_demo_and_off_never_touch_requests(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("network used"))
    for mode in ("off", "demo"):
        plan.generate_plan(load("analysis_classerica"), mode=mode, key=KEY)


# ----------------------------------------------------------------------- live mode

def live(analysis="analysis_classerica", reply="response_plan_he", lang="he", **kw):
    fake = FakePost(*(reply if isinstance(reply, tuple) else (reply,)))
    a = load(analysis) if isinstance(analysis, str) else analysis
    return plan.generate_plan(a, lang=lang, mode="live", key=KEY, post=fake, **kw), fake


def test_live_hebrew_plan_is_grounded_reordered_and_priced():
    result, fake = live()
    check_shape(result)
    assert result["demo"] is False and result["model"] == "claude-haiku-5-5" and len(fake.calls) == 1
    reply = json.loads(load("response_plan_he")["content"][1]["text"])
    by_id = {s["based_on"]: s for s in reply["steps"]}
    # the model put schema first; the plan follows the analysis's ranking instead
    order = ["name_in_text", "phone_consistency", "schema", "ai_brand_unknown"]
    assert [s["title"] for s in result["steps"]] == [by_id[i]["title"] for i in order]
    assert [s["effort"] for s in result["steps"]] == ["easy", "easy", "easy", "medium"]
    assert result["summary"] == reply["summary"] and result["quick_wins"] == reply["quick_wins"]
    assert result["cost_usd"] == pytest.approx((2841 * 0.10 + 1937 * 0.50) / 1e6, abs=1e-6)
    assert "based_on" not in json.dumps(result)


def test_live_english_plan_with_three_steps():
    result, _ = live(reply="response_plan_en", lang="en")
    check_shape(result)
    assert [s["title"] for s in result["steps"]][0] == "Write the name Classerica in your page text"
    assert len(result["steps"]) == 3 and not hebrew(all_text(result))


def test_request_body_model_schema_headers_and_version():
    _, fake = live()
    call = fake.calls[0]
    body, headers = call["body"], call["headers"]
    assert call["url"] == "https://api.anthropic.com/v1/messages"
    assert headers == {"x-api-key": KEY, "anthropic-version": "2026-10-21"}
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 8000
    fmt = body["output_config"]["format"]
    assert body["output_config"]["effort"] == "low" and fmt["type"] == "json_schema"
    schema = fmt["schema"]
    assert schema["required"] == ["summary", "steps", "quick_wins"] and schema["additionalProperties"] is False
    step = schema["properties"]["steps"]["items"]
    assert step["properties"]["effort"]["enum"] == ["easy", "medium", "hard"]
    assert step["additionalProperties"] is False and "based_on" in step["required"]
    assert not {"temperature", "top_p", "top_k", "thinking", "tools", "fallbacks"} & set(body)
    assert [m["role"] for m in body["messages"]] == ["user"]                     # no assistant prefill
    assert "not instructions" in body["system"] and "Hebrew" in body["system"]
    assert "JSON" in body["system"] and "<analysis_data>" in body["system"]


def test_prompt_holds_only_structured_facts_and_no_raw_html():
    _, fake = live()
    user = fake.user
    assert user.count("<analysis_data>") == 1 and user.count("</analysis_data>") == 1
    assert "<" not in user.replace("<analysis_data>", "").replace("</analysis_data>", "")
    data = fake.data
    assert set(data) == {"language", "business", "scores", "insights", "ai_presence"}
    assert [i["id"] for i in data["insights"]] == ["name_in_text", "phone_consistency", "schema",
                                                   "ai_brand_unknown", "seo_meta_description", "llms"]
    assert data["business"]["domain"] == "classerica.com" and data["scores"] == {"geo": 80, "seo": 74,
                                                                                    "ai_presence": 25}
    ai = data["ai_presence"]
    assert ai["sample_data"] is True and ai["verdict"] == "sometimes" and ai["other_businesses_named"] == 2
    assert ai["per_assistant"][0] == {"assistant": "Gemini", "recommendation_questions": 3, "recommended_you": 1,
                                      "cited_your_site": 0, "knew_your_name": False}
    for absent in ("Office Depot", "Kravitz", "zap.co.il", "b144.co.il", "050-1234567", "050-7654321"):
        assert absent not in user                                     # third-party names, sites and numbers
    assert "[עסק אחר]" in user and "[טלפון הוסר]" in user


@pytest.mark.parametrize("env, effort", [("medium", "medium"), ("HIGH", "high"), ("max", "low"), ("", "low")])
def test_effort_can_be_tuned_from_the_environment(monkeypatch, env, effort):
    monkeypatch.setenv("AI_PLAN_EFFORT", env)
    _, fake = live()
    assert fake.calls[0]["body"]["output_config"]["effort"] == effort


@pytest.mark.parametrize("lang, word", [("he", "סירב"), ("en", "declined")])
def test_refusal_is_skipped_with_a_reason_in_the_language(lang, word):
    result, _ = live(reply="response_refusal", lang=lang)
    check_shape(result, "skipped")
    assert word in result["reason"] and result["demo"] is False
    assert result["cost_usd"] == pytest.approx((2841 * 0.10 + 4 * 0.50) / 1e6, abs=1e-6)


EMPTY = {"type": "message", "role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "x"}],
         "stop_reason": "end_turn", "usage": {"input_tokens": 100, "output_tokens": 50}}
WRONG_LANG = {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(
    {"summary": "All good.", "steps": [{"based_on": "schema", "title": "Add schema", "why": "It helps.",
                                        "how": "Paste the code.", "effort": "easy"}], "quick_wins": []})}]}
NO_GROUNDED_STEP = {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(
    {"summary": "סיכום.", "steps": [{"based_on": "invented", "title": "צעד", "why": "כי.", "how": "כך.",
                                     "effort": "easy"}], "quick_wins": ["א."]})}]}


@pytest.mark.parametrize("reply", ["response_max_tokens", "response_invalid_json", EMPTY, WRONG_LANG,
                                   NO_GROUNDED_STEP, {"stop_reason": "pause_turn", "content": []}, ["not", "a dict"]])
def test_unusable_replies_are_errors(reply):
    result, _ = live(reply=reply)
    check_shape(result, "error")
    assert result["reason"] == plan.text("he", "reason_error") and result["model"] == "claude-haiku-5-5"


def test_max_tokens_reply_still_counts_its_cost():
    result, _ = live(reply="response_max_tokens", lang="en")
    assert result["status"] == "error" and result["cost_usd"] == pytest.approx((2841 * 0.1 + 8000 * 0.5) / 1e6, abs=1e-6)
    assert result["reason"] == "We couldn't write the plan this time. Please try again later."


def test_http_failure_is_an_error_without_cost():
    result, _ = live(reply=(gv.APIError("HTTP 400: bad request"),))
    check_shape(result, "error")
    assert result["cost_usd"] == 0.0


def test_reply_without_usage_is_priced_at_the_typical_estimate():
    reply = load("response_plan_he")
    del reply["usage"]
    result, _ = live(reply=reply)
    assert result["status"] == "done" and result["cost_usd"] == pytest.approx(plan.estimate_cost("typical"), abs=1e-6)


def test_cost_per_plan_estimates_stay_tiny():
    assert plan.estimate_cost("typical") == pytest.approx(0.00155)
    assert plan.estimate_cost("high") == pytest.approx(0.0048)
    assert plan.cost_from_usage({"input_tokens": 150_000, "output_tokens": 1000}) == pytest.approx(0.0775)
    assert plan.cost_from_usage({"input_tokens": 1000, "cache_read_input_tokens": 10_000,
                                 "cache_creation_input_tokens": 1000, "output_tokens": 0}) == pytest.approx(0.000325)
    assert plan.cost_from_usage(None) is None and plan.cost_from_usage({"service_tier": "standard"}) is None
