#!/usr/bin/env python3
"""
GEO Visibility Checker - proof of concept
=========================================
Asks AI assistants (ChatGPT, Claude, Gemini, Perplexity) the questions real
customers ask, with web search turned on, and measures whether a business gets
mentioned, whether its website gets cited, and which sources and competitors
the AI relies on instead.

Setup:
    pip install -r requirements.txt
    export OPENAI_API_KEY=...       # any engines you have keys for;
    export ANTHROPIC_API_KEY=...    # engines without a key are skipped
    export GEMINI_API_KEY=...
    export PERPLEXITY_API_KEY=...

Usage:
    python geo_visibility.py classerica.json              # real run (shows a cost estimate, asks first)
    python geo_visibility.py classerica.json --demo       # fake answers, free, for testing
    python geo_visibility.py classerica.json --runs 1 --extract --yes --save-raw raw/

Notes:
    - API answers approximate what people see in the chat apps; they aren't identical.
    - AI answers vary between runs, so each question is asked several times.
    - Model names change often. Check the "engines" section of your config.
    - Every answer is appended to <config>_visibility.jsonl as soon as it arrives, so a
      crash late in a paid run doesn't lose the answers already paid for.
"""

from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import hashlib
import html
import io
import itertools
import json
import os
import random
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests

TIMEOUT = 300             # seconds per HTTP request; search-heavy answers can take minutes
MAX_TRIES = 5             # attempts per request, including the first
MAX_BACKOFF = 60          # seconds, cap for one wait between retries
RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
HEBREW = re.compile(r"[֐-׿]")

ANTHROPIC_VERSION = "2026-10-21"   # current API version; this request shape is valid on it
ANTHROPIC_MAX_REQUESTS = 3         # 1 request + up to 2 pause_turn continuations per answer
ANTHROPIC_MAX_TOKENS = 16000       # Sonnet 5.5 thinks by default and thinking counts against this
EXTRACT_MODEL = "claude-haiku-5-5"  # used by --extract to list the businesses named in each answer

DEFAULT_ENGINES = {
    "openai":     {"label": "ChatGPT",    "model": "gpt-5.5",           "key_env": "OPENAI_API_KEY"},
    "anthropic":  {"label": "Claude",     "model": "claude-sonnet-5-5", "key_env": "ANTHROPIC_API_KEY",
                   "effort": "medium"},
    "gemini":     {"label": "Gemini",     "model": "gemini-3.8-flash",  "key_env": "GEMINI_API_KEY"},
    # Perplexity's Agent API picks the model from the effort level ("fast" replaces the old "sonar"
    # model). Set "api": "sonar" to use the old Sonar chat API; its support ended 2026-09-27.
    "perplexity": {"label": "Perplexity", "model": "", "api": "agent", "effort": "fast",
                   "key_env": "PERPLEXITY_API_KEY"},
}
DEFAULT_MAX_CONCURRENCY = 2       # parallel requests per engine (override with "max_concurrency")
EXTRACT_MAX_CONCURRENCY = 2
# Engine settings passed through to build_<engine>() besides model/key/country.
ENGINE_OPTIONS = {"anthropic": ("effort",), "perplexity": ("api", "effort")}
# Perplexity's Sonar model names map to Agent API effort levels (docs: "Migrate from Sonar").
SONAR_TO_EFFORT = {"sonar": "fast", "sonar-pro": "fast", "sonar-reasoning-pro": "low", "sonar-deep-research": "high"}

PROMPT_TEMPLATES = {
    "en": {
        "discovery": ["What are the best {category} in {location}?",
                      "Can you recommend a good {category} in {location}?",
                      "Where can I find a reliable {category} in {location}?"],
        "brand": ["What do you know about {name} in {location}?",
                  "Is {name} a good choice? What do people say about them?"],
    },
    "he": {
        "discovery": ["מי הם {category} המומלצים ב{location}?",
                      "אני מחפש {category} אמין ב{location}. על מי אתה ממליץ?",
                      "איפה אפשר למצוא {category} טוב ב{location}?"],
        "brand": ["מה אתה יודע על {name}?",
                  "האם {name} בחירה טובה? מה אומרים עליהם?"],
    },
}

# ------------------------------------------------------------------ cost estimate
# Rough price assumptions, used ONLY for the "about $X" estimate shown before a paid run.
# They are ESTIMATES, not quotes: real cost depends on answer length, how much each model
# thinks, and how many searches it runs. "typical" and "high" are token and search counts
# for ONE answer. Prices checked 2026-11-22 on the official pricing pages:
#   OpenAI      https://developers.openai.com/api/docs/pricing
#               gpt-5.5 $5 in / $30 out per 1M; web search $10 per 1k calls; search content billed as input
#   Anthropic   https://platform.claude.com/docs/en/about-claude/pricing
#               Sonnet 5.5 $2 / $10; Haiku 5.5 $0.10 / $0.50; web search $10 per 1k searches
#   Gemini      https://aistudio.google.com/docs/pricing
#               3.8 Flash $0.75 / $3.75 until 2026-12-31 ($1.50 / $7.50 from 2027-01-01);
#               Google Search grounding $14 per 1k searches after 5k free per month (free tier ignored here)
#   Perplexity  https://docs.perplexity.ai/docs/getting-started/pricing and .../agent-api/models
#               web_search $2.50 per 1k; effort "fast" runs openai/gpt-6-luna ($0.10 / $0.50),
#               priced here at its fallback openai/gpt-5.6-luna ($0.20 / $1.20) to stay on the safe side
PRICE_ASSUMPTIONS = {
    "openai":     {"model": "gpt-5.5", "usd_per_m_in": 5.00, "usd_per_m_out": 30.00, "usd_per_search": 0.010,
                   "typical": {"in": 8_000, "out": 1_500, "searches": 2},
                   "high": {"in": 20_000, "out": 4_000, "searches": 5}},
    # Claude's "high" covers max_uses=5 searches and 2 pause_turn continuations that re-send the turn so far.
    "anthropic":  {"model": "claude-sonnet-5-5", "usd_per_m_in": 2.00, "usd_per_m_out": 10.00, "usd_per_search": 0.010,
                   "typical": {"in": 20_000, "out": 2_500, "searches": 3},
                   "high": {"in": 90_000, "out": 8_000, "searches": 5}},
    "gemini":     {"model": "gemini-3.8-flash", "usd_per_m_in": 0.75, "usd_per_m_out": 3.75, "usd_per_search": 0.014,
                   "typical": {"in": 500, "out": 2_000, "searches": 2},
                   "high": {"in": 2_000, "out": 6_000, "searches": 5}},
    "perplexity": {"model": "", "usd_per_m_in": 0.20, "usd_per_m_out": 1.20, "usd_per_search": 0.0025,
                   "typical": {"in": 6_000, "out": 800, "searches": 1},
                   "high": {"in": 15_000, "out": 2_000, "searches": 2}},
    "extract":    {"model": EXTRACT_MODEL, "usd_per_m_in": 0.10, "usd_per_m_out": 0.50, "usd_per_search": 0.0,
                   "typical": {"in": 1_500, "out": 400, "searches": 0},
                   "high": {"in": 4_000, "out": 2_000, "searches": 0}},
}
PRICES_CHECKED = "2026-11-22"


class APIError(RuntimeError):
    """An HTTP call failed (after retries, if the error was worth retrying)."""


class EngineError(RuntimeError):
    """The engine answered, but the answer can't be used: empty, refused, blocked or cut off."""


# ------------------------------------------------------------------------- config

def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    biz = cfg["business"]
    biz.setdefault("aliases", [])
    biz["own"] = parse_site(biz.get("domain", ""))
    biz["domain"] = "".join(biz["own"])  # host plus optional path, for display
    cfg.setdefault("competitors", [])
    cfg.setdefault("runs_per_prompt", 2)
    engines = {k: dict(v) for k, v in DEFAULT_ENGINES.items()}
    for name, override in cfg.get("engines", {}).items():
        if override is False:
            engines.pop(name, None)
        elif name in engines:
            engines[name].update(override)
    perplexity = engines.get("perplexity")
    if perplexity and perplexity.get("api", "agent") == "agent" and perplexity.get("model") in SONAR_TO_EFFORT:
        # Old configs said "model": "sonar"; the Agent API wants an effort level instead.
        perplexity["effort"] = SONAR_TO_EFFORT[perplexity["model"]]
        perplexity["model"] = ""
    cfg["engines"] = engines
    if not cfg.get("prompts"):
        cfg["prompts"] = generate_prompts(biz, cfg.get("languages", ["en"]))
    cfg["prompts"] = [p if isinstance(p, dict) else {"text": p, "type": "discovery"} for p in cfg["prompts"]]
    return cfg


