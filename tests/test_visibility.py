"""Offline tests for geo_visibility.py. Run: .venv\\Scripts\\python.exe -m pytest -q tests/test_visibility.py

Response fixtures under tests/fixtures/visibility/ follow the shapes in each provider's official docs.
Replace or extend them with real responses saved by a live run with --save-raw DIR.
"""

import copy
import datetime as dt
import io
import json
import sys
import threading
import time
from pathlib import Path

import pytest
import requests
from requests.structures import CaseInsensitiveDict

import geo_visibility as gv

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "classerica.json"


@pytest.fixture
def cfg():
    return gv.load_config(str(CONFIG))


@pytest.fixture
def biz(cfg):
    return cfg["business"]


@pytest.fixture
def pats(biz):
    return gv.name_patterns(biz)


class FakePost:
    """Stands in for post_json: returns the given responses in order and records each request body."""

    def __init__(self, *responses):
        self.responses = [copy.deepcopy(r) for r in responses]
        self.calls = []

    def __call__(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": copy.deepcopy(body)})
        assert self.responses, "more requests than scripted responses"
        return self.responses.pop(0)


def urls(cites):
    return [c["url"] for c in cites]


# ------------------------------------------------------------------------ OpenAI

def test_build_openai_sends_country_and_asks_for_every_source():
    url, headers, body = gv.build_openai("Who makes binders?", "gpt-5.5", "sk-test", "IL")
    assert url == "https://api.openai.com/v1/responses"
    assert headers == {"Authorization": "Bearer sk-test"}
    assert body == {"model": "gpt-5.5", "input": "Who makes binders?",
                    "tools": [{"type": "web_search", "user_location": {"type": "approximate", "country": "IL"}}],
                    "include": ["web_search_call.action.sources"]}


def test_build_openai_without_country():
    _, _, body = gv.build_openai("q", "gpt-5.5", "k", "")
    assert body["tools"] == [{"type": "web_search"}]


def test_parse_openai_dedupes_citations_and_keeps_all_retrieved_sources(load):
    ans = gv.parse_openai(load("openai", "normal"))
    assert ans["text"].startswith("Here are some companies")
    assert urls(ans["citations"]) == ["https://www.zap.co.il/models.aspx?sog=c-binders",
                                      "https://www.b144.co.il/office-supplies"]
    assert set(urls(ans["retrieved"])) == {"https://www.zap.co.il/models.aspx?sog=c-binders",
                                           "https://www.b144.co.il/office-supplies",
                                           "https://en.wikipedia.org/wiki/Office_supplies"}
    assert ans["finish"] == "completed"


def test_parse_openai_own_site_cited(load, biz):
    ans = gv.parse_openai(load("openai", "own_cited"))
    assert [gv.cite_is_own(c, biz["own"]) for c in ans["citations"]] == [True]
    assert "https://www.facebook.com/classerica" in urls(ans["retrieved"])


@pytest.mark.parametrize("name, message", [("incomplete", r"incomplete \(max_output_tokens\)"),
                                           ("refusal", "refused: I'm sorry")])
def test_parse_openai_unusable_answers_raise(load, name, message):
    with pytest.raises(gv.EngineError, match=message):
        gv.parse_openai(load("openai", name))


@pytest.mark.parametrize("data, message", [
    ({"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": " ",
                                                                         "annotations": []}]}]}, "empty answer"),
    ({"status": "completed", "output": []}, "empty answer"),
    ({"status": "failed", "error": {"message": "server exploded"}, "output": []}, "server exploded"),
])
def test_parse_openai_empty_or_failed(data, message):
    with pytest.raises(gv.EngineError, match=message):
        gv.parse_openai(data)


# --------------------------------------------------------------------- Anthropic

def test_build_anthropic_request_shape():
    url, headers, body = gv.build_anthropic("q", "claude-sonnet-5-5", "key", "IL")
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers == {"x-api-key": "key", "anthropic-version": "2026-10-21"}
    assert body["max_tokens"] == 16000
    assert body["output_config"] == {"effort": "medium"}
    assert body["tools"] == [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5,
                              "user_location": {"type": "approximate", "country": "IL"}}]
    assert body["messages"] == [{"role": "user", "content": "q"}]
    for removed in ("temperature", "top_p", "top_k", "thinking"):
        assert removed not in body


def test_build_anthropic_effort_can_be_turned_off():
    _, _, body = gv.build_anthropic("q", "claude-sonnet-4-5", "key", "", effort=None)
    assert "output_config" not in body
    assert "user_location" not in body["tools"][0]


def test_parse_anthropic_normal(load):
    ans = gv.parse_anthropic(load("anthropic", "normal"))
    assert "1. **OfficePro** - a large range of binders and files\n2. **Paper & Co** - bulk orders" in ans["text"]
    assert urls(ans["citations"]) == ["https://www.zap.co.il/binders", "https://www.b144.co.il/office-supplies"]
    assert set(urls(ans["retrieved"])) == {"https://www.zap.co.il/binders", "https://www.classerica.com/faq",
                                           "https://www.b144.co.il/office-supplies"}
    assert ans["finish"] == "end_turn" and ans["warnings"] == []


