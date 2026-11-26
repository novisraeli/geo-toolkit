"""Offline tests for geo_ai_light.py. Run: .venv\\Scripts\\python.exe -m pytest -q tests/test_ai_light.py

No API keys, no network (see conftest.py). Answers come from a fake `ask` or from the
geo_visibility response fixtures run through the real parsers.
"""

import json
import threading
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