def generate_prompts(biz: dict, languages: list[str]) -> list[dict]:
    prompts = []
    for lang in languages:
        fields = {"name": biz["name"], "category": biz.get(f"category_{lang}", biz.get("category", "")),
                  "location": biz.get(f"location_{lang}", biz.get("location", ""))}
        for kind, templates in PROMPT_TEMPLATES[lang].items():
            prompts += [{"text": t.format(**fields), "type": kind} for t in templates]
    return prompts


def model_label(engine: str, info: dict) -> str:
    if info.get("model"):
        return info["model"]
    return f"effort {info['effort']}" if info.get("effort") else engine


# ------------------------------------------------------------------------- http

def _retry_after(headers) -> float | None:
    """Seconds to wait from Retry-After / retry-after-ms headers, if the server sent one."""
    ms = headers.get("retry-after-ms")
    if ms:
        try:
            return min(float(ms) / 1000, MAX_BACKOFF * 2)
        except ValueError:
            pass
    value = headers.get("Retry-After")
    if not value:
        return None
    try:
        return min(max(float(value), 0.0), MAX_BACKOFF * 2)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        return min(max((when - dt.datetime.now(when.tzinfo)).total_seconds(), 0.0), MAX_BACKOFF * 2)


def _backoff(attempt: int) -> float:
    """Exponential backoff with jitter: about 1.5s, 3s, 6s, 12s... capped at MAX_BACKOFF."""
    base = min(MAX_BACKOFF, 3 * 2 ** (attempt - 1))
    return base / 2 + random.uniform(0, base / 2)


def _redact(text: str, headers: dict) -> str:
    """Never let an API key end up in an error message or report."""
    for value in headers.values():
        for secret in re.findall(r"[A-Za-z0-9_\-\.]{16,}", str(value)):
            text = text.replace(secret, "[redacted]")
    return text


def post_json(url: str, headers: dict, body: dict, tries: int = MAX_TRIES) -> dict:
    """POST JSON and return the decoded reply. Retries rate limits, server errors, timeouts and
    dropped connections, honouring Retry-After. Other HTTP errors raise APIError at once."""
    last = "no attempt made"
    for attempt in range(1, tries + 1):
        wait = None
        try:
            r = requests.post(url, headers={"Content-Type": "application/json", **headers}, json=body, timeout=TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as exc:
            last = f"{type(exc).__name__}: {exc}"
        else:
            if r.status_code < 400:
                try:
                    return r.json()
                except ValueError:
                    raise APIError(f"HTTP {r.status_code}: reply was not JSON: {_redact(r.text[:200], headers)}")
            last = f"HTTP {r.status_code}: {_redact(r.text[:300], headers)}"
            if r.status_code not in RETRY_STATUS:
                raise APIError(last)
            wait = _retry_after(r.headers)
        if attempt < tries:
            time.sleep(wait if wait is not None else _backoff(attempt))
    raise APIError(f"gave up after {tries} tries: {last}")


_REDIRECTS: dict[str, str] = {}


def resolve_redirect(uri: str) -> str:
    """Where a redirect link points, read from its Location header (one free HEAD request)."""
    if uri not in _REDIRECTS:
        try:
            r = requests.head(uri, allow_redirects=False, timeout=30)
            _REDIRECTS[uri] = r.headers.get("Location", "") if 300 <= r.status_code < 400 else ""
        except requests.RequestException:
            _REDIRECTS[uri] = ""
    return _REDIRECTS[uri]


# ---------------------------------------------------------------- engines: OpenAI
# Each engine has a pure build_<engine>() -> (url, headers, body) and parse_<engine>(data) ->
# {"text", "citations", "retrieved", "finish"}. "citations" are the sources the answer cites;
# "retrieved" are all the sources the engine looked at (always includes the cited ones).
# Parsers raise EngineError when there's no usable answer, so it counts as an error, not a miss.

def build_openai(prompt: str, model: str, key: str, country: str) -> tuple[str, dict, dict]:
    tool = {"type": "web_search"}
    if country:
        tool["user_location"] = {"type": "approximate", "country": country}
    body = {"model": model, "input": prompt, "tools": [tool],
            "include": ["web_search_call.action.sources"]}  # every source searched, not just the cited ones
    return "https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"}, body


def parse_openai(data: dict) -> dict:
    status = data.get("status")
    if status == "incomplete":
        reason = (data.get("incomplete_details") or {}).get("reason") or "unknown reason"
        raise EngineError(f"answer incomplete ({reason})")
    if status in ("failed", "cancelled") or data.get("error"):
        raise EngineError(f"answer {status or 'failed'}: {(data.get('error') or {}).get('message', '')}".strip())
    text, cites, retrieved, refusals = [], [], [], []
    for item in data.get("output") or []:
        if item.get("type") == "web_search_call":
            for src in (item.get("action") or {}).get("sources") or []:
                if src.get("url"):
                    retrieved.append({"url": src["url"], "title": src.get("title", "")})
        elif item.get("type") == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    text.append(part.get("text", ""))
                    for a in part.get("annotations") or []:
                        a = a.get("url_citation", a)
                        if a.get("url") and a.get("type", "url_citation") == "url_citation":
                            cites.append({"url": a["url"], "title": a.get("title", "")})
                elif part.get("type") == "refusal":
                    refusals.append(part.get("refusal", ""))
    answer = "\n".join(text).strip()
    if not answer:
        raise EngineError(f"refused: {refusals[0][:200]}" if refusals else "empty answer")
    cites = dedupe_citations(cites)
    return {"text": answer, "citations": cites, "retrieved": dedupe_citations(retrieved + cites),
            "finish": status or "completed"}


def ask_openai(prompt: str, model: str, key: str, country: str, post=post_json) -> dict:
    return parse_openai(post(*build_openai(prompt, model, key, country)))


# ------------------------------------------------------------- engines: Anthropic

def build_anthropic(prompt: str, model: str, key: str, country: str, effort: str | None = "medium",
                    assistant_blocks: list | None = None) -> tuple[str, dict, dict]:
    # Basic web search on purpose: with the dynamic-filtering versions (web_search_20260209+)
    # Claude reads filtered code output, which would weaken the citations this tool measures.
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
    if country:
        tool["user_location"] = {"type": "approximate", "country": country}
    messages = [{"role": "user", "content": prompt}]
    if assistant_blocks:  # continuing a paused turn: send everything Claude wrote so far, unchanged
        messages.append({"role": "assistant", "content": assistant_blocks})
    body = {"model": model, "max_tokens": ANTHROPIC_MAX_TOKENS, "messages": messages, "tools": [tool]}
    if effort:
        body["output_config"] = {"effort": effort}
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    return "https://api.anthropic.com/v1/messages", headers, body


def parse_anthropic(data: dict | list[dict]) -> dict:
    """Parse one Messages response, or the list of responses of a turn continued after pause_turn."""
    pages = data if isinstance(data, list) else [data]
    if not pages:
        raise EngineError("no response")
    last = pages[-1]
    stop = last.get("stop_reason")
    if stop == "pause_turn":
        raise EngineError(f"answer still paused after {len(pages)} requests (pause_turn)")
    if stop == "max_tokens":
        raise EngineError("answer cut off (stop_reason max_tokens)")
    if stop == "refusal":
        category = (last.get("stop_details") or {}).get("category")
        raise EngineError("refused" + (f" ({category})" if category else ""))
    blocks = [b for page in pages for b in (page.get("content") or [])]
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    cites = [{"url": c.get("url", ""), "title": c.get("title", "")}
             for b in blocks if b.get("type") == "text" for c in (b.get("citations") or []) if c.get("url")]
    retrieved, search_errors, searches_ok = [], [], 0
    for b in blocks:
        if b.get("type") != "web_search_tool_result":
            continue
        content = b.get("content")
        if isinstance(content, list):
            searches_ok += 1
            retrieved += [{"url": r.get("url", ""), "title": r.get("title", "")} for r in content if r.get("url")]
        elif isinstance(content, dict):  # an error object instead of a result list
            search_errors.append(content.get("error_code") or content.get("type") or "unknown")
    if search_errors and not searches_ok:
        raise EngineError(f"web search failed: {', '.join(search_errors)}")
    if not text:
        raise EngineError(f"empty answer (stop_reason {stop})")
    cites = dedupe_citations(cites)
    return {"text": text, "citations": cites, "retrieved": dedupe_citations(retrieved + cites), "finish": stop,
            "warnings": [f"web search error: {e}" for e in search_errors]}