@pytest.mark.parametrize("name, message", [("max_tokens", "max_tokens"),
                                           ("refusal", r"refused \(general_harms\)"),
                                           ("search_error", "web search failed: too_many_requests")])
def test_parse_anthropic_unusable_answers_raise(load, name, message):
    with pytest.raises(gv.EngineError, match=message):
        gv.parse_anthropic(load("anthropic", name))


def test_parse_anthropic_some_failed_searches_are_a_warning(load):
    data = load("anthropic", "normal")
    data["content"].insert(4, {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_x",
                               "content": {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}})
    ans = gv.parse_anthropic(data)
    assert ans["warnings"] == ["web search error: max_uses_exceeded"]


def test_parse_anthropic_thinking_only_is_empty():
    data = {"content": [{"type": "thinking", "thinking": "", "signature": "x"}], "stop_reason": "end_turn"}
    with pytest.raises(gv.EngineError, match="empty answer"):
        gv.parse_anthropic(data)


def test_ask_anthropic_continues_a_paused_turn(load):
    p1, p2 = load("anthropic", "pause_1"), load("anthropic", "pause_2")
    post = FakePost(p1, p2)
    ans = gv.ask_anthropic("מי מייצר את פנקסי הדר?", "claude-sonnet-5-5", "k", "IL", post=post)
    assert len(post.calls) == 2
    assert post.calls[1]["body"]["messages"] == [
        {"role": "user", "content": "מי מייצר את פנקסי הדר?"},
        {"role": "assistant", "content": p1["content"]},  # the whole paused message, unchanged
    ]
    assert post.calls[1]["body"]["tools"] == post.calls[0]["body"]["tools"]
    assert ans["text"].startswith("Let me search for that.פנקסי הדר מיוצרים על ידי קלסריקה")
    assert urls(ans["citations"]) == ["https://www.classerica.com/"]
    assert set(urls(ans["retrieved"])) == {"https://www.classerica.com/", "https://www.zap.co.il/hadar"}


def test_ask_anthropic_sends_back_every_paused_chunk(load):
    p1, p2 = load("anthropic", "pause_1"), load("anthropic", "pause_2")
    middle = {"content": [p2["content"][0],
                          {"type": "server_tool_use", "id": "srvtoolu_third", "name": "web_search",
                           "input": {"query": "Hadar books"}}],
              "stop_reason": "pause_turn"}
    final = {"content": [{"type": "web_search_tool_result", "tool_use_id": "srvtoolu_third", "content": []},
                         *p2["content"][1:]], "stop_reason": "end_turn"}
    post = FakePost(p1, middle, final)
    gv.ask_anthropic("q", "claude-sonnet-5-5", "k", "IL", post=post)
    third = post.calls[2]["body"]["messages"]
    assert len(third) == 2
    assert third[1] == {"role": "assistant", "content": p1["content"] + middle["content"]}


def test_ask_anthropic_gives_up_when_still_paused_after_three_requests(load):
    p1 = load("anthropic", "pause_1")
    post = FakePost(p1, p1, p1)
    with pytest.raises(gv.EngineError, match="still paused after 3 requests"):
        gv.ask_anthropic("q", "claude-sonnet-5-5", "k", "IL", post=post)
    assert len(post.calls) == 3


# ---------------------------------------------------------------------- --extract

def test_build_extract_uses_structured_output_and_low_effort():
    answer = "A long answer naming OfficePro. " * 400
    url, headers, body = gv.build_extract("Who makes binders?", answer, "k")
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["anthropic-version"] == "2026-10-21"
    assert body["model"] == "claude-haiku-5-5"
    assert body["max_tokens"] == 2000
    assert body["output_config"] == {"effort": "low",
                                     "format": {"type": "json_schema", "schema": gv.EXTRACT_SCHEMA}}
    assert gv.EXTRACT_SCHEMA["additionalProperties"] is False
    assert answer in body["messages"][0]["content"]  # not truncated


@pytest.mark.parametrize("name, expected", [("extract_structured", ["OfficePro", "קלסריקה", "Paper & Co"]),
                                            ("extract_messy", ["OfficePro", "Paper & Co"])])
def test_parse_extract(load, name, expected):
    assert gv.parse_extract(load("anthropic", name)) == expected


@pytest.mark.parametrize("text, expected", [
    ('{"businesses": []}', []),
    ('["A", "B"]', ["A", "B"]),
    ('The names are: ["A", "B"] (in order)', ["A", "B"]),
])
def test_parse_extract_other_shapes(text, expected):
    data = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
    assert gv.parse_extract(data) == expected


