#!/usr/bin/env python3
"""
GEO Visibility Checker - proof of concept
=========================================
Asks AI assistants (ChatGPT, Claude, Gemini, Perplexity) the questions real
customers ask, with web search turned on, and measures whether a business gets
mentioned, whether its website gets cited, and which sources and competitors
the AI relies on instead.

Setup:
    pip install requests
    export OPENAI_API_KEY=...       # any engines you have keys for;
    export ANTHROPIC_API_KEY=...    # engines without a key are skipped
    export GEMINI_API_KEY=...
    export PERPLEXITY_API_KEY=...

Usage:
    python geo_visibility.py classerica.json              # real run (asks before spending)
    python geo_visibility.py classerica.json --demo       # fake answers, free, for testing
    python geo_visibility.py classerica.json --runs 3 --extract --yes

Notes:
    - API answers approximate what people see in the chat apps; they aren't identical.
    - AI answers vary between runs, so each question is asked several times.
    - Model names change often. Check the "engines" section of your config.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests

TIMEOUT = 120
HEBREW = re.compile(r"[\u0590-\u05FF]")

DEFAULT_ENGINES = {
    "openai":     {"label": "ChatGPT",    "model": "gpt-5.5",           "key_env": "OPENAI_API_KEY"},
    "anthropic":  {"label": "Claude",     "model": "claude-sonnet-5-5", "key_env": "ANTHROPIC_API_KEY"},
    "gemini":     {"label": "Gemini",     "model": "gemini-3.7-flash",  "key_env": "GEMINI_API_KEY"},
    "perplexity": {"label": "Perplexity", "model": "sonar",             "key_env": "PERPLEXITY_API_KEY"},
}
EXTRACT_MODEL = "claude-haiku-5-5"   # used by --extract to list the businesses named in each answer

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


# ------------------------------------------------------------------------- config

def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    biz = cfg["business"]
    biz.setdefault("aliases", [])
    biz.setdefault("domain", "")
    biz["domain"] = biz["domain"].lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").strip("/")
    cfg.setdefault("competitors", [])
    cfg.setdefault("runs_per_prompt", 2)
    engines = {k: dict(v) for k, v in DEFAULT_ENGINES.items()}
    for name, override in cfg.get("engines", {}).items():
        if override is False:
            engines.pop(name, None)
        elif name in engines:
            engines[name].update(override)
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


# ------------------------------------------------------------------------ engines

def post_json(url: str, headers: dict, body: dict, tries: int = 3) -> dict:
    for attempt in range(tries):
        r = requests.post(url, headers={"Content-Type": "application/json", **headers}, json=body, timeout=TIMEOUT)
        if r.status_code in (429, 500, 502, 503, 529) and attempt < tries - 1:
            time.sleep(2 ** attempt * 3)
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
        return r.json()
    raise RuntimeError("retries exhausted")


def ask_openai(prompt: str, model: str, key: str, country: str) -> dict:
    tool = {"type": "web_search"}
    if country:
        tool["user_location"] = {"type": "approximate", "country": country}
    data = post_json("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"},
                     {"model": model, "input": prompt, "tools": [tool]})
    text, cites = [], []
    for item in data.get("output", []):
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if part.get("type") == "output_text":
                text.append(part.get("text", ""))
                cites += [{"url": a.get("url", ""), "title": a.get("title", "")}
                          for a in part.get("annotations", []) if a.get("type") == "url_citation"]
    return {"text": "\n".join(text), "citations": cites}


def ask_anthropic(prompt: str, model: str, key: str, country: str) -> dict:
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
    if country:
        tool["user_location"] = {"type": "approximate", "country": country}
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    messages = [{"role": "user", "content": prompt}]
    blocks = []
    for _ in range(3):  # a long search turn can pause; send it back to continue
        data = post_json("https://api.anthropic.com/v1/messages", headers,
                         {"model": model, "max_tokens": 2048, "messages": messages, "tools": [tool]})
        blocks += data.get("content", [])
        if data.get("stop_reason") != "pause_turn":
            break
        messages = [messages[0], {"role": "assistant", "content": data["content"]}]
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    cites = [{"url": c.get("url", ""), "title": c.get("title", "")}
             for b in blocks if b.get("type") == "text" for c in (b.get("citations") or [])]
    return {"text": text, "citations": dedupe_citations(cites)}


def ask_gemini(prompt: str, model: str, key: str, country: str) -> dict:
    data = post_json(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                     {"x-goog-api-key": key},
                     {"contents": [{"parts": [{"text": prompt}]}], "tools": [{"google_search": {}}]})
    cand = (data.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
    chunks = cand.get("groundingMetadata", {}).get("groundingChunks", [])
    # Gemini's URIs are redirect links; the title holds the real domain.
    cites = [{"url": c["web"].get("uri", ""), "title": c["web"].get("title", ""),
              "domain": c["web"].get("title", "")} for c in chunks if c.get("web")]
    return {"text": text, "citations": cites}


def ask_perplexity(prompt: str, model: str, key: str, country: str) -> dict:
    headers = {"Authorization": f"Bearer {key}"}
    body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    try:
        data = post_json("https://api.perplexity.ai/v1/sonar", headers, body)
    except RuntimeError as exc:
        if "HTTP 404" not in str(exc):
            raise
        data = post_json("https://api.perplexity.ai/chat/completions", headers, body)
    text = data["choices"][0]["message"]["content"]
    if data.get("search_results"):
        cites = [{"url": s.get("url", ""), "title": s.get("title", "")} for s in data["search_results"]]
    else:
        cites = [{"url": u, "title": ""} for u in data.get("citations", [])]
    return {"text": text, "citations": cites}


ENGINE_FUNCS = {"openai": ask_openai, "anthropic": ask_anthropic, "gemini": ask_gemini, "perplexity": ask_perplexity}


def ask_demo(prompt: str, engine: str, run: int, biz: dict, competitors: list[str]) -> dict:
    """Fake but realistic answers so the pipeline and report can be tested for free."""
    rnd = random.Random(hashlib.md5(f"{prompt}|{engine}|{run}".encode()).hexdigest())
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
    cites = [{"url": f"https://{d}/page{rnd.randint(1, 99)}", "title": d} for d in rnd.sample(domains, 3)]
    if biz["domain"] and rnd.random() < (0.6 if is_brand else 0.15):
        cites.append({"url": f"https://www.{biz['domain']}/", "title": biz["name"]})
    return {"text": text, "citations": cites}


# ---------------------------------------------------------------------- analysis

def dedupe_citations(cites: list[dict]) -> list[dict]:
    seen, out = set(), []
    for c in cites:
        if c["url"] not in seen:
            seen.add(c["url"])
            out.append(c)
    return out


def domain_of(cite: dict) -> str:
    d = cite.get("domain") or urlparse(cite.get("url", "")).netloc or cite.get("title", "")
    return d.lower().removeprefix("www.").strip()


def name_patterns(biz: dict) -> list[re.Pattern]:
    """Hebrew names match anywhere (Hebrew glues prefixes like ב/ל/ה onto words); Latin names need word edges."""
    pats = []
    for n in [biz["name"], *biz["aliases"]]:
        n = n.strip()
        if not n:
            continue
        esc = re.escape(n).replace(r"\ ", r"[\s\-]?")
        pats.append(re.compile(esc if HEBREW.search(n) else rf"(?<![\w]){esc}(?![\w])", re.I))
    if biz["domain"]:
        pats.append(re.compile(re.escape(biz["domain"]), re.I))
    return pats


def first_mention(text: str, pats: list[re.Pattern]) -> int | None:
    hits = [m.start() for p in pats if (m := p.search(text))]
    return min(hits) if hits else None


def extract_businesses(question: str, answer: str, key: str) -> list[str]:
    """Ask a small, cheap model which businesses an answer names, in order."""
    prompt = ("Below is an answer an AI assistant gave to a customer's question.\n\n"
              f"Question: {question}\n\nAnswer:\n{answer[:6000]}\n\n"
              "List every business, store, brand or company the answer names as an option, in the order "
              "they first appear, written exactly as in the answer. Reply with only a JSON array of strings, "
              "or [] if there are none.")
    data = post_json("https://api.anthropic.com/v1/messages", {"x-api-key": key, "anthropic-version": "2023-06-01"},
                     {"model": EXTRACT_MODEL, "max_tokens": 500, "messages": [{"role": "user", "content": prompt}]})
    raw = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    match = re.search(r"\[.*\]", raw, re.S)
    try:
        names = json.loads(match.group()) if match else []
    except json.JSONDecodeError:
        return []
    return [n.strip() for n in names if isinstance(n, str) and n.strip()]


def list_rank(text: str, pats: list[re.Pattern]) -> int | None:
    """Position of the business in a numbered or bulleted list, if the answer has one."""
    items = [ln for ln in text.splitlines() if re.match(r"\s*(?:\d+[.)]|[-*•])\s+", ln)]
    for i, ln in enumerate(items, 1):
        if first_mention(ln, pats) is not None:
            return i
    return None


def demo_extract(text: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"^\s*\d+\.\s+(.+?)\s+-\s", text, re.M)]


# -------------------------------------------------------------------------- run

def run_all(cfg: dict, demo: bool, runs: int, workers: int, extract: bool) -> tuple[list[dict], dict]:
    biz, country = cfg["business"], cfg["business"].get("country", "")
    active = {n: {**e, "key": os.environ.get(e["key_env"], "")} for n, e in cfg["engines"].items()}
    if not demo:
        active = {n: e for n, e in active.items() if e["key"]}
    pats = name_patterns(biz)
    comp_pats = {c: name_patterns({"name": c, "aliases": [], "domain": ""}) for c in cfg["competitors"]}
    extract_key = os.environ.get("ANTHROPIC_API_KEY", "")

    def work(p: dict, eng: str, run: int) -> dict:
        started = time.time()
        error = None
        try:
            ans = (ask_demo(p["text"], eng, run, biz, cfg["competitors"]) if demo else
                   ENGINE_FUNCS[eng](p["text"], active[eng]["model"], active[eng]["key"], country))
        except Exception as exc:  # keep going; failed calls are reported, not fatal
            ans, error = {"text": "", "citations": []}, str(exc)[:300]
        named = []
        if extract and not error and ans["text"]:
            try:
                named = demo_extract(ans["text"]) if demo else (
                    extract_businesses(p["text"], ans["text"], extract_key) if extract_key else [])
            except Exception:
                named = []
        cited = [domain_of(c) for c in ans["citations"]]
        own = bool(biz["domain"]) and any(d == biz["domain"] or d.endswith("." + biz["domain"]) for d in cited)
        rank = next((i for i, n in enumerate(named, 1) if first_mention(n, pats) is not None), None) \
            or list_rank(ans["text"], pats)
        others = {n for n in named if first_mention(n, pats) is None}
        others |= {c for c, cp in comp_pats.items() if first_mention(ans["text"], cp) is not None}
        return {"prompt": p["text"], "type": p.get("type", "discovery"), "engine": eng, "run": run,
                "mentioned": first_mention(ans["text"], pats) is not None, "own_cited": own, "rank": rank,
                "cited_domains": cited, "others": sorted(others), "text": ans["text"],
                "citations": ans["citations"], "error": error, "seconds": round(time.time() - started, 1)}

    jobs = [(p, eng, r) for p in cfg["prompts"] for eng in active for r in range(runs)]
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, *j) for j in jobs]
        for i, fut in enumerate(as_completed(futures), 1):
            results.append(fut.result())
            print(f"\r  {i}/{len(jobs)} answers collected", end="", flush=True)
    print()
    order = {(p["text"], e, r): i for i, (p, e, r) in enumerate(jobs)}
    results.sort(key=lambda x: order[(x["prompt"], x["engine"], x["run"])])
    return results, active


def summarize(results: list[dict], cfg: dict, active: dict) -> dict:
    ok = [r for r in results if not r["error"]]
    rate = lambda rows: (sum(r["mentioned"] for r in rows), len(rows))
    s = {
        "total": len(ok), "mentioned": sum(r["mentioned"] for r in ok),
        "own_cited": sum(r["own_cited"] for r in ok),
        "by_engine": {e: rate([r for r in ok if r["engine"] == e]) for e in active},
        "by_type": {t: rate([r for r in ok if r["type"] == t]) for t in ("brand", "discovery")},
        "by_prompt": {p["text"]: {"type": p.get("type", "discovery"),
                                  **{e: rate([r for r in ok if r["prompt"] == p["text"] and r["engine"] == e])
                                     for e in active}} for p in cfg["prompts"]},
        "domains": Counter(d for r in ok for d in set(r["cited_domains"]) if d).most_common(12),
        "others": Counter(n for r in ok for n in r["others"]).most_common(10),
        "ranks": [r["rank"] for r in ok if r["rank"]],
        "errors": [r for r in results if r["error"]],
    }
    s["recommendations"] = recommend(s, cfg, active)
    return s


def pct(m: int, n: int) -> int:
    return round(100 * m / n) if n else 0


def recommend(s: dict, cfg: dict, active: dict) -> list[dict]:
    biz, recs = cfg["business"], []
    own = biz["domain"]
    generic = {"google.com", "vertexaisearch.cloud.google.com", "bing.com", "youtube.com"}
    third_party = [d for d, _ in s["domains"] if not (own and own in d) and d not in generic][:4]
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
        recs.append({"title": "Give AI assistants a reason to cite your website",
            "body": f"Your website was used as a source in {s['own_cited']} of {s['total']} answers. "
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
    if not recs:
        recs.append({"title": "Strong visibility. Keep watching it",
                     "body": "AI assistants know you and recommend you. Re-run this check monthly, since answers change."})
    return recs


# ------------------------------------------------------------------------ output

def print_summary(s: dict, cfg: dict, active: dict) -> None:
    name = cfg["business"]["name"]
    print(f"\nAI visibility for {name}: mentioned in {s['mentioned']} of {s['total']} answers "
          f"({pct(s['mentioned'], s['total'])}%), website cited in {s['own_cited']}.")
    for t, label in (("brand", "Asked about you by name"), ("discovery", "Asked for a recommendation")):
        m, n = s["by_type"][t]
        if n:
            print(f"  {label}: {m}/{n} ({pct(m, n)}%)")
    print("  By engine: " + ", ".join(f"{active[e]['label']} {pct(*v)}%" for e, v in s["by_engine"].items()))
    if s["domains"]:
        print("  Top sources: " + ", ".join(f"{d} ({c})" for d, c in s["domains"][:6]))
    if s["errors"]:
        print(f"  {len(s['errors'])} call(s) failed, e.g. {s['errors'][0]['engine']}: {s['errors'][0]['error'][:120]}")
    print("\nWhat to do next")
    for i, r in enumerate(s["recommendations"], 1):
        print(f" {i}. {r['title']}\n    {r['body']}")
    print()


def render_html(results: list[dict], s: dict, cfg: dict, active: dict, demo: bool) -> str:
    e = html.escape
    biz = cfg["business"]
    bdi = lambda t: f"<bdi>{e(t)}</bdi>"

    dot_rows = []
    for eng, info in active.items():
        dots = "".join(
            f'<span class="dot {"hit" if r["mentioned"] else "miss"}{" own" if r["own_cited"] else ""}'
            f'{" err" if r["error"] else ""}" title="{e(r["prompt"])}"></span>'
            for r in results if r["engine"] == eng)
        m, n = s["by_engine"][eng]
        dot_rows.append(f'<div class="dot-row"><span class="eng">{e(info["label"])}</span>'
                        f'<span class="dots">{dots}</span><span class="rate">{m}/{n}</span></div>')

    bm, bn = s["by_type"]["brand"]
    dm, dn = s["by_type"]["discovery"]
    split = []
    if bn:
        split.append(f"Asked about you by name, they recognized you <strong>{bm} of {bn}</strong> times.")
    if dn:
        split.append(f"Asked for a recommendation, they suggested you <strong>{dm} of {dn}</strong> times.")
    if s["ranks"]:
        split.append(f"When you were in a list, your average spot was #{sum(s['ranks']) / len(s['ranks']):.1f}.")

    recs = "".join(f"<li><h3>{e(r['title'])}</h3><p>{e(r['body'])}</p></li>" for r in s["recommendations"])
    rows = []
    for q, info in s["by_prompt"].items():
        chips = "".join(
            f'<span class="chip {"good" if info[x][0] and info[x][0] == info[x][1] else "some" if info[x][0] else "none"}">'
            f'{e(active[x]["label"])} {info[x][0]}/{info[x][1]}</span>' for x in active)
        kind = "Asked about you by name" if info["type"] == "brand" else "Asked for a recommendation"
        rows.append(f'<li><p dir="auto" class="q">{e(q)}</p><p class="kind">{kind}</p><div class="chips">{chips}</div></li>')

    top = s["domains"][0][1] if s["domains"] else 1
    domains = "".join(
        f'<li><span class="d">{e(d)}{" (your site)" if biz["domain"] and biz["domain"] in d else ""}</span>'
        f'<span class="bar"><i style="width:{round(100 * c / top)}%"{" class=own" if biz["domain"] and biz["domain"] in d else ""}></i></span>'
        f'<span class="c">{c}</span></li>' for d, c in s["domains"])
    others = "".join(f'<li><bdi>{e(n)}</bdi> <span class="muted">{c} answer{"s" if c != 1 else ""}</span></li>'
                     for n, c in s["others"])

    answers = []
    for q in s["by_prompt"]:
        items = []
        for r in (x for x in results if x["prompt"] == q):
            status = "Error" if r["error"] else ("Mentioned you" if r["mentioned"] else "Didn’t mention you")
            srcs = ", ".join(dict.fromkeys(r["cited_domains"])) or "none"
            body = e(r["error"]) if r["error"] else e(r["text"][:1500]) + ("…" if len(r["text"]) > 1500 else "")
            items.append(f'<div class="ans"><p class="ans-head"><strong>{e(active[r["engine"]]["label"])}</strong>, '
                         f'run {r["run"] + 1}: {status}</p><p dir="auto" class="ans-text">{body}</p>'
                         f'<p class="small">Sources: {e(srcs)}</p></div>')
        answers.append(f'<details><summary dir="auto">{e(q)}</summary>{"".join(items)}</details>')

    models = ", ".join(f"{i['label']} ({i['model']})" for i in active.values())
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
  <div class="site"><span>{e(biz.get('domain') or '')}</span><span>Checked {dt.datetime.now().strftime('%B %d, %Y')}</span></div>
  <h1>AI assistants mentioned {bdi(biz['name'])} in {s['mentioned']} of {s['total']} answers.</h1>
  {demo_note}
  <div role="img" aria-label="Each dot is one answer. {s['mentioned']} of {s['total']} mentioned the business.">{''.join(dot_rows)}</div>
  <div class="legend">
    <span><i class="dot hit"></i>Mentioned you</span>
    <span><i class="dot miss"></i>Didn’t mention you</span>
    <span><i class="dot hit own"></i>Also cited your website</span>
  </div>
  <div class="split">{''.join(f'<p>{x}</p>' for x in split)}</div>

  <h2>What to do next</h2>
  <ol class="recs">{recs}</ol>

  <h2>Questions we asked</h2>
  <ul class="qs">{''.join(rows)}</ul>

  <h2>Sources AI relied on</h2>
  {f'<ul class="domains">{domains}</ul>' if domains else '<p class="muted">No sources were cited.</p>'}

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

def main() -> None:
    ap = argparse.ArgumentParser(description="Check whether AI assistants mention a business (GEO visibility).")
    ap.add_argument("config", help="business config JSON (see classerica.json)")
    ap.add_argument("--demo", action="store_true", help="use fake answers (free) to test the pipeline")
    ap.add_argument("--runs", type=int, help="times to ask each question per engine (default from config)")
    ap.add_argument("--workers", type=int, default=4, help="parallel requests (default 4)")
    ap.add_argument("--extract", action="store_true",
                    help="use a small Claude model to list the businesses named in each answer")
    ap.add_argument("--yes", action="store_true", help="skip the cost confirmation")
    ap.add_argument("--html", help="HTML report path (default: <config>_visibility.html)")
    ap.add_argument("--json", help="also save raw results as JSON")
    args = ap.parse_args()

    cfg = load_config(args.config)
    runs = args.runs or cfg["runs_per_prompt"]
    keys = {n: bool(os.environ.get(e["key_env"])) for n, e in cfg["engines"].items()}
    engines = list(cfg["engines"]) if args.demo else [n for n, has in keys.items() if has]
    if not engines:
        sys.exit("No API keys found. Set at least one of: "
                 + ", ".join(e["key_env"] for e in cfg["engines"].values()) + "  (or use --demo)")
    calls = len(cfg["prompts"]) * len(engines) * runs
    print(f"{len(cfg['prompts'])} questions x {len(engines)} engines x {runs} runs = {calls} answers"
          + (" (demo, free)" if args.demo else ""))
    skipped = [cfg["engines"][n]["label"] for n, has in keys.items() if not has]
    if skipped and not args.demo:
        print(f"Skipping (no API key): {', '.join(skipped)}")
    if not args.demo and not args.yes:
        if input("Each answer is a paid API call with web search. Continue? [y/N] ").strip().lower() != "y":
            sys.exit("Cancelled.")

    results, active = run_all(cfg, args.demo, runs, args.workers, args.extract)
    summary = summarize(results, cfg, active)
    print_summary(summary, cfg, active)

    out = args.html or os.path.splitext(os.path.basename(args.config))[0] + "_visibility.html"
    with open(out, "w", encoding="utf-8") as f:
        f.write(render_html(results, summary, cfg, active, args.demo))
    print(f"HTML report saved to {out}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"summary": {k: v for k, v in summary.items() if k != "errors"}, "results": results},
                      f, indent=2, ensure_ascii=False, default=list)
        print(f"JSON results saved to {args.json}")


if __name__ == "__main__":
    main()