def ask_anthropic(prompt: str, model: str, key: str, country: str, post=post_json, effort: str | None = "medium") -> dict:
    pages, blocks = [], []
    for _ in range(ANTHROPIC_MAX_REQUESTS):  # a long search turn can pause; send it all back to continue
        data = post(*build_anthropic(prompt, model, key, country, effort, blocks))
        pages.append(data)
        blocks = blocks + (data.get("content") or [])
        if data.get("stop_reason") != "pause_turn":
            break
    return parse_anthropic(pages)


# ---------------------------------------------------------------- engines: Gemini

def build_gemini(prompt: str, model: str, key: str, country: str) -> tuple[str, dict, dict]:
    # Grounding with Google Search has no location setting, so `country` isn't used here.
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "tools": [{"google_search": {}}]}
    return url, {"x-goog-api-key": key}, body


def parse_gemini(data: dict) -> dict:
    block = (data.get("promptFeedback") or {}).get("blockReason")
    if block:
        raise EngineError(f"question blocked ({block})")
    candidates = data.get("candidates") or []
    if not candidates:
        raise EngineError("no answer (no candidates)")
    cand = candidates[0]
    finish = cand.get("finishReason")
    text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []
                   if not p.get("thought")).strip()
    if finish not in (None, "STOP", "FINISH_REASON_UNSPECIFIED"):
        raise EngineError(f"answer stopped early (finishReason {finish})")
    if not text:
        raise EngineError(f"empty answer (finishReason {finish})")
    meta = cand.get("groundingMetadata") or {}
    chunks = []
    for chunk in meta.get("groundingChunks") or []:
        web = chunk.get("web")
        title = (web or {}).get("title", "")
        # The uri is a redirect link; the title usually holds the real domain.
        chunks.append({"url": web.get("uri", ""), "title": title,
                       "domain": clean_host(title) if looks_like_domain(title) else ""} if web else None)
    supports = meta.get("groundingSupports")
    if supports is None:  # no per-sentence support data: treat every source as cited
        cited_idx = range(len(chunks))
    else:
        cited_idx = sorted({i for s in supports for i in (s.get("groundingChunkIndices") or [])})
    cites = [chunks[i] for i in cited_idx if i < len(chunks) and chunks[i]]
    return {"text": text, "citations": dedupe_citations(cites),
            "retrieved": dedupe_citations([c for c in chunks if c]), "finish": finish or "STOP"}


def ask_gemini(prompt: str, model: str, key: str, country: str, post=post_json, head=resolve_redirect) -> dict:
    ans = parse_gemini(post(*build_gemini(prompt, model, key, country)))
    for src in ans["retrieved"]:  # citations are the same objects, so they get the domain too
        if not src.get("domain") and src.get("url"):
            real = head(src["url"])
            if real:
                src["resolved_url"] = real
                src["domain"] = clean_host(urlparse(real).hostname or "")
    return ans


# ------------------------------------------------------------ engines: Perplexity

def build_perplexity(prompt: str, model: str, key: str, country: str, api: str = "agent",
                     effort: str | None = "fast") -> tuple[str, dict, dict]:
    headers = {"Authorization": f"Bearer {key}"}
    if api == "sonar":  # legacy Sonar chat API; support ended 2026-09-27
        body = {"model": model or "sonar", "messages": [{"role": "user", "content": prompt}]}
        if country:
            body["web_search_options"] = {"user_location": {"country": country}}
        return "https://api.perplexity.ai/v1/sonar", headers, body
    tool = {"type": "web_search"}
    if country:
        tool["user_location"] = {"country": country}
    body = {"input": prompt, "tools": [tool]}
    if effort:
        body["effort"] = effort
    if model:
        body["model"] = model
    return "https://api.perplexity.ai/v1/agent", headers, body


def parse_perplexity(data: dict) -> dict:
    if "choices" in data:
        return _parse_sonar(data)
    status = data.get("status")
    if status in ("failed", "incomplete", "cancelled") or data.get("error"):
        message = (data.get("error") or {}).get("message", "")
        raise EngineError(f"answer {status or 'failed'}{': ' + message if message else ''}")
    text, cites, results, fetched = [], [], [], []
    for item in data.get("output") or []:
        kind = item.get("type")
        if kind == "search_results":
            results += [{"url": r["url"], "title": r.get("title", "")} for r in item.get("results") or [] if r.get("url")]
        elif kind == "fetch_url_results":
            fetched += [{"url": r["url"], "title": r.get("title", "")} for r in item.get("contents") or [] if r.get("url")]
        elif kind == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    text.append(part.get("text", ""))
                    cites += [{"url": a["url"], "title": a.get("title", "")}
                              for a in part.get("annotations") or [] if a.get("url")]
    answer = "\n".join(text).strip() or (data.get("output_text") or "").strip()
    if not answer:
        raise EngineError(f"empty answer (status {status})")
    if not cites:  # answers often cite with [n] markers that point at the search results, in order
        numbers = dict.fromkeys(int(n) for n in re.findall(r"\[(\d{1,3})\]", answer))
        cites = [results[n - 1] for n in numbers if 1 <= n <= len(results)]
    cites = dedupe_citations(cites)
    return {"text": answer, "citations": cites, "retrieved": dedupe_citations(results + fetched + cites),
            "finish": status or "completed"}


def _parse_sonar(data: dict) -> dict:
    choice = (data.get("choices") or [{}])[0]
    text = ((choice.get("message") or {}).get("content") or "").strip()
    finish = choice.get("finish_reason")
    if finish == "length":
        raise EngineError("answer cut off (finish_reason length)")
    if not text:
        raise EngineError(f"empty answer (finish_reason {finish})")
    retrieved = [{"url": s["url"], "title": s.get("title", "")} for s in data.get("search_results") or [] if s.get("url")]
    cites = [{"url": u, "title": ""} for u in data.get("citations") or [] if u] or list(retrieved)
    cites = dedupe_citations(cites)
    return {"text": text, "citations": cites, "retrieved": dedupe_citations(retrieved + cites), "finish": finish or "stop"}


def ask_perplexity(prompt: str, model: str, key: str, country: str, post=post_json, api: str = "agent",
                   effort: str | None = "fast") -> dict:
    return parse_perplexity(post(*build_perplexity(prompt, model, key, country, api, effort)))


ENGINE_FUNCS = {"openai": ask_openai, "anthropic": ask_anthropic, "gemini": ask_gemini, "perplexity": ask_perplexity}


def saving_post(directory: str, folder: str, tag: str):
    """A post_json that also saves each raw JSON reply (never the request, which holds the key)."""
    counter = itertools.count(1)

    def post(url: str, headers: dict, body: dict) -> dict:
        data = post_json(url, headers, body)
        path = os.path.join(directory, folder, f"{tag}_{next(counter)}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return data
    return post


def live_ask(job: dict, save_raw: str | None = None) -> dict:
    """Ask one real engine. `job` holds engine, prompt, info (engine config), key, country, tag."""
    engine, info = job["engine"], job["info"]
    post = saving_post(save_raw, engine, job["tag"]) if save_raw else post_json
    opts = {k: info[k] for k in ENGINE_OPTIONS.get(engine, ()) if k in info}
    return ENGINE_FUNCS[engine](job["prompt"], info.get("model", ""), job["key"], job["country"], post=post, **opts)


# ------------------------------------------------------------------- --extract

EXTRACT_SCHEMA = {"type": "object", "properties": {"businesses": {"type": "array", "items": {"type": "string"}}},
                  "required": ["businesses"], "additionalProperties": False}


def build_extract(question: str, answer: str, key: str, model: str = EXTRACT_MODEL) -> tuple[str, dict, dict]:
    prompt = ("Below is an answer an AI assistant gave to a customer's question.\n\n"
              f"Question: {question}\n\nAnswer:\n{answer}\n\n"
              "List every business, store, brand or company the answer names as an option, in the order "
              "they first appear, written exactly as in the answer. Reply with a JSON object whose "
              '"businesses" field is that list (an empty list if there are none).')
    body = {"model": model, "max_tokens": 2000,  # room for thinking, which counts against max_tokens
            "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": EXTRACT_SCHEMA}},
            "messages": [{"role": "user", "content": prompt}]}
    return "https://api.anthropic.com/v1/messages", {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}, body