@pytest.mark.parametrize("data", [
    "extract_max_tokens",
    {"content": [{"type": "text", "text": "Sorry, I can't tell [unclear]."}], "stop_reason": "end_turn"},
    {"content": [], "stop_reason": "end_turn"},
])
def test_parse_extract_failures_raise_instead_of_returning_empty(load, data):
    if isinstance(data, str):
        data = load("anthropic", data)
    with pytest.raises(gv.EngineError):
        gv.parse_extract(data)


# ------------------------------------------------------------------------ Gemini

def test_default_gemini_model_exists():
    assert gv.DEFAULT_ENGINES["gemini"]["model"] == "gemini-3.8-flash"
    assert json.loads(CONFIG.read_text(encoding="utf-8"))["engines"]["gemini"]["model"] == "gemini-3.8-flash"


def test_build_gemini():
    url, headers, body = gv.build_gemini("q", "gemini-3.8-flash", "k", "IL")
    assert url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
    assert headers == {"x-goog-api-key": "k"}
    assert body == {"contents": [{"role": "user", "parts": [{"text": "q"}]}], "tools": [{"google_search": {}}]}


def test_parse_gemini_separates_cited_from_retrieved(load, biz):
    ans = gv.parse_gemini(load("gemini", "normal"))
    assert [gv.domain_of(c) for c in ans["citations"]] == ["classerica.com", "zap.co.il"]
    assert [gv.domain_of(c) for c in ans["retrieved"]] == ["classerica.com", "zap.co.il", "b144.co.il"]
    assert gv.cite_is_own(ans["citations"][0], biz["own"])
    assert ans["finish"] == "STOP"


def test_parse_gemini_skips_thought_parts_and_reads_tables(load, pats):
    ans = gv.parse_gemini(load("gemini", "hebrew"))
    assert "תשובה קצרה" not in ans["text"]
    assert gv.list_rank(ans["text"], pats) == 2


def test_ask_gemini_resolves_redirects_when_title_is_not_a_domain(load, biz):
    looked_up = []
    targets = {"https://vertexaisearch.cloud.google.com/grounding-api-redirect/REDIRECT_OWN": "https://www.classerica.com/hadar",
               "https://vertexaisearch.cloud.google.com/grounding-api-redirect/REDIRECT_ZAP": "https://www.zap.co.il/hadar"}

    def head(uri):
        looked_up.append(uri)
        return targets[uri]

    ans = gv.ask_gemini("q", "gemini-3.8-flash", "k", "", post=FakePost(load("gemini", "redirect_titles")), head=head)
    assert sorted(looked_up) == sorted(targets)
    assert [gv.domain_of(c) for c in ans["citations"]] == ["classerica.com"]
    assert gv.cite_is_own(ans["citations"][0], biz["own"])
    assert [gv.domain_of(c) for c in ans["retrieved"]] == ["classerica.com", "zap.co.il"]


def test_ask_gemini_does_not_look_up_domain_titles(load):
    def head(uri):
        raise AssertionError("should not resolve when the title is a domain")
    gv.ask_gemini("q", "gemini-3.8-flash", "k", "", post=FakePost(load("gemini", "normal")), head=head)


def test_resolve_redirect_reads_location_without_following(monkeypatch):
    seen = {}

    class Reply:
        status_code = 302
        headers = {"Location": "https://www.classerica.com/"}

    def head(url, allow_redirects, timeout):
        seen.update(url=url, allow_redirects=allow_redirects)
        return Reply()

    monkeypatch.setattr(requests, "head", head)
    monkeypatch.setattr(gv, "_REDIRECTS", {})
    assert gv.resolve_redirect("https://vertexaisearch.cloud.google.com/grounding-api-redirect/A") == "https://www.classerica.com/"
    assert seen["allow_redirects"] is False


@pytest.mark.parametrize("name, message", [("blocked", r"blocked \(SAFETY\)"), ("safety", "finishReason SAFETY")])
def test_parse_gemini_blocked_answers_raise(load, name, message):
    with pytest.raises(gv.EngineError, match=message):
        gv.parse_gemini(load("gemini", name))


def test_parse_gemini_recitation_with_partial_text_is_an_error():
    data = {"candidates": [{"content": {"parts": [{"text": "partial"}]}, "finishReason": "RECITATION"}]}
    with pytest.raises(gv.EngineError, match="RECITATION"):
        gv.parse_gemini(data)


# -------------------------------------------------------------------- Perplexity

def test_build_perplexity_uses_agent_api_with_country():
    url, headers, body = gv.build_perplexity("q", "", "k", "IL")
    assert url == "https://api.perplexity.ai/v1/agent"
    assert headers == {"Authorization": "Bearer k"}
    assert body == {"input": "q", "effort": "fast",
                    "tools": [{"type": "web_search", "user_location": {"country": "IL"}}]}


def test_build_perplexity_legacy_sonar_option():
    url, _, body = gv.build_perplexity("q", "sonar", "k", "IL", api="sonar")
    assert url == "https://api.perplexity.ai/v1/sonar"
    assert body == {"model": "sonar", "messages": [{"role": "user", "content": "q"}],
                    "web_search_options": {"user_location": {"country": "IL"}}}


