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