def _loads_lenient(raw: str):
    """JSON from a model reply: the whole text, else the first {"businesses": ...} object or list of strings in it."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    decoder, found = json.JSONDecoder(), []
    for m in re.finditer(r"[\[{]", raw):
        try:
            found.append(decoder.raw_decode(raw, m.start())[0])
        except json.JSONDecodeError:
            continue
    for value in found:
        if isinstance(value, dict) and "businesses" in value:
            return value
    for value in found:
        if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            return value
    raise EngineError(f"extract reply had no list of names: {raw[:120]!r}")


def parse_extract(data: dict) -> list[str]:
    stop = data.get("stop_reason")
    if stop in ("max_tokens", "refusal", "pause_turn"):
        raise EngineError(f"extract failed (stop_reason {stop})")
    raw = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text").strip()
    if not raw:
        raise EngineError("extract returned no text")
    value = _loads_lenient(raw)
    names = value.get("businesses") if isinstance(value, dict) else value
    if not isinstance(names, list):
        raise EngineError(f"extract reply had no list of names: {raw[:120]!r}")
    return list(dict.fromkeys(n.strip() for n in names if isinstance(n, str) and n.strip()))


def extract_businesses(question: str, answer: str, key: str, post=post_json) -> list[str]:
    """Ask a small, cheap model which businesses an answer names, in order."""
    return parse_extract(post(*build_extract(question, answer, key)))


# --------------------------------------------------------------------------- demo

def ask_demo(job: dict, biz: dict, competitors: list[str]) -> dict:
    """Fake but realistic answers so the pipeline and report can be tested for free."""
    prompt, engine = job["prompt"], job["engine"]
    rnd = random.Random(hashlib.md5(f"{prompt}|{engine}|{job['run']}".encode()).hexdigest())
    pool = competitors or ["Northside Supplies", "OfficePro", "Paper & Co", "Metro Stationery", "BlueLine Office"]
    names = rnd.sample(pool, k=min(3, len(pool)))
    is_brand = biz["name"] in prompt or any(a in prompt for a in biz["aliases"])
    if is_brand or rnd.random() < 0.35:
        names.insert(rnd.randint(0, len(names)), biz["name"])
    he = bool(HEBREW.search(prompt))
    lines = [f"{i}. {n} - {'אפשרות טובה עם מבחר רחב.' if he else 'a solid option with a wide selection.'}"
             for i, n in enumerate(names, 1)]
    text = ("הנה כמה אפשרויות:\n" if he else "Here are a few options:\n") + "\n".join(lines)
    domains = ["zap.co.il", "b144.co.il", "facebook.com", "wikipedia.org", "easy.co.il", "google.com"]
    picked = rnd.sample(domains, 5)
    retrieved = [{"url": f"https://{d}/page{rnd.randint(1, 99)}", "title": d} for d in picked]
    cites = retrieved[:3]
    own = f"https://www.{biz['domain']}/" if biz["domain"] else ""
    if own and rnd.random() < (0.6 if is_brand else 0.15):
        cites.append({"url": own, "title": biz["name"]})
    elif own and rnd.random() < 0.3:
        retrieved.append({"url": own, "title": biz["name"]})
    return {"text": text, "citations": cites, "retrieved": dedupe_citations(retrieved + cites), "finish": "demo"}


def demo_extract(text: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"^\s*\d+\.\s+(.+?)\s+-\s", text, re.M)]


# ---------------------------------------------------------------------- analysis

QUOTES = str.maketrans({"״": '"', "“": '"', "”": '"', "„": '"',   # ״ “ ” „
                        "׳": "'", "‘": "'", "’": "'",                 # ׳ ‘ ’
                        "־": "-",                                               # ־ (maqaf)
                        "‎": None, "‏": None})                             # LTR/RTL marks
MD_LINK = re.compile(r"\[([^\]\n]*)\]\((?:[^()\s]|\([^()\s]*\))*(?:\s+\"[^\"\n]*\")?\)")
MD_REF_DEF = re.compile(r"^[ \t]*\[[^\]\n]+\]:[ \t]*\S+.*$", re.M)
HEBREW_PREFIXES = "ובכלמשה"


def clean_text(text: str) -> str:
    """Text as a reader sees it: Hebrew quote marks normalised and markdown link targets removed."""
    text = (text or "").translate(QUOTES)
    return MD_REF_DEF.sub("", MD_LINK.sub(r"\1", text))


def dedupe_citations(cites: list[dict]) -> list[dict]:
    seen, out = set(), []
    for c in cites:
        if c.get("url") not in seen:
            seen.add(c.get("url"))
            out.append(c)
    return out


def clean_host(host: str) -> str:
    return (host or "").strip().lower().rstrip(".").removeprefix("www.")


def looks_like_domain(text: str) -> bool:
    return bool(re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", (text or "").strip().lower()))


def parse_site(value: str) -> tuple[str, str]:
    """(host, path) from a domain or URL in the config or an answer; host without www., path without '/'."""
    value = (value or "").strip()
    if not value:
        return "", ""
    parsed = urlparse(value if "://" in value else "//" + value)
    return clean_host(parsed.hostname or ""), parsed.path.rstrip("/").lower()


def is_own(url: str, own: tuple[str, str]) -> bool:
    """Is this URL (or bare domain) the business's own site? Subdomains count; a configured path must match."""
    host, path = own
    if not host or not url:
        return False
    h, p = parse_site(url)
    if h != host and not h.endswith("." + host):
        return False
    return not path or p == path or p.startswith(path + "/")


def source_url(cite: dict) -> str:
    return cite.get("resolved_url") or cite.get("url") or cite.get("domain") or cite.get("title", "")


def domain_of(cite: dict) -> str:
    return cite.get("domain") or parse_site(source_url(cite))[0] or clean_host(cite.get("title", ""))


def cite_is_own(cite: dict, own: tuple[str, str]) -> bool:
    return is_own(source_url(cite), own) or (not own[1] and is_own(cite.get("domain", ""), own))


def name_patterns(biz: dict) -> list[re.Pattern]:
    """Hebrew names may carry a glued prefix (ב/ל/ה/ו/מ/ש/כ) but not run into other Hebrew letters;
    Latin names need non-alphanumeric edges, so 'לClasserica' matches but 'Classericas' doesn't."""
    pats = []
    for n in [biz["name"], *biz.get("aliases", [])]:
        n = n.translate(QUOTES).strip()
        if not n:
            continue
        esc = re.escape(n).replace(r"\ ", r"[\s\-]?").replace(r"\-", r"[\s\-]?")
        if HEBREW.search(n):
            pats.append(re.compile(rf"(?<![֐-׿])(?:[{HEBREW_PREFIXES}]{{1,3}})?{esc}(?![֐-׿])"))
        else:
            pats.append(re.compile(rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])", re.I))
    host, path = biz.get("own") or parse_site(biz.get("domain", ""))
    if host:
        pats.append(re.compile(rf"(?<![A-Za-z0-9\-])(?:www\.)?{re.escape(host + path)}(?![A-Za-z0-9\-]|\.[A-Za-z0-9])", re.I))
    return pats


def first_mention(text: str, pats: list[re.Pattern]) -> int | None:
    text = clean_text(text)
    hits = [m.start() for p in pats if (m := p.search(text))]
    return min(hits) if hits else None


LIST_ITEM = re.compile(r"^(?P<indent>[ \t]*)(?P<head>#{1,6}[ \t]*)?(?:\*\*|__)?(?:(?P<num>\d{1,3})[.)]|(?P<bullet>[-*•+]))"
                       r"(?:\*\*|__)?[ \t]+(?P<body>\S.*)$")
TABLE_SEP = re.compile(r"^\|?[\s:|-]*-[\s:|-]*\|?$")
SOURCES_HEADING = re.compile(r"^(?:#{1,6}\s*)?(?:\*\*|__)?(?:sources|references|citations|מקורות|הפניות|ציטוטים)"
                             r"(?:\*\*|__)?\s*:?\s*(?:\*\*|__)?$", re.I)


def list_rank(text: str, pats: list[re.Pattern]) -> int | None:
    """The business's position in the first list or table that names it, if the answer has one.
    Numbered items use their own number; bullets and table rows count from 1 in each new list.
    Sub-items are skipped, and a closing "Sources" list doesn't count."""
    lines = clean_text(text).splitlines()
    top = kind = None        # indent and kind ("num"/"bullet") of the current list's top level
    count = 0                # top-level bullets seen in the current list
    row = None               # data rows seen in the current table
    i = 0
    while i < len(lines):
        line, s = lines[i], lines[i].strip()
        i += 1
        if SOURCES_HEADING.match(s):
            break
        if s.startswith("|"):
            if row is None:
                row = 0
                if i < len(lines) and TABLE_SEP.match(lines[i].strip()):
                    i += 1           # the first row was a header; skip it and the separator
                    continue
            if TABLE_SEP.match(s):
                continue
            row += 1
            if first_mention(s, pats) is not None:
                return row
            continue
        row = None
        if not s:
            continue
        m = LIST_ITEM.match(line)
        indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
        if m:
            this_kind = "num" if m["num"] else "bullet"
            if top is not None and indent > top:
                continue             # sub-item
            if top is None or indent < top or this_kind != kind:
                top, kind, count = indent, this_kind, 0
            count += 1
            rank = int(m["num"]) if m["num"] else count
            if first_mention(m["body"].replace("*", "").replace("#", ""), pats) is not None:
                return rank
        elif top is not None and indent <= top:
            top = kind = None        # an ordinary paragraph or heading ends the list
    return None