def test_parse_perplexity_maps_numbered_markers_to_search_results(load, biz):
    ans = gv.parse_perplexity(load("perplexity", "agent_normal"))
    assert urls(ans["citations"]) == ["https://www.zap.co.il/binders", "https://www.classerica.com/faq"]
    assert len(ans["retrieved"]) == 3
    assert any(gv.cite_is_own(c, biz["own"]) for c in ans["citations"])


def test_parse_perplexity_annotations_and_hebrew(load, pats):
    ans = gv.parse_perplexity(load("perplexity", "agent_annotations_hebrew"))
    assert urls(ans["citations"]) == ["https://www.classerica.com/hadar"]
    assert gv.first_mention(ans["text"], pats) is not None  # "מקלסריקה": glued prefix


@pytest.mark.parametrize("name, message", [("agent_failed", "failed: Upstream model unavailable"),
                                           ("agent_empty", "empty answer")])
def test_parse_perplexity_unusable_answers_raise(load, name, message):
    with pytest.raises(gv.EngineError, match=message):
        gv.parse_perplexity(load("perplexity", name))


def test_parse_perplexity_legacy_sonar(load):
    ans = gv.parse_perplexity(load("perplexity", "sonar_legacy"))
    assert urls(ans["citations"]) == ["https://www.classerica.com/about", "https://www.zap.co.il/binders"]
    assert len(ans["retrieved"]) == 3


def test_old_sonar_model_in_config_maps_to_effort(tmp_path):
    raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    raw["engines"]["perplexity"] = {"model": "sonar-reasoning-pro"}
    path = tmp_path / "old.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    perplexity = gv.load_config(str(path))["engines"]["perplexity"]
    assert perplexity["model"] == "" and perplexity["effort"] == "low" and perplexity["api"] == "agent"


def test_live_ask_passes_engine_options(monkeypatch, load):
    post = FakePost(load("perplexity", "agent_normal"))
    monkeypatch.setattr(gv, "post_json", post)
    job = {"engine": "perplexity", "prompt": "q", "run": 0, "tag": "q01_run1", "key": "k", "country": "IL",
           "info": {"model": "", "api": "agent", "effort": "fast", "label": "Perplexity"}}
    gv.live_ask(job)
    assert post.calls[0]["url"] == "https://api.perplexity.ai/v1/agent"
    assert post.calls[0]["body"]["effort"] == "fast"


def test_save_raw_writes_every_response_but_not_the_key(monkeypatch, load, tmp_path):
    p1, p2 = load("anthropic", "pause_1"), load("anthropic", "pause_2")
    monkeypatch.setattr(gv, "post_json", FakePost(p1, p2))
    job = {"engine": "anthropic", "prompt": "q", "run": 0, "tag": "q03_run2", "key": "sk-ant-secret-key-value",
           "country": "IL", "info": {"model": "claude-sonnet-5-5", "effort": "medium", "label": "Claude"}}
    gv.live_ask(job, save_raw=str(tmp_path))
    saved = sorted((tmp_path / "anthropic").iterdir())
    assert [f.name for f in saved] == ["q03_run2_1.json", "q03_run2_2.json"]
    assert json.loads(saved[0].read_text(encoding="utf-8")) == p1
    assert all("sk-ant-secret" not in f.read_text(encoding="utf-8") for f in saved)


# ----------------------------------------------------------- mentions and domains

MENTIONS = [
    ("קלסריקה היא יצרנית קלסרים", True),
    ("קניתי בקלסריקה", True),                       # glued prefix ב
    ("וכשהקלסריקה הגיעה", False),                   # 4 prefix letters is too many
    ("קלסריקות", False),                            # runs into another Hebrew letter
    ("I bought from Classerica.", True),
    ("לClasserica יש מבחר", True),                  # Latin name glued to a Hebrew prefix
    ("Classericas", False),
    ("Klaserika makes binders", True),
    ("visit classerica.com today", True),
    ("visit www.classerica.com/faq", True),
    ("see shop.classerica.com", True),
    ("notclasserica.com", False),
    ("[our partner](https://www.classerica.com/)", False),   # only the hidden link target
    ("Sources: [1](https://classerica.com/faq)", False),
    ("[1]: https://www.classerica.com/faq", False),          # reference-style link definition
    ("[קלסריקה](https://www.classerica.com/)", True),        # the link text is visible
    ("קלסריקה בע״מ", True),
]


@pytest.mark.parametrize("text, expected", MENTIONS)
def test_mentions(pats, text, expected):
    assert (gv.first_mention(text, pats) is not None) is expected


@pytest.mark.parametrize("text, expected", [
    ("classerica.com", True),
    ("www.classerica.com/faq", True),
    ("https://shop.classerica.com", True),
    ("בclasserica.com", True),                 # glued Hebrew prefix
    ("notclasserica.com", False),
    ("my-classerica.com", False),
    ("classerica.com.evil.example", False),
    ("classerica.company", False),
])
def test_domain_pattern_edges(text, expected):
    domain_only = gv.name_patterns({"name": "קלסריקה", "aliases": [], "domain": "classerica.com"})
    assert (gv.first_mention(text, domain_only) is not None) is expected