def _lead_name(body: str) -> str:
    """The name at the start of a list item: the bold part, else the text before ' - ' or ':'."""
    body = body.strip()
    bold = re.match(r"\*\*(.+?)\*\*|__(.+?)__", body)
    lead = (bold.group(1) or bold.group(2)) if bold else re.split(r"\s+[-–—]\s+|:\s|\s\(|,\s", body, 1)[0]
    lead = re.sub(r"\[\d{1,3}\]", "", lead).strip(" *_#.:-–—")
    return lead if 1 < len(lead) <= 60 and len(lead.split()) <= 6 and "?" not in lead else ""


def simple_names(text: str) -> list[str]:
    """Free, local stand-in for --extract: the lead name of each top-level list item or table row.
    Uses the same list and table patterns as list_rank; plain prose yields nothing."""
    names, header = [], True
    for line in clean_text(text).splitlines():
        s = line.strip()
        if SOURCES_HEADING.match(s):
            break
        if s.startswith("|"):
            if TABLE_SEP.match(s):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if header:          # first row of a table is its header
                header = False
                continue
            name = next((_lead_name(c) for c in cells if c and not re.fullmatch(r"#?\d{1,3}\.?", c)), "")
            if name:
                names.append(name)
            continue
        header = True
        m = LIST_ITEM.match(line)
        if m and not m["indent"]:
            name = _lead_name(m["body"])
            if name:
                names.append(name)
    return list(dict.fromkeys(names))


def analyze_answer(ans: dict, prompt: dict, engine: str, run: int, biz: dict, pats: list[re.Pattern],
                   comp_pats: dict, named: list[str] | None) -> dict:
    """Everything measured about one answer."""
    text, own = ans["text"], biz["own"]
    others = {n for n in (named or []) if first_mention(n, pats) is None}
    others |= {c for c, cp in comp_pats.items() if first_mention(text, cp) is not None}
    return {
        "prompt": prompt["text"], "type": prompt.get("type", "discovery"), "engine": engine, "run": run,
        "mentioned": first_mention(text, pats) is not None,
        "own_cited": any(cite_is_own(c, own) for c in ans["citations"]),
        "own_retrieved": any(cite_is_own(c, own) for c in ans["retrieved"]),
        "rank": list_rank(text, pats),  # position in a list in the answer
        "named_order": (next((i for i, n in enumerate(named, 1) if first_mention(n, pats) is not None), None)
                        if named is not None else None),  # position among all businesses named (--extract)
        "named": named, "others": sorted(others),
        "cited_domains": [domain_of(c) for c in ans["citations"]],
        "retrieved_domains": [domain_of(c) for c in ans["retrieved"]],
        "citations": ans["citations"], "retrieved": ans["retrieved"],
        "text": text, "finish": ans.get("finish"), "warnings": ans.get("warnings", []), "error": None,
    }


def error_row(prompt: dict, engine: str, run: int, error: str) -> dict:
    return {"prompt": prompt["text"], "type": prompt.get("type", "discovery"), "engine": engine, "run": run,
            "mentioned": None, "own_cited": None, "own_retrieved": None, "rank": None, "named_order": None,
            "named": None, "others": [], "cited_domains": [], "retrieved_domains": [], "citations": [],
            "retrieved": [], "text": "", "finish": None, "warnings": [], "error": error}


# -------------------------------------------------------------------------- run

def run_all(cfg: dict, keys: dict[str, str], ask, runs: int, workers: int = 4, extract=None,
            on_result=None, progress: bool = True) -> tuple[list[dict], dict]:
    """Ask every question `runs` times on every engine that has a key.

    keys:      engine -> API key; engines without a key are skipped.
    ask:       ask(job) -> answer dict; job holds engine, prompt, run, tag, info, key, country.
    extract:   optional extract(question, answer_text, tag) -> names, for --extract.
    on_result: called with each finished result row as it arrives (used to append to the JSONL file).
    progress:  print 'n/N answers collected' (the CLI); False for servers and background threads.
    """
    biz, country = cfg["business"], cfg["business"].get("country", "")
    active = {n: dict(e) for n, e in cfg["engines"].items() if keys.get(n)}
    pats = name_patterns(biz)
    comp_pats = {c: name_patterns({"name": c, "aliases": [], "domain": ""}) for c in cfg["competitors"]}
    limits = {n: threading.BoundedSemaphore(max(1, int(e.get("max_concurrency", DEFAULT_MAX_CONCURRENCY))))
              for n, e in active.items()}
    extract_limit = threading.BoundedSemaphore(EXTRACT_MAX_CONCURRENCY)

    def work(qi: int, p: dict, eng: str, run: int) -> dict:
        started = time.time()
        job = {"engine": eng, "prompt": p["text"], "run": run, "tag": f"q{qi + 1:02d}_run{run + 1}",
               "info": active[eng], "key": keys[eng], "country": country}
        try:
            with limits[eng]:
                ans = ask(job)
            if not (ans.get("text") or "").strip():
                raise EngineError("empty answer")
            ans = {**ans, "citations": ans.get("citations") or []}
            ans["retrieved"] = dedupe_citations((ans.get("retrieved") or []) + ans["citations"])
        except Exception as exc:  # keep going; failed calls are reported, not counted as "not mentioned"
            row = error_row(p, eng, run, f"{type(exc).__name__}: {exc}"[:400])
            row["seconds"] = round(time.time() - started, 1)
            return row
        named, extract_error = None, None
        if extract:
            try:
                with extract_limit:
                    named = extract(p["text"], ans["text"], f"{eng}_{job['tag']}")
            except Exception as exc:
                extract_error = f"{type(exc).__name__}: {exc}"[:300]
        row = analyze_answer(ans, p, eng, run, biz, pats, comp_pats, named)
        if extract_error:
            row["warnings"] = row["warnings"] + [f"--extract failed: {extract_error}"]
        row["seconds"] = round(time.time() - started, 1)
        return row

    jobs = [(qi, p, eng, r) for qi, p in enumerate(cfg["prompts"]) for eng in active for r in range(runs)]
    results = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(work, *j) for j in jobs]
        for i, fut in enumerate(as_completed(futures), 1):
            row = fut.result()
            results.append(row)
            if on_result:
                on_result(row)
            if progress:
                print(f"\r  {i}/{len(jobs)} answers collected", end="", flush=True)
    if progress:
        print()
    order = {(p["text"], e, r): i for i, (_, p, e, r) in enumerate(jobs)}
    results.sort(key=lambda x: order[(x["prompt"], x["engine"], x["run"])])
    return results, active


def summarize(results: list[dict], cfg: dict, active: dict) -> dict:
    ok = [r for r in results if not r["error"]]
    rate = lambda rows: (sum(bool(r["mentioned"]) for r in rows), len(rows))  # noqa: E731
    s = {
        "total": len(ok), "mentioned": sum(bool(r["mentioned"]) for r in ok),
        "own_cited": sum(bool(r["own_cited"]) for r in ok),
        "own_retrieved": sum(bool(r["own_retrieved"]) for r in ok),
        "by_engine": {e: rate([r for r in ok if r["engine"] == e]) for e in active},
        "failed_by_engine": {e: sum(1 for r in results if r["error"] and r["engine"] == e) for e in active},
        "by_type": {t: rate([r for r in ok if r["type"] == t]) for t in ("brand", "discovery")},
        "by_prompt": {p["text"]: {"type": p.get("type", "discovery"),
                                  **{e: rate([r for r in ok if r["prompt"] == p["text"] and r["engine"] == e])
                                     for e in active}} for p in cfg["prompts"]},
        "domains": Counter(d for r in ok for d in set(r["cited_domains"]) if d).most_common(12),
        "retrieved_domains": Counter(d for r in ok for d in set(r["retrieved_domains"]) if d).most_common(12),
        "others": Counter(n for r in ok for n in r["others"]).most_common(10),
        "ranks": [r["rank"] for r in ok if r["rank"]],
        "named_orders": [r["named_order"] for r in ok if r.get("named_order")],
        "errors": [r for r in results if r["error"]],
    }
    s["recommendations"] = recommend(s, cfg, active)
    return s


def pct(m: int, n: int) -> int:
    return round(100 * m / n) if n else 0


def engine_rate(s: dict, e: str) -> str:
    """'45%', '45% (2 failed)' or 'n/a (8 failed)' for an engine whose calls all failed."""
    (m, n), failed = s["by_engine"][e], s["failed_by_engine"].get(e, 0)
    if not n:
        return f"n/a ({failed} failed)" if failed else "n/a"
    return f"{pct(m, n)}%" + (f" ({failed} failed)" if failed else "")


def recommend(s: dict, cfg: dict, active: dict) -> list[dict]:
    biz, recs = cfg["business"], []
    generic = {"google.com", "vertexaisearch.cloud.google.com", "bing.com", "youtube.com"}
    third_party = [d for d, _ in s["domains"] if not is_own(d, biz["own"]) and d not in generic][:4]
    bm, bn = s["by_type"]["brand"]
    dm, dn = s["by_type"]["discovery"]
    if bn and pct(bm, bn) < 50:
        recs.append({"title": "Make sure AI assistants know who you are",
            "body": f"When asked about {biz['name']} by name, they recognized you in only {bm} of {bn} answers. "
                    "Use the same business name everywhere: your website, Google Business Profile, directories "
                    "and social pages. If you use names in two languages, show both together on your site, "
                    "for example in the page title and About page."})
    if dn and pct(dm, dn) < 30:
        recs.append({"title": "Get mentioned where AI assistants look",
            "body": f"When people asked for a recommendation, you came up in {dm} of {dn} answers. "
                    + (f"The answers leaned most on {', '.join(third_party)}. Getting listed, reviewed or "
                       "written about on those sites is the most direct way in. " if third_party else "")
                    + "Also add pages to your website that answer these exact questions."})
    if s["total"] and pct(s["own_cited"], s["total"]) < 20:
        found = (f" The AI looked at your site in {s['own_retrieved']} answers but cited it in only "
                 f"{s['own_cited']}, so it found you but didn't find what it needed there."
                 if s["own_retrieved"] > s["own_cited"] else "")
        recs.append({"title": "Give AI assistants a reason to cite your website",
            "body": f"Your website was cited as a source in {s['own_cited']} of {s['total']} answers.{found} "
                    "Run the site audit (geo_audit.py) and fix what it flags, especially readable text, "
                    "business details and FAQ content."})
    rates = {e: pct(*v) for e, v in s["by_engine"].items() if v[1]}
    if len(rates) > 1:
        best = max(rates.values())
        for e, r in rates.items():
            if best - r >= 40:
                hint = {"gemini": "Gemini leans on Google, so a complete Google Business Profile matters most there.",
                        "openai": "ChatGPT's search draws on Bing among other sources, so check Bing Places and "
                                  "Bing Webmaster Tools.",
                        "perplexity": "Perplexity favors pages that answer questions directly and well-known "
                                      "directories and forums."}.get(e, "")
                recs.append({"title": f"You're much less visible on {active[e]['label']}",
                             "body": f"{active[e]['label']} mentioned you in {r}% of answers, versus {best}% "
                                     f"on your best engine. {hint}".strip()})
    if s["others"]:
        names = ", ".join(n for n, _ in s["others"][:5])
        recs.append({"title": "Study who gets recommended instead",
                     "body": f"The names that came up most were {names}. Look at where they're listed and what "
                             "their websites say that yours doesn't."})
    if not recs and s["total"]:
        recs.append({"title": "Strong visibility. Keep watching it",
                     "body": "AI assistants know you and recommend you. Re-run this check monthly, since answers change."})
    if not s["total"]:
        recs.append({"title": "No answers to measure yet",
                     "body": "Every call failed, so there is nothing to measure. Check the errors listed in the report."})
    return recs


def per_answer_cost(engine: str, level: str = "typical") -> float:
    """Estimated dollars for one answer from `engine` (or "extract"), at level "typical" or "high",
    from PRICE_ASSUMPTIONS: tokens in and out plus web searches."""
    p = PRICE_ASSUMPTIONS[engine]
    u = p[level]
    return u["in"] * p["usd_per_m_in"] / 1e6 + u["out"] * p["usd_per_m_out"] / 1e6 + u["searches"] * p["usd_per_search"]


def estimate_cost(cfg: dict, engines: list[str], runs: int, extract: bool) -> dict:
    """Rough dollar range for a run, from PRICE_ASSUMPTIONS. Returns per-row and total (typical, high)."""
    answers = len(cfg["prompts"]) * runs
    rows = {}
    for e in engines:
        p = PRICE_ASSUMPTIONS.get(e)
        if p:
            rows[e] = {"calls": answers, "typical": answers * per_answer_cost(e, "typical"),
                       "high": answers * per_answer_cost(e, "high"), "assumed_model": p["model"]}
    if extract:
        p, calls = PRICE_ASSUMPTIONS["extract"], answers * len(engines)
        rows["extract"] = {"calls": calls, "typical": calls * per_answer_cost("extract", "typical"),
                           "high": calls * per_answer_cost("extract", "high"), "assumed_model": p["model"]}
    return {"rows": rows, "typical": sum(r["typical"] for r in rows.values()),
            "high": sum(r["high"] for r in rows.values())}


# ------------------------------------------------------------------------ output

def print_estimate(est: dict, cfg: dict) -> None:
    print(f"Estimated cost: about ${est['typical']:.2f}, possibly up to ${est['high']:.2f}. This is a rough guess "
          f"from the price table in geo_visibility.py (prices checked {PRICES_CHECKED}); the real cost depends "
          "on answer length and how many searches each engine runs.")
    for e, row in est["rows"].items():
        info = cfg["engines"].get(e, {})
        label = "--extract" if e == "extract" else info.get("label", e)
        model = EXTRACT_MODEL if e == "extract" else model_label(e, info)
        note = (f" (priced as {row['assumed_model']})"
                if e != "extract" and row["assumed_model"] and info.get("model") != row["assumed_model"] else "")
        print(f"  {label} ({model}): ${row['typical']:.2f} to ${row['high']:.2f} for {row['calls']} calls{note}")


def print_summary(s: dict, cfg: dict, active: dict) -> None:
    name = cfg["business"]["name"]
    print(f"\nAI visibility for {name}: mentioned in {s['mentioned']} of {s['total']} answers "
          f"({pct(s['mentioned'], s['total'])}%), website cited in {s['own_cited']} "
          f"(and looked at in {s['own_retrieved']}).")
    for t, label in (("brand", "Asked about you by name"), ("discovery", "Asked for a recommendation")):
        m, n = s["by_type"][t]
        if n:
            print(f"  {label}: {m}/{n} ({pct(m, n)}%)")
    print("  By engine: " + ", ".join(f"{active[e]['label']} {engine_rate(s, e)}" for e in s["by_engine"]))
    if s["domains"]:
        print("  Top cited sources: " + ", ".join(f"{d} ({c})" for d, c in s["domains"][:6]))
    if s["errors"]:
        print(f"  {len(s['errors'])} call(s) failed and aren't counted, e.g. "
              f"{s['errors'][0]['engine']}: {s['errors'][0]['error'][:160]}")
    print("\nWhat to do next")
    for i, r in enumerate(s["recommendations"], 1):
        print(f" {i}. {r['title']}\n    {r['body']}")
    print()