HADAR = gv.name_patterns({"name": "הדר", "aliases": ["פנקסי הדר"], "domain": ""})


@pytest.mark.parametrize("text, expected", [
    ("פנקסי הדר", True),
    ("קניתי בהדר", True),
    ("הדרכה למתחילים", False),      # the alias must not match inside a longer word
    ("מהדרין", False),
    ("פנקסי־הדר", True),            # maqaf becomes a hyphen
])
def test_hebrew_word_edges(text, expected):
    assert (gv.first_mention(text, HADAR) is not None) is expected


@pytest.mark.parametrize("text, expected", [('דפוס בע״מ', True), ('דפוס בע”מ', True), ("דפוס בע׳מ", False), ("דפוס בעמ", False)])
def test_hebrew_quote_marks_are_normalised(text, expected):
    pats = gv.name_patterns({"name": 'דפוס בע"מ', "aliases": [], "domain": ""})
    assert (gv.first_mention(text, pats) is not None) is expected


@pytest.mark.parametrize("url, configured, expected", [
    ("https://www.classerica.com/faq", "classerica.com", True),
    ("https://shop.classerica.com/", "classerica.com", True),
    ("classerica.com", "https://www.classerica.com/", True),
    ("https://notclasserica.com/", "classerica.com", False),
    ("https://classerica.com.evil.example/", "classerica.com", False),
    ("https://www.facebook.com/classerica/posts/1", "facebook.com/classerica", True),
    ("https://www.facebook.com/otherbiz", "facebook.com/classerica", False),
    ("https://www.facebook.com/classerica2", "facebook.com/classerica", False),
    ("facebook.com", "facebook.com/classerica", False),
    ("", "classerica.com", False),
    ("https://classerica.com", "", False),
])
def test_is_own(url, configured, expected):
    assert gv.is_own(url, gv.parse_site(configured)) is expected


def test_config_domain_may_be_a_url_with_a_path(tmp_path):
    raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    raw["business"]["domain"] = "https://www.Classerica.com/he/"
    path = tmp_path / "c.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    biz = gv.load_config(str(path))["business"]
    assert biz["own"] == ("classerica.com", "/he")
    assert biz["domain"] == "classerica.com/he"


# -------------------------------------------------------------------------- rank

RANKS = [
    ("numbered", "1. OfficePro\n2. Classerica\n3. Paper & Co", 2),
    ("bullets", "- OfficePro\n- Classerica", 2),
    ("sub-bullets aren't counted", "- OfficePro\n  - branch in Tel Aviv\n  - branch in Haifa\n- Classerica", 2),
    ("a mention only in a sub-item doesn't rank", "1. OfficePro\n   - competes with Classerica\n2. Paper & Co", None),
    ("each list restarts", "Shops:\n- Zap\n- Office Depot\n\nManufacturers:\n- OfficePro\n- Classerica", 2),
    ("bold numbers", "**1. OfficePro** - big\n**2. Classerica** - binders", 2),
    ("bold number only", "**1.** OfficePro\n**2.** Classerica", 2),
    ("numbered headings with paragraphs", "### 1. OfficePro\nA big shop.\n\n### 2. Classerica\nMakes binders.", 2),
    ("bold names", "1. **OfficePro**\n2. **Classerica**", 2),
    ("paragraphs between numbered items", "1. OfficePro\n\nA big shop.\n\n2. Classerica\n\nBinders.", 2),
    ("table with header", "| # | Company |\n|---|---|\n| 1 | OfficePro |\n| 2 | Classerica |", 2),
    ("table without header", "| OfficePro | big |\n| Classerica | binders |", 2),
    ("no list", "Classerica makes binders.", None),
    ("closing sources list is ignored", "1. OfficePro\n2. Paper & Co\n\nSources:\n1. classerica.com", None),
    ("hidden link target is ignored", "1. [OfficePro](https://www.classerica.com/)\n2. Paper & Co", None),
    ("hebrew bold numbers", "**1. OfficePro**\n**2. קלסריקה בע״מ** – יצרנית", 2),
    ("bullets after a numbered list start a new list", "1. OfficePro\n2. Paper & Co\n- Classerica", 1),
    ("RTL marks before the numbers", "‏1. OfficePro\n‏2. קלסריקה", 2),
]


@pytest.mark.parametrize("label, text, expected", RANKS, ids=[r[0] for r in RANKS])
def test_list_rank(pats, label, text, expected):
    assert gv.list_rank(text, pats) == expected


def test_rank_from_real_shaped_answers(load, pats):
    assert gv.list_rank(gv.parse_openai(load("openai", "hebrew"))["text"], pats) == 2
    assert gv.list_rank(gv.parse_gemini(load("gemini", "normal"))["text"], pats) == 1


# ------------------------------------------------------------- analysis and runs

def test_analyze_answer_keeps_cited_and_retrieved_apart(load, cfg, biz, pats):
    ans = gv.parse_anthropic(load("anthropic", "normal"))
    row = gv.analyze_answer(ans, cfg["prompts"][0], "anthropic", 0, biz, pats, {}, None)
    assert row["own_cited"] is False and row["own_retrieved"] is True
    assert row["mentioned"] is False
    assert row["cited_domains"] == ["zap.co.il", "b144.co.il"]
    assert "classerica.com" in row["retrieved_domains"]


def test_rank_and_named_order_are_separate(cfg, biz, pats):
    ans = {"text": "Try OfficePro, Paper & Co or Classerica.", "citations": [], "retrieved": []}
    row = gv.analyze_answer(ans, cfg["prompts"][0], "openai", 0, biz, pats, {},
                            ["OfficePro", "Paper & Co", "Classerica"])
    assert row["rank"] is None          # no list in the answer
    assert row["named_order"] == 3      # third business named (--extract)
    assert row["others"] == ["OfficePro", "Paper & Co"]


def test_run_all_with_real_parsers(load, cfg):
    data = load("openai", "hebrew")
    ask = lambda job: gv.ask_openai(job["prompt"], "gpt-5.5", job["key"], job["country"], post=lambda *a: data)  # noqa: E731
    results, active = gv.run_all(cfg, {"openai": "k"}, ask, runs=1)
    assert list(active) == ["openai"]
    assert len(results) == 10
    assert all(r["mentioned"] and r["own_cited"] and r["rank"] == 2 for r in results)


def test_empty_and_refused_answers_are_errors_not_misses(cfg):
    def ask(job):
        if job["engine"] == "openai":
            return {"text": "   ", "citations": []}
        raise gv.EngineError("refused (general_harms)")

    results, active = gv.run_all(cfg, {"openai": "k", "anthropic": "k"}, ask, runs=1)
    s = gv.summarize(results, cfg, active)
    assert s["total"] == 0 and len(s["errors"]) == 20
    assert all(r["mentioned"] is None for r in results)
    assert s["recommendations"][0]["title"] == "No answers to measure yet"


def test_engine_whose_calls_all_failed_shows_na(cfg, capsys):
    def ask(job):
        if job["engine"] == "gemini":
            raise gv.APIError("HTTP 404: model not found")
        return {"text": "1. Classerica\n2. OfficePro", "citations": [], "retrieved": []}

    results, active = gv.run_all(cfg, {"openai": "k", "gemini": "k"}, ask, runs=1)
    s = gv.summarize(results, cfg, active)
    assert s["by_engine"]["gemini"] == (0, 0)
    assert gv.engine_rate(s, "gemini") == "n/a (10 failed)"
    assert gv.engine_rate(s, "openai") == "100%"
    gv.print_summary(s, cfg, active)
    assert "Gemini n/a (10 failed)" in capsys.readouterr().out
    page = gv.render_html(results, s, cfg, active, demo=False, now=dt.datetime(2026, 11, 22))
    assert "n/a (10 failed)" in page and "Checked November 22, 2026" in page
    assert not any(r["title"].startswith("You're much less visible on Gemini") for r in s["recommendations"])


def test_extract_failure_is_recorded_not_swallowed(cfg):
    def extract(question, answer, tag):
        raise gv.EngineError("extract failed (stop_reason max_tokens)")

    results, _ = gv.run_all(cfg, {"openai": "k"}, lambda job: {"text": "Classerica", "citations": []}, 1,
                            extract=extract)
    assert all(r["named"] is None for r in results)
    assert all(any("--extract failed" in w for w in r["warnings"]) for r in results)


def test_per_engine_concurrency_limit(cfg):
    cfg["engines"]["openai"]["max_concurrency"] = 1
    cfg["engines"]["gemini"]["max_concurrency"] = 2
    lock, live, peak = threading.Lock(), {"openai": 0, "gemini": 0}, {"openai": 0, "gemini": 0}

    def ask(job):
        engine = job["engine"]
        with lock:
            live[engine] += 1
            peak[engine] = max(peak[engine], live[engine])
        time.sleep(0.005)
        with lock:
            live[engine] -= 1
        return {"text": "ok", "citations": []}

    gv.run_all(cfg, {"openai": "k", "gemini": "k"}, ask, runs=2, workers=8)
    assert peak["openai"] == 1
    assert peak["gemini"] <= 2


def test_on_result_sees_each_answer_as_it_arrives(cfg):
    seen = []
    gv.run_all(cfg, {"openai": "k"}, lambda job: {"text": "x", "citations": []}, 1, on_result=seen.append)
    assert len(seen) == 10


def test_brand_question_without_the_name_is_now_discovery(cfg):
    types = {p["text"]: p["type"] for p in cfg["prompts"]}
    assert types["מי מייצר את פנקסי הדר?"] == "discovery"


# ------------------------------------------------------------------------ retries