def render_html(results: list[dict], s: dict, cfg: dict, active: dict, demo: bool, now: dt.datetime | None = None) -> str:
    e = html.escape
    biz = cfg["business"]
    now = now or dt.datetime.now()
    bdi = lambda t: f"<bdi>{e(t)}</bdi>"  # noqa: E731

    dot_rows = []
    for eng, info in active.items():
        dots = "".join(
            f'<span class="dot {"err" if r["error"] else "hit" if r["mentioned"] else "miss"}'
            f'{" own" if r["own_cited"] else ""}" title="{e(r["prompt"])}"></span>'
            for r in results if r["engine"] == eng)
        m, n = s["by_engine"][eng]
        rate = f"{m}/{n}" if n else "n/a"
        failed = s["failed_by_engine"].get(eng, 0)
        rate += f" ({failed} failed)" if failed else ""
        dot_rows.append(f'<div class="dot-row"><span class="eng">{e(info["label"])}</span>'
                        f'<span class="dots">{dots}</span><span class="rate">{e(rate)}</span></div>')

    bm, bn = s["by_type"]["brand"]
    dm, dn = s["by_type"]["discovery"]
    split = []
    if bn:
        split.append(f"Asked about you by name, they recognized you <strong>{bm} of {bn}</strong> times.")
    if dn:
        split.append(f"Asked for a recommendation, they suggested you <strong>{dm} of {dn}</strong> times.")
    if s["ranks"]:
        split.append(f"When an answer listed options and you were on the list, your average position was "
                     f"#{sum(s['ranks']) / len(s['ranks']):.1f} ({len(s['ranks'])} answers).")
    if s["named_orders"]:
        split.append(f"Counting every business each answer named, you were on average the "
                     f"#{sum(s['named_orders']) / len(s['named_orders']):.1f} one named.")
    if s["total"]:
        split.append(f"Your website was cited in <strong>{s['own_cited']}</strong> answers and looked at "
                     f"(retrieved but not necessarily cited) in {s['own_retrieved']}.")

    recs = "".join(f"<li><h3>{e(r['title'])}</h3><p>{e(r['body'])}</p></li>" for r in s["recommendations"])
    rows = []
    for q, info in s["by_prompt"].items():
        chips = []
        for x in active:
            m, n = info[x]
            cls = "na" if not n else "good" if m == n else "some" if m else "none"
            chips.append(f'<span class="chip {cls}">{e(active[x]["label"])} {f"{m}/{n}" if n else "n/a"}</span>')
        kind = "Asked about you by name" if info["type"] == "brand" else "Asked for a recommendation"
        rows.append(f'<li><p dir="auto" class="q">{e(q)}</p><p class="kind">{kind}</p>'
                    f'<div class="chips">{"".join(chips)}</div></li>')

    def bars(items: list) -> str:
        top = items[0][1] if items else 1
        out = []
        for d, c in items:
            own = is_own(d, biz["own"])
            out.append(f'<li><span class="d">{e(d)}{" (your site)" if own else ""}</span>'
                       f'<span class="bar"><i style="width:{round(100 * c / top)}%"{" class=own" if own else ""}></i></span>'
                       f'<span class="c">{c}</span></li>')
        return "".join(out)

    domains, retrieved = bars(s["domains"]), bars(s["retrieved_domains"])
    others = "".join(f'<li><bdi>{e(n)}</bdi> <span class="muted">{c} answer{"s" if c != 1 else ""}</span></li>'
                     for n, c in s["others"])

    answers = []
    for q in s["by_prompt"]:
        items = []
        for r in (x for x in results if x["prompt"] == q):
            status = "Error" if r["error"] else ("Mentioned you" if r["mentioned"] else "Didn’t mention you")
            if r["rank"]:
                status += f", #{r['rank']} in a list"
            cited = ", ".join(dict.fromkeys(r["cited_domains"])) or "none"
            extra = len(set(r["retrieved_domains"]) - set(r["cited_domains"]))
            body = e(r["error"]) if r["error"] else e(r["text"][:1500]) + ("…" if len(r["text"]) > 1500 else "")
            warn = "".join(f'<p class="small">Note: {e(w)}</p>' for w in r.get("warnings") or [])
            items.append(f'<div class="ans"><p class="ans-head"><strong>{e(active[r["engine"]]["label"])}</strong>, '
                         f'run {r["run"] + 1}: {status}</p><p dir="auto" class="ans-text">{body}</p>'
                         f'<p class="small">Sources cited: {e(cited)}'
                         f'{f" (plus {extra} more looked at)" if extra else ""}</p>{warn}</div>')
        answers.append(f'<details><summary dir="auto">{e(q)}</summary>{"".join(items)}</details>')

    models = ", ".join(f"{i['label']} ({model_label(n, i)})" for n, i in active.items())
    demo_note = ('<p class="demo">Demo data. These answers are made up to test the report. '
                 'Run without <span style="white-space:nowrap">--demo</span> for real results.</p>') if demo else ""

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>AI visibility for {e(biz['name'])}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg: #EEF2F3; --surface: #FFFFFF; --ink: #18232E; --muted: #56636F; --line: #D3DCE1;
    --found: #1F7A5A; --partial: #B7791F; --missing: #B5432F;
    --found-soft: #E2F0EA; --partial-soft: #F7ECD9; --missing-soft: #F6E2DE; --partial-ink: #85560F;
    color-scheme: light;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0F161C; --surface: #172129; --ink: #E5ECEF; --muted: #9BA9B4; --line: #2B3843;
      --found: #52C49C; --partial: #E3AC50; --missing: #F07D66;
      --found-soft: #17332A; --partial-soft: #352A16; --missing-soft: #3A201B; --partial-ink: #E3AC50;
      color-scheme: dark;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: var(--bg); color: var(--ink);
    font: 17px/1.55 "Atkinson Hyperlegible", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    padding: env(safe-area-inset-top, 0px) 0 env(safe-area-inset-bottom, 0px); }}
  main {{ max-width: 46rem; margin: 0 auto; padding: 2.5rem 1.25rem 4rem; }}
  .site {{ display: flex; flex-wrap: wrap; justify-content: space-between; gap: .25rem 1rem; color: var(--muted); font-size: .95rem; }}
  h1 {{ font-size: clamp(1.75rem, 5.5vw, 2.5rem); line-height: 1.15; letter-spacing: -0.01em; margin: 1.25rem 0 1.5rem; max-width: 22ch; }}
  .demo {{ background: var(--partial-soft); color: var(--ink); border-left: 4px solid var(--partial); padding: .6rem .9rem; border-radius: 6px; }}
  .dot-row {{ display: grid; grid-template-columns: 6.5rem 1fr auto; align-items: center; gap: .75rem; padding: .45rem 0; border-top: 1px solid var(--line); }}
  .dot-row:last-child {{ border-bottom: 1px solid var(--line); }}
  .eng {{ font-weight: 700; }}
  .rate {{ color: var(--muted); font-variant-numeric: tabular-nums; }}
  .dots {{ display: flex; flex-wrap: wrap; gap: 5px; }}
  .dot {{ width: 15px; height: 15px; border-radius: 50%; display: inline-block; position: relative; }}
  .dot.hit {{ background: var(--found); }}
  .dot.miss {{ box-shadow: inset 0 0 0 2px var(--missing); background: var(--missing-soft); }}
  .dot.err {{ box-shadow: inset 0 0 0 2px var(--muted); background: transparent; opacity: .5; }}
  .dot.own::after {{ content: ""; position: absolute; inset: 4.5px; border-radius: 50%; background: var(--surface); }}
  .legend {{ display: flex; flex-wrap: wrap; gap: .4rem 1.2rem; margin: .8rem 0 0; font-size: .92rem; color: var(--muted); }}
  .legend span {{ display: inline-flex; align-items: center; gap: .4rem; }}
  .split {{ margin: 1.5rem 0 0; font-size: 1.05rem; }}
  .split p {{ margin: .3rem 0; }}
  h2 {{ font-size: 1.35rem; margin: 3rem 0 .75rem; }}
  ol.recs {{ padding-left: 1.6rem; margin: 0; }}
  ol.recs > li {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 1rem 1.2rem; margin-bottom: .8rem; }}
  ol.recs > li::marker {{ font-weight: 700; color: var(--muted); }}
  ol.recs h3 {{ font-size: 1.06rem; margin: 0 0 .3rem; }}
  ol.recs p {{ margin: 0; }}
  ul.qs {{ list-style: none; padding: 0; margin: 0; }}
  ul.qs li {{ border-top: 1px solid var(--line); padding: .75rem 0; }}
  ul.qs li:last-child {{ border-bottom: 1px solid var(--line); }}
  .q {{ margin: 0; text-align: start; font-weight: 700; }}
  .kind {{ margin: .15rem 0 .5rem; color: var(--muted); font-size: .88rem; }}
  .chips {{ display: flex; flex-wrap: wrap; gap: .35rem; }}
  .chip {{ font-size: .85rem; padding: .1rem .6rem; border-radius: 999px; font-variant-numeric: tabular-nums; }}
  .chip.good {{ background: var(--found-soft); color: var(--found); }}
  .chip.some {{ background: var(--partial-soft); color: var(--partial-ink); }}
  .chip.none {{ background: var(--missing-soft); color: var(--missing); }}
  .chip.na {{ background: transparent; color: var(--muted); box-shadow: inset 0 0 0 1px var(--line); }}
  ul.domains {{ list-style: none; padding: 0; margin: 0; }}
  ul.domains li {{ display: grid; grid-template-columns: minmax(7rem, 12rem) 1fr 2rem; gap: .75rem; align-items: center; padding: .35rem 0; }}
  .d {{ overflow-wrap: anywhere; }}
  .bar {{ height: 10px; background: var(--line); border-radius: 5px; overflow: hidden; }}
  .bar i {{ display: block; height: 100%; background: var(--muted); border-radius: 5px; }}
  .bar i.own {{ background: var(--found); }}
  .c {{ text-align: right; color: var(--muted); font-variant-numeric: tabular-nums; }}
  ul.others {{ padding-left: 1.2rem; }}
  .muted, .small {{ color: var(--muted); }}
  .small {{ font-size: .88rem; margin: .3rem 0 0; }}
  details {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: .8rem 1rem; margin-bottom: .6rem; }}
  summary {{ cursor: pointer; font-weight: 700; }}
  summary:focus-visible {{ outline: 3px solid var(--found); outline-offset: 2px; border-radius: 4px; }}
  .ans {{ border-top: 1px solid var(--line); margin-top: .8rem; padding-top: .7rem; }}
  .ans-head {{ margin: 0; }}
  .ans-text {{ white-space: pre-wrap; margin: .35rem 0 0; font-size: .93rem; text-align: start; }}
  footer {{ margin-top: 2.5rem; color: var(--muted); font-size: .9rem; }}