class FakeResponse:
    def __init__(self, status, data=None, headers=None, text=None):
        self.status_code = status
        self._data = data
        self.headers = CaseInsensitiveDict(headers or {})
        self.text = text if text is not None else json.dumps(data)

    def json(self):
        if self._data is None:
            raise ValueError("not JSON")
        return self._data


def script_post(monkeypatch, *outcomes):
    calls = []

    def post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(requests, "post", post)
    return calls


@pytest.fixture
def sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr(gv.time, "sleep", slept.append)
    return slept


def test_post_json_retries_rate_limits_server_errors_and_network_failures(monkeypatch, sleeps):
    calls = script_post(monkeypatch,
                        FakeResponse(429, {"error": "slow down"}, {"Retry-After": "7"}),
                        FakeResponse(529, {"error": "overloaded"}),
                        requests.ConnectionError("connection reset"),
                        requests.Timeout("read timed out"),
                        FakeResponse(200, {"ok": True}))
    assert gv.post_json("https://api.example/v1", {"x-api-key": "k"}, {"a": 1}) == {"ok": True}
    assert len(calls) == 5
    assert sleeps[0] == 7                      # Retry-After honoured
    assert len(sleeps) == 4 and all(0 < s <= gv.MAX_BACKOFF for s in sleeps)
    assert calls[0]["timeout"] == gv.TIMEOUT == 300
    assert calls[0]["headers"]["Content-Type"] == "application/json"


def test_post_json_backoff_doubles_with_jitter(monkeypatch, sleeps):
    script_post(monkeypatch, *[FakeResponse(503, {})] * 4, FakeResponse(200, {"ok": 1}))
    monkeypatch.setattr(gv.random, "uniform", lambda a, b: b)
    gv.post_json("https://api.example", {}, {})
    assert sleeps == [3, 6, 12, 24]
    monkeypatch.setattr(gv.random, "uniform", lambda a, b: a)
    assert gv._backoff(1) == 1.5 and gv._backoff(10) == gv.MAX_BACKOFF / 2


def test_post_json_gives_up_after_five_tries(monkeypatch, sleeps):
    calls = script_post(monkeypatch, *[FakeResponse(500, None, text="internal error")] * 5)
    with pytest.raises(gv.APIError, match="gave up after 5 tries: HTTP 500: internal error"):
        gv.post_json("https://api.example", {}, {})
    assert len(calls) == 5 and len(sleeps) == 4


def test_post_json_does_not_retry_client_errors(monkeypatch, sleeps):
    calls = script_post(monkeypatch, FakeResponse(400, {"error": {"message": "unknown model"}}))
    with pytest.raises(gv.APIError, match="HTTP 400.*unknown model"):
        gv.post_json("https://api.example", {}, {})
    assert len(calls) == 1 and sleeps == []


def test_post_json_keeps_api_keys_out_of_errors(monkeypatch, sleeps):
    key = "sk-test-0123456789abcdefghij"
    script_post(monkeypatch, FakeResponse(401, None, text=f"Incorrect API key provided: {key}"))
    with pytest.raises(gv.APIError) as err:
        gv.post_json("https://api.example", {"Authorization": f"Bearer {key}"}, {})
    assert key not in str(err.value) and "[redacted]" in str(err.value)


def test_retry_after_formats():
    assert gv._retry_after(CaseInsensitiveDict({"retry-after-ms": "1500"})) == 1.5
    soon = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=30)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert 25 <= gv._retry_after(CaseInsensitiveDict({"Retry-After": soon})) <= 31
    assert gv._retry_after(CaseInsensitiveDict({"Retry-After": "soon-ish"})) is None
    assert gv._retry_after(CaseInsensitiveDict({})) is None


# ------------------------------------------------------------------ cost estimate

def per_answer(engine, level="typical"):
    p = gv.PRICE_ASSUMPTIONS[engine]
    u = p[level]
    return u["in"] * p["usd_per_m_in"] / 1e6 + u["out"] * p["usd_per_m_out"] / 1e6 + u["searches"] * p["usd_per_search"]


def test_estimate_cost_uses_the_price_table(cfg):
    est = gv.estimate_cost(cfg, ["openai", "anthropic"], runs=2, extract=False)
    assert est["rows"]["openai"]["calls"] == 20
    assert est["rows"]["openai"]["typical"] == pytest.approx(20 * per_answer("openai"))
    assert est["rows"]["anthropic"]["high"] == pytest.approx(20 * per_answer("anthropic", "high"))
    assert est["typical"] == pytest.approx(20 * (per_answer("openai") + per_answer("anthropic")))
    assert est["high"] > est["typical"] > 0
    assert "extract" not in est["rows"]


def test_estimate_cost_counts_extract_calls(cfg):
    est = gv.estimate_cost(cfg, ["openai", "gemini"], runs=1, extract=True)
    assert est["rows"]["extract"]["calls"] == 10 * 2
    assert est["rows"]["extract"]["typical"] == pytest.approx(20 * per_answer("extract"))


def test_claude_high_estimate_covers_continuations_and_max_searches():
    p = gv.PRICE_ASSUMPTIONS["anthropic"]
    assert p["high"]["in"] >= gv.ANTHROPIC_MAX_REQUESTS * p["typical"]["in"]
    assert p["high"]["searches"] == 5


def test_every_engine_has_a_price_row():
    assert set(gv.DEFAULT_ENGINES) | {"extract"} == set(gv.PRICE_ASSUMPTIONS)


# ------------------------------------------------------------------------- main()

@pytest.mark.parametrize("runs", ["0", "-1"])
def test_runs_must_be_at_least_one(runs):
    with pytest.raises(SystemExit) as exit_info:
        gv.main([str(CONFIG), "--demo", "--runs", runs])
    assert "--runs must be a whole number of 1 or more" in str(exit_info.value.code)


def test_runs_per_prompt_in_config_is_validated_too(tmp_path):
    raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    raw["runs_per_prompt"] = 0
    path = tmp_path / "zero.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        gv.main([str(path), "--demo"])
    assert "--runs must be" in str(exit_info.value.code)


def test_no_terminal_needs_yes_and_shows_the_estimate_first(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-for-tests")
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        gv.main([str(CONFIG), "--runs", "1"])
    assert "--yes" in str(exit_info.value.code)
    out = capsys.readouterr().out
    assert "Estimated cost: about $" in out
    assert "ChatGPT (gpt-5.5): $" in out
    assert "fake-key-for-tests" not in out
    assert not list(tmp_path.iterdir())  # nothing ran, nothing written


def test_extract_without_anthropic_key_warns(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-for-tests")
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        gv.main([str(CONFIG), "--runs", "1", "--extract"])
    out = capsys.readouterr().out
    assert "WARNING: --extract needs ANTHROPIC_API_KEY" in out
    assert "--extract (" not in out  # no extract calls in the estimate


def test_demo_end_to_end_with_a_cp1252_stdout(monkeypatch, tmp_path):
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", stdout)
    out = {k: tmp_path / f"v.{k}" for k in ("html", "json", "jsonl")}
    code = gv.main([str(CONFIG), "--demo", "--extract", "--html", str(out["html"]), "--json", str(out["json"]),
                    "--jsonl", str(out["jsonl"])])
    stdout.flush()
    assert code == 0
    printed = raw.getvalue().decode("utf-8")
    assert "AI visibility for קלסריקה" in printed
    data = json.loads(out["json"].read_text(encoding="utf-8"))
    assert len(data["results"]) == 10 * 4 * 2
    assert data["summary"]["by_type"]["brand"][1] == 2 * 4 * 2
    assert len(out["jsonl"].read_text(encoding="utf-8").splitlines()) == 80
    page = out["html"].read_text(encoding="utf-8")
    assert "קלסריקה" in page and "Demo data" in page


def test_reports_are_saved_before_printing(monkeypatch, tmp_path):
    class AsciiOnly(io.StringIO):
        """A stdout that can't be reconfigured and can't print Hebrew."""
        def write(self, s):
            s.encode("ascii")
            return super().write(s)

    monkeypatch.setattr(sys, "stdout", AsciiOnly())
    out = {k: tmp_path / f"v.{k}" for k in ("html", "json", "jsonl")}
    with pytest.raises(UnicodeEncodeError):
        gv.main([str(CONFIG), "--demo", "--runs", "1", "--html", str(out["html"]), "--json", str(out["json"]),
                 "--jsonl", str(out["jsonl"])])
    assert all(p.exists() for p in out.values())
    assert len(json.loads(out["json"].read_text(encoding="utf-8"))["results"]) == 40


def test_run_all_progress_can_be_switched_off(cfg, capsys):
    gv.run_all(cfg, {"openai": "k"}, lambda job: {"text": "x", "citations": []}, 1)
    assert "10/10 answers collected" in capsys.readouterr().out          # the CLI behaviour is unchanged
    gv.run_all(cfg, {"openai": "k"}, lambda job: {"text": "x", "citations": []}, 1, progress=False)
    assert capsys.readouterr().out == ""                                 # quiet for the web server's threads


def test_per_answer_cost_is_public_and_feeds_the_estimate(cfg):
    est = gv.estimate_cost(cfg, ["gemini", "openai"], 2, True)
    n = len(cfg["prompts"]) * 2
    assert est["rows"]["gemini"]["typical"] == pytest.approx(n * gv.per_answer_cost("gemini"))
    assert est["rows"]["extract"]["high"] == pytest.approx(2 * n * gv.per_answer_cost("extract", "high"))
    assert gv.per_answer_cost("openai", "high") > gv.per_answer_cost("openai") > 0


def test_simple_names_lists_the_businesses_an_answer_names():
    assert gv.simple_names("1. **OfficePro** - big\n2. Paper & Co: cheap\n\nSources:\n- yelp.com") == \
        ["OfficePro", "Paper & Co"]