</style>
</head>
<body>
<main>
  <div class="site"><span>{e(biz.get('domain') or '')}</span><span>Checked {now.strftime('%B %d, %Y')}</span></div>
  <h1>AI assistants mentioned {bdi(biz['name'])} in {s['mentioned']} of {s['total']} answers.</h1>
  {demo_note}
  <div role="img" aria-label="Each dot is one answer. {s['mentioned']} of {s['total']} mentioned the business.">{''.join(dot_rows)}</div>
  <div class="legend">
    <span><i class="dot hit"></i>Mentioned you</span>
    <span><i class="dot miss"></i>Didn’t mention you</span>
    <span><i class="dot hit own"></i>Also cited your website</span>
    <span><i class="dot err"></i>Call failed (not counted)</span>
  </div>
  <div class="split">{''.join(f'<p>{x}</p>' for x in split)}</div>

  <h2>What to do next</h2>
  <ol class="recs">{recs}</ol>

  <h2>Questions we asked</h2>
  <ul class="qs">{''.join(rows)}</ul>

  <h2>Sources AI cited</h2>
  {f'<ul class="domains">{domains}</ul>' if domains else '<p class="muted">No sources were cited.</p>'}

  {f'<h2>Sources AI looked at</h2><p class="small">Everything the engines retrieved while searching, cited or not. Engines report this differently, so compare it within an engine rather than across engines.</p><ul class="domains">{retrieved}</ul>' if retrieved else ''}

  {f'<h2>Businesses AI named</h2><ul class="others">{others}</ul>' if others else ''}

  <h2>Every answer</h2>
  {''.join(answers)}
  {f'<p class="small">{len(s["errors"])} call(s) failed and aren’t counted above.</p>' if s['errors'] else ''}

  <footer>Asked with web search turned on: {e(models)}. Answers from these APIs are close to, but not the same as, what people see in the apps, and they change over time.</footer>
</main>
</body>
</html>
"""


# --------------------------------------------------------------------------- main

def _utf8_stdio() -> None:
    """Hebrew in the summary must not crash a Windows console or a redirected cp1252 stdout."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, io.UnsupportedOperation):
            pass


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Check whether AI assistants mention a business (GEO visibility).")
    ap.add_argument("config", help="business config JSON (see classerica.json)")
    ap.add_argument("--demo", action="store_true", help="use fake answers (free) to test the pipeline")
    ap.add_argument("--runs", type=int, help="times to ask each question per engine (default from config)")
    ap.add_argument("--workers", type=int, default=4, help="parallel requests in total (default 4)")
    ap.add_argument("--extract", action="store_true",
                    help="use a small Claude model to list the businesses named in each answer (needs ANTHROPIC_API_KEY)")
    ap.add_argument("--yes", action="store_true", help="skip the cost confirmation (required when there's no terminal)")
    ap.add_argument("--html", help="HTML report path (default: <config>_visibility.html)")
    ap.add_argument("--json", help="JSON results path (default: <config>_visibility.json)")
    ap.add_argument("--jsonl", help="file each answer is appended to as it arrives (default: <config>_visibility.jsonl)")
    ap.add_argument("--save-raw", metavar="DIR", help="save the raw JSON of every API response under DIR/<engine>/")
    return ap.parse_args(argv)


def confirm(prompt: str) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        sys.exit("No terminal to confirm the cost. Re-run with --yes to go ahead.")
    try:
        return input(prompt).strip().lower() == "y"
    except EOFError:
        return False


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    args = parse_args(argv)
    try:
        cfg = load_config(args.config)
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"Couldn't read the config {args.config}: {exc}")
    runs = args.runs if args.runs is not None else cfg["runs_per_prompt"]
    if not isinstance(runs, int) or isinstance(runs, bool) or runs < 1:
        sys.exit(f"--runs must be a whole number of 1 or more (got {runs!r}).")
    if args.workers < 1:
        sys.exit(f"--workers must be 1 or more (got {args.workers}).")

    biz = cfg["business"]
    if args.demo:
        keys = {n: "demo" for n in cfg["engines"]}
        ask = lambda job: ask_demo(job, biz, cfg["competitors"])  # noqa: E731
    else:
        keys = {n: os.environ.get(e["key_env"], "") for n, e in cfg["engines"].items()}
        keys = {n: k for n, k in keys.items() if k}
        ask = lambda job: live_ask(job, args.save_raw)  # noqa: E731
    if not keys:
        sys.exit("No API keys found. Set at least one of: "
                 + ", ".join(e["key_env"] for e in cfg["engines"].values()) + "  (or use --demo)")

    extract = None
    if args.extract:
        if args.demo:
            extract = lambda q, a, tag: demo_extract(a)  # noqa: E731
        elif os.environ.get("ANTHROPIC_API_KEY"):
            extract_key = os.environ["ANTHROPIC_API_KEY"]

            def extract(question: str, answer: str, tag: str) -> list[str]:
                post = saving_post(args.save_raw, "extract", tag) if args.save_raw else post_json
                return extract_businesses(question, answer, extract_key, post=post)
        else:
            print("WARNING: --extract needs ANTHROPIC_API_KEY, which isn't set. The run will go ahead without it: "
                  "the 'Businesses AI named' section will only show competitors listed in the config.")

    n = len(cfg["prompts"]) * len(keys) * runs
    print(f"{len(cfg['prompts'])} questions x {len(keys)} engines x {runs} runs = {n} answers"
          + (" (demo, free)" if args.demo else ""))
    skipped = [e["label"] for name, e in cfg["engines"].items() if name not in keys]
    if skipped:
        print(f"Skipping (no API key): {', '.join(skipped)}")
    if not args.demo:
        print_estimate(estimate_cost(cfg, list(keys), runs, extract is not None), cfg)
        if not args.yes and not confirm("Each answer is a paid API call with web search. Continue? [y/N] "):
            sys.exit("Cancelled.")

    base = os.path.splitext(os.path.basename(args.config))[0]
    html_path = args.html or base + "_visibility.html"
    json_path = args.json or base + "_visibility.json"
    jsonl_path = args.jsonl or base + "_visibility.jsonl"
    run_id = dt.datetime.now().isoformat(timespec="seconds")
    with open(jsonl_path, "a", encoding="utf-8") as jsonl:
        def on_result(row: dict) -> None:  # saved as each answer arrives, so a crash later loses nothing
            jsonl.write(json.dumps({"run_id": run_id, "demo": args.demo, **row}, ensure_ascii=False) + "\n")
            jsonl.flush()
        results, active = run_all(cfg, keys, ask, runs, args.workers, extract, on_result)

    summary = summarize(results, cfg, active)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(render_html(results, summary, cfg, active, args.demo))
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "demo": args.demo,
                   "engines": {n: {"label": i["label"], "model": model_label(n, i)} for n, i in active.items()},
                   "summary": {k: v for k, v in summary.items() if k != "errors"}, "results": results},
                  f, indent=2, ensure_ascii=False, default=list)
    print_summary(summary, cfg, active)
    print(f"HTML report saved to {html_path}")
    print(f"JSON results saved to {json_path} (answers also appended to {jsonl_path})")
    if args.save_raw and not args.demo:
        print(f"Raw API responses saved under {args.save_raw}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
