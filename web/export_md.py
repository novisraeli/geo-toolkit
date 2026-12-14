"""Markdown export of an API v1 analysis for OTHER AI AGENTS: an agent that implements the fixes on the site, or
one that writes content for it. Not a pretty report (that's web/export_report.py): a predictable structure, stable
ids, copy-exact snippets and a verifiable "Done when" check per insight.

    render_markdown(analysis, lang=None) -> str     # the dict GET /api/v1/analyses/{id} returns (docs/API.md)
    python -m web.export_md <analysis.json | folder>... --out <dir> [--lang he|en]
    GET /api/v1/analyses/{id}?format=md   (or the header Accept: text/markdown)

Layout: YAML front matter (key facts, scores, status and demo flags; every value is a one-line JSON literal, so
both YAML parsers and a line-by-line json.loads read it), "## Instructions for agents", "## Status" (only when the
analysis failed, isn't finished, the site couldn't be read or a sample site was read), "## Insights" (one ### per
insight, in priority order), "## Checks", "## AI presence", "## AI plan". Headings, field names, ids and fixed
values are English in both languages; the texts follow `lang` (our own sentences) and the analysis's language.

Safety: any text from the analysis can carry words from the analysed site or from AI answers, so it only appears
in `>` quote blocks (escaped: no HTML, no code fences, no headings, links or images), in code spans (fenced with
more backticks than the text has) or in fenced code blocks (snippets, copy-exact, the fence longer than any
backtick run inside). Control and bidi-override characters are dropped, and front matter values are single-line
JSON strings, so a value can't end the front matter. Output is deterministic: no clock, only the analysis's times."""

from __future__ import annotations

import argparse
import glob
import json
import math
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .export_md_text import CATEGORY, CATEGORY_BY_SOURCE, DONE, DONE_ALIAS, LANG_NAMES, TEXT

FORMAT, FORMAT_VERSION = "geo-toolkit/insights-md", 1
LANGS = ("he", "en")
PROBLEM_KINDS = ("placeholder", "challenge", "blocked", "unreachable")      # sections.geo.problem.kind
UNREADABLE = ("challenge", "blocked", "unreachable")
VIEW_BOTS = ("OAI-SearchBot", "ClaudeBot", "PerplexityBot")                # the crawlers the audit visits as
ID_RE = re.compile(r"[a-z][a-z0-9_]*:[a-z0-9_]+")                          # insight ids: geo:schema
WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")                   # ids, enums, codes: needs_key, b2b
HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}\.)+[A-Za-z0-9-]{2,63}")

# ------------------------------------------------------------------ neutralising text from the analysis
_DROP = {cp: None for cp in (0x200B, 0x2060, 0xFEFF, *range(0x202A, 0x202F), *range(0x2066, 0x206A))}
_BREAKS = re.compile(r"\r\n?|[  \x85\x0b\x0c]")
_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ud800-\udfff￾￿]")
_INLINE = re.compile(r"[\\`<]|!\[|\]\(")
_NUMBERED = re.compile(r"(\d{1,9})([.)])")


def clean(v) -> str:
    """Text with \\n line breaks only; control, zero-width and bidi-override characters removed."""
    s = "" if v is None else v if isinstance(v, str) else str(v)
    return _CONTROL.sub("", _BREAKS.sub("\n", s).translate(_DROP)).replace("\t", " ")


def one_line(v) -> str:
    return " ".join(clean(v).split())


def _esc(line: str) -> str:
    """Escape what could turn quoted text into Markdown structure: backslashes, backticks (code), '<' (HTML,
    comments, autolinks), '![' (images) and '](' (links); then a block marker at the start of the line
    (#, >, -, +, *, =, _, ~, |, [, '1.' ...) so it can't make a heading, list, rule, fence or link definition."""
    line = _INLINE.sub(lambda m: "!\\[" if m.group() == "![" else "\\](" if m.group() == "](" else "\\" + m.group(),
                       line)
    m = _NUMBERED.match(line)
    if m:
        return m.group(1) + "\\" + line[m.end(1):]
    return "\\" + line if line[:1] in "#>=+-*_~|[" else line


def inline(v) -> str:
    """One line of escaped text, for use inside a quote block."""
    return _esc(one_line(v))


def quote(v) -> list[str]:
    """Analysis text as a `>` quote block, line by line (blank lines kept as '>'). [] when empty."""
    out, gap = [], False
    for raw in clean(v).split("\n"):
        line = raw.strip()
        if not line:
            gap = bool(out)
            continue
        if gap:
            out.append(">")
        out.append("> " + _esc(line))
        gap = False
    return out


def span(v, *, limit: int = 0, table: bool = False) -> str:
    """A code span that holds any text literally: the fence is longer than every backtick run inside. '' when empty."""
    s = one_line(v)
    if limit and len(s) > limit:
        s = s[:limit - 1].rstrip() + "…"
    if not s:
        return ""
    fence = "`" * (max(map(len, re.findall(r"`+", s)), default=0) + 1)
    if s[0] == "`" or s[-1] == "`":
        s = f" {s} "
    if table:
        s = s.replace("|", "\\|")
    return fence + s + fence


def code_block(code: str, info: str) -> list[str]:
    """A fenced block with the code unaltered: the snippet is exactly the text between the opening fence line
    and the line break before the closing fence."""
    fence = "`" * max(3, max(map(len, re.findall(r"`+", code)), default=0) + 1)
    return [fence + info, code, fence]


def val(v) -> str:
    """A value in a key/value line: null, a number, a boolean, a safe word as it is, else a code span."""
    if v is None or v == "":
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v) if math.isfinite(v) else "null"
    s = one_line(v)
    return s if WORD_RE.fullmatch(s) else span(s) or "null"


def ident(v) -> str:
    s = one_line(v)
    return s if ID_RE.fullmatch(s) else span(s) or "null"


def yv(v) -> str:
    """A YAML value that is also a JSON literal; strings are single-line, double-quoted."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return json.dumps(v) if math.isfinite(v) else "null"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(yv(x) for x in v) + "]"
    return json.dumps(one_line(v), ensure_ascii=False)


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _l(v) -> list:
    return v if isinstance(v, list) else []


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _http(url) -> str:
    s = one_line(url)
    try:
        parts = urlsplit(s)
        return s if parts.scheme in ("http", "https") and parts.hostname else ""
    except ValueError:
        return ""


# ------------------------------------------------------------------ the analysis, read once
class Doc:
    """The analysis plus the language choices and the facts several parts of the document use."""

    def __init__(self, analysis: dict, lang: str | None):
        a = self.a = analysis if isinstance(analysis, dict) else {}
        self.data_lang = a.get("lang") if a.get("lang") in LANGS else "he"
        self.lang = lang if lang in LANGS else self.data_lang
        self.sections, self.business = _d(a.get("sections")), _d(a.get("business"))
        self.meta = _d(a.get("meta"))
        self.flags = _d(self.meta.get("demo_flags"))
        self.geo, self.seo = _d(self.sections.get("geo")), _d(self.sections.get("seo"))
        self.problem = _d(self.geo.get("problem"))
        self.kind = one_line(self.problem.get("kind"))
        items = [i for i in _l(a.get("insights")) if isinstance(i, dict)]
        pos = {id(i): n for n, i in enumerate(items, 1)}
        prio = lambda i: _num(i.get("priority")) if _num(i.get("priority")) is not None else pos[id(i)]  # noqa: E731
        self.insights = sorted(items, key=lambda i: (prio(i), pos[id(i)]))
        self.home = _http(a.get("final_url")) or _http(a.get("url"))
        host = (urlsplit(self.home).hostname or "") if self.home else ""
        domain = one_line(self.business.get("domain"))
        self.domain = domain if HOST_RE.fullmatch(domain) else host.removeprefix("www.")
        self.host = host or self.domain
        self.scheme = urlsplit(self.home).scheme if self.home else "https"

    def t(self, key: str, **kw) -> str:
        s = TEXT[self.lang][key]
        return s.format(**kw) if kw else s

    @property
    def site(self) -> str:
        """The site's name in our own sentences: the domain, or a code span when it isn't a plain host name."""
        if HOST_RE.fullmatch(self.domain or ""):
            return self.domain
        return span(self.a.get("url") or self.a.get("id")) or "?"


# ------------------------------------------------------------------ front matter
def _flow(v) -> str:
    if isinstance(v, dict):
        return "{" + ", ".join(f"{json.dumps(str(k))}: {_flow(x)}" for k, x in v.items()) + "}"
    return yv(v)


def _yaml(pairs: dict, indent: int = 0) -> list[str]:
    out = []
    for k, v in pairs.items():
        if isinstance(v, dict) and v and indent == 0:
            out += [f"{k}:", *_yaml(v, indent + 2)]
        else:
            out.append(f"{' ' * indent}{k}: {_flow(v)}")
    return out


def _sec(s: dict) -> dict:
    return {"status": one_line(s.get("status")) or None, "reason": one_line(s.get("reason")) or None}


def front_matter(doc: Doc) -> list[str]:
    a, b, geo = doc.a, doc.business, doc.geo
    scores, err = _d(a.get("scores")), _d(a.get("error"))
    ai = _d(scores.get("ai_presence"))
    platform = _d(b.get("platform")) or _d(geo.get("platform"))
    profile = _d(geo.get("profile"))
    flags = {k: bool(doc.flags.get(k)) for k in ("site", "pagespeed", "ai_presence", "ai_plan")}
    demo_ids = [one_line(i.get("id")) for i in doc.insights if i.get("demo")]
    pairs = {
        "format": FORMAT, "format_version": FORMAT_VERSION, "id": a.get("id"), "status": a.get("status"),
        "url": a.get("url"), "final_url": a.get("final_url"), "analysed_at": a.get("created_at"),
        "updated_at": a.get("updated_at"), "api_version": doc.meta.get("api_version"),
        "result_version": _num(doc.meta.get("result_version")), "lang": doc.lang, "analysis_lang": doc.data_lang,
        "business": {
            "name": b.get("name"), "name_he": b.get("name_he"), "name_en": b.get("name_en"),
            "type": b.get("profile") or profile.get("id"), "type_label": b.get("profile_label") or profile.get("label"),
            "type_source": profile.get("source"), "category": b.get("category"), "city": b.get("city"),
            "country": b.get("country"), "phone": b.get("phone"), "email": b.get("email"),
            "domain": b.get("domain") or doc.domain or None, "platform": platform.get("id"),
            "platform_name": platform.get("name"), "seo_plugin": platform.get("seo_plugin")},
        "scores": {"geo": _num(scores.get("geo")), "seo": _num(scores.get("seo")),
                   "ai_presence": {"mention_rate": _num(ai.get("mention_rate")), "verdict": ai.get("verdict"),
                                   "demo": bool(ai.get("demo"))} if ai else None},
        "status_flags": {
            "finished": a.get("status") in ("done", "error"), "analysis_failed": a.get("status") == "error",
            "problem": doc.kind or None, "unreadable": doc.kind in UNREADABLE, "bot_wall": doc.kind == "challenge",
            "blocked": doc.kind == "blocked", "unreachable": doc.kind == "unreachable",
            "placeholder": doc.kind == "placeholder", "geo_score_null": _num(scores.get("geo")) is None,
            "seo_score_null": _num(scores.get("seo")) is None},
        "error": {"code": err.get("code"), "message": err.get("message")} if err else None,
        "sections": {"geo": _sec(geo), "seo": _sec(doc.seo), "pagespeed": _sec(_d(doc.seo.get("pagespeed"))),
                     "ai_presence": _sec(_d(doc.sections.get("ai_presence"))),
                     "ai_plan": _sec(_d(doc.sections.get("ai_plan")))},
        "demo": {"any": any(flags.values()) or bool(demo_ids), **flags, "insight_ids": demo_ids},
        "insights": {"count": len(doc.insights), "ids": [one_line(i.get("id")) for i in doc.insights]},
    }
    return ["---", *_yaml(pairs), "---", ""]


# ------------------------------------------------------------------ title, instructions, status
def head(doc: Doc) -> list[str]:
    pre = [doc.t("pre_what", site=doc.site), doc.t("pre_order"), doc.t("pre_ids"), doc.t("pre_untrusted"),
           doc.t("pre_demo"), doc.t("pre_snippet"), doc.t("pre_done"),
           doc.t("pre_lang", data_language=LANG_NAMES[doc.lang][doc.data_lang])]
    return [f"# {doc.t('doc_title', site=doc.site)}", "", "## Instructions for agents", "",
            *[f"- {p}" for p in pre], ""]


def status(doc: Doc) -> list[str]:
    a, out = doc.a, []
    if doc.flags.get("site"):
        out += [f"**{doc.t('demo_site')}**", ""]
    if a.get("status") == "error":
        err = _d(a.get("error"))
        out += [doc.t("st_failed", code=val(err.get("code") or "failed")), "", *quote(err.get("message")), ""]
    elif a.get("status") not in ("done", "error"):
        out += [doc.t("st_not_done", status=val(a.get("status"))), ""]
    if doc.problem:
        key = "pk_" + doc.kind if doc.kind in PROBLEM_KINDS else "pk_other"
        out += [f"- problem: {val(doc.kind)}", "", doc.t(key), "", doc.t("problem_says"), "",
                *quote(doc.problem.get("message")), ""]
    return ["## Status", "", *out] if out else []


# ------------------------------------------------------------------ insights
def snippet_tag(sn: dict) -> str:
    """The fence's language tag: html for <script>/<meta> code, json for bare JSON-LD, markdown for llms.txt."""
    kind, start = one_line(sn.get("type")), str(sn.get("code") or "").lstrip()[:1]
    if kind in ("json-ld", "meta") and start == "<":
        return "html"
    if kind == "json-ld" and start in ("{", "["):
        return "json"
    return "markdown" if kind == "llms.txt" else "text"


def _jsonld_facts(code: str) -> tuple[str, str]:
    """(@type, name) of the first object in a JSON-LD snippet, or ('', '')."""
    m = re.search(r"<script[^>]*>(.*?)</script>", code, re.S | re.I)
    try:
        data = json.loads(m.group(1) if m else code)
    except ValueError:
        return "", ""
    if isinstance(data, dict) and isinstance(data.get("@graph"), list):
        data = data["@graph"]
    if isinstance(data, list):
        data = next((x for x in data if isinstance(x, dict)), {})
    if not isinstance(data, dict):
        return "", ""
    kind = data.get("@type")
    kind = kind[0] if isinstance(kind, list) and kind else kind
    return (kind if isinstance(kind, str) else ""), (data["name"] if isinstance(data.get("name"), str) else "")


def done_values(doc: Doc) -> dict:
    """The placeholders of the 'Done when' sentences, as safe Markdown (code spans) or our own fallback words."""
    fb, b = DONE[doc.lang], doc.business
    base = f"{doc.scheme}://{doc.host}" if doc.host else ""
    names = [span(n) for n in dict.fromkeys(one_line(b.get(k)) for k in ("name_he", "name_en", "name")) if n]
    crawlers = [c for c in _l(doc.geo.get("crawlers")) if isinstance(c, dict) and c.get("kind") == "search"
                and one_line(c.get("bot"))]
    blocked = [c for c in crawlers if c.get("allowed") is False]
    sources = _l(_d(doc.sections.get("ai_presence")).get("sources"))
    sites = [span(s.get("domain")) for s in sources if isinstance(s, dict) and not s.get("own")
             and one_line(s.get("domain"))][:4]
    phone, city = one_line(b.get("phone")), one_line(b.get("city"))
    return {"home": span(doc.home or base + "/"), "http_home": span(f"http://{doc.host}/"),
            "domain": span(doc.domain or doc.host) or fb["fb_name"],
            "robots_url": span(base + "/robots.txt"), "sitemap_url": span(base + "/sitemap.xml"),
            "llms_url": span(base + "/llms.txt"), "name": names[0] if names else fb["fb_name"],
            "names": " / ".join(names[:2]) or fb["fb_name"], "type": fb["fb_type"],
            "bots": ", ".join(span(c["bot"]) for c in blocked or crawlers) or fb["fb_bots"],
            "phone": " " + span(phone) if phone else "", "city": f" ({span(city)})" if city else "",
            "sites": ", ".join(sites) or fb["fb_sites"]}


def done_lines(doc: Doc, i: dict, values: dict) -> list[str]:
    iid = one_line(i.get("id"))
    source = one_line(i.get("source")) or iid.split(":")[0]
    key = DONE_ALIAS.get(iid, iid)
    table = DONE[doc.lang]
    template = table.get(key) if ":" in key else None
    template = template or table.get("generic:" + source) or table["generic"]
    v = {**values, "check": span(iid.split(":", 1)[-1]) or "null"}
    if key == "geo:crawler_view":
        v["bots"] = ", ".join(span(bot) for bot in VIEW_BOTS)
    if key == "geo:schema":
        kind, name = _jsonld_facts(str(_d(i.get("snippet")).get("code") or ""))
        v["type"] = span(kind) or v["type"]
        v["name"] = span(name) or v["name"]
    return [f"- {template.format(**v)}", f"- {doc.t('rerun', id=ident(iid))}"]


def insight(doc: Doc, n: int, i: dict, values: dict) -> list[str]:
    iid, source = one_line(i.get("id")), one_line(i.get("source"))
    prio = _num(i.get("priority"))
    prio = n if prio is None else prio
    related = ", ".join(ident(r) for r in _l(i.get("related"))) or "none"
    out = [f"### {prio}. {ident(iid)}", ""]
    if i.get("demo"):
        out += [f"**{doc.t('ins_demo')}**", ""]
    out += [f"- id: {ident(iid)}", f"- source: {val(source)}", f"- priority: {val(prio)}",
            f"- impact: {val(i.get('impact'))}", f"- effort: {val(i.get('effort'))}",
            f"- category: {CATEGORY.get(iid) or CATEGORY_BY_SOURCE.get(source, 'other')}",
            f"- status: {val(i.get('status'))}", f"- rank_score: {val(_num(i.get('rank_score')))}",
            f"- related: {related}", f"- demo: {val(bool(i.get('demo')))}",
            f"- title: {span(i.get('title')) or 'null'}", ""]
    for label, key in (("What we found", "evidence"), ("Why it matters", "why")):
        if quote(i.get(key)):
            out += [f"#### {label}", "", *quote(i.get(key)), ""]
    steps = [s for s in (i.get("how"), *_l(i.get("where_to_put"))) if one_line(s)]
    if steps:
        out += ["#### Steps", "", *[f"> {k}. {inline(s)}" for k, s in enumerate(steps, 1)], ""]
    sn = _d(i.get("snippet"))
    if isinstance(sn.get("code"), str) and sn["code"]:
        out += ["#### Snippet", "", f"- type: {val(sn.get('type'))}", f"- language: {val(sn.get('language'))}",
                f"- dir: {val(sn.get('dir'))}", "", *code_block(sn["code"], snippet_tag(sn)), ""]
    return out + ["#### Done when", "", *done_lines(doc, i, values), ""]


def insights(doc: Doc) -> list[str]:
    n = len(doc.insights)
    intro = doc.t("ins_none") if not n else doc.t("ins_count_one") if n == 1 else doc.t("ins_count", n=n)
    out, values = ["## Insights", "", intro, ""], done_values(doc)
    for k, i in enumerate(doc.insights, 1):
        out += insight(doc, k, i, values)
    return out


# ------------------------------------------------------------------ checks
CHECK_ID_RE = re.compile(r"[a-z0-9_]{1,64}")
LAB_KEYS = ("lcp_ms", "cls", "tbt_ms", "fcp_ms", "si_ms")
FIELD_KEYS = ("lcp_ms", "cls", "inp_ms")


def cell(v, limit: int = 0) -> str:
    """A table cell: a number, a boolean or a safe word as it is, any other text as a table-safe code span."""
    if v is None or isinstance(v, (bool, int, float)):
        return val(v)
    s = one_line(v)
    return s if WORD_RE.fullmatch(s) else span(s, limit=limit, table=True)


def table(head: tuple, rows: list[list[str]]) -> list[str]:
    if not rows:
        return []
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(r) + " |" for r in rows),
            ""]


def section_lines(doc: Doc, s: dict, *, score: bool = False) -> list[str]:
    st = one_line(s.get("status")) or None
    out = [f"- status: {val(st)}", f"- reason: {val(s.get('reason'))}"]
    if score:
        out.append(f"- score: {val(_num(s.get('score')))}")
    out.append("")
    if st != "done" and quote(s.get("message")):
        out += [*quote(s.get("message")), ""]
    return out


def check_rows(checks, *, group: bool = False) -> list[list[str]]:
    rows = []
    for c in checks:
        if not isinstance(c, dict):
            continue
        cid = one_line(c.get("id"))
        st = cell(c.get("status")) + (" (less_relevant)" if c.get("less_relevant") else "")
        rows.append([cid if CHECK_ID_RE.fullmatch(cid) else span(cid, table=True), *([cell(c.get("group"))] if group
                     else []), st, val(_num(c.get("weight"))), span(c.get("found"), limit=240, table=True)])
    return rows


def pagespeed(doc: Doc) -> list[str]:
    ps = _d(doc.seo.get("pagespeed"))
    out = ["### PageSpeed", ""]
    if doc.flags.get("pagespeed"):
        out += [f"**{doc.t('demo_pagespeed')}**", ""]
    st = one_line(ps.get("status")) or None
    out += [f"- status: {val(st)}", f"- reason: {val(ps.get('reason'))}",
            f"- demo: {val(bool(doc.flags.get('pagespeed')))}"]
    if st != "done":
        return out + ["", *quote(ps.get("message")), ""]
    lab, field = _d(ps.get("lab")), _d(ps.get("field"))
    out += [f"- strategy: {val(ps.get('strategy'))}", f"- performance: {val(_num(ps.get('performance')))}"]
    out += [f"- lab.{k}: {val(_num(lab.get(k)))}" for k in LAB_KEYS if k in lab]
    if field:
        out += [f"- field.scope: {val(field.get('scope'))}", f"- field.overall: {val(field.get('overall'))}"]
        metrics = _d(field.get("metrics"))
        out += [f"- field.{k}: {val(_num(_d(metrics[k]).get('value')))} ({val(_d(metrics[k]).get('category'))})"
                for k in FIELD_KEYS if k in metrics]
    out += [f"- opportunity: {val(o.get('id'))} (kind {val(o.get('kind'))}, savings_ms "
            f"{val(_num(o.get('savings_ms')))})" for o in _l(ps.get("opportunities")) if isinstance(o, dict)]
    return out + [""]


def checks(doc: Doc) -> list[str]:
    geo, seo = doc.geo, doc.seo
    prof, plat = _d(geo.get("profile")), _d(geo.get("platform"))
    out = ["## Checks", "", "### GEO checks", "", *section_lines(doc, geo, score=True)]
    if geo.get("status") == "done":
        out[-1:] = [f"- profile: {val(prof.get('id'))}", f"- profile_source: {val(prof.get('source'))}",
                    f"- platform: {val(plat.get('id'))}", ""]
        out += table(("id", "status", "weight", "finding"), check_rows(_l(geo.get("checks"))))
    out += ["### SEO checks", "", *section_lines(doc, seo, score=True)]
    if seo.get("status") == "done":
        out += table(("id", "group", "status", "weight", "finding"), check_rows(_l(seo.get("checks")), group=True))
    crawlers = [[cell(c.get("bot")), cell(c.get("kind")), val(c.get("allowed") if isinstance(c.get("allowed"), bool)
                 else None), span(c.get("purpose"), table=True), span(c.get("note"), table=True)]
                for c in _l(geo.get("crawlers")) if isinstance(c, dict)]
    if crawlers:
        out += ["### AI crawler access", "", *table(("bot", "kind", "allowed", "purpose", "note"), crawlers)]
    notes = [f"> - {inline(n)}" for n in _l(geo.get("notes")) if one_line(n)]
    if notes:
        out += ["### Notes", "", *notes, ""]
    found = {one_line(c.get("id")): c.get("found") for c in _l(seo.get("checks")) if isinstance(c, dict)}
    pages = [f"- seo:{k}: {span(found[k], limit=400)}" for k in ("robots_meta", "thin_content")
             if one_line(found.get(k))]
    out += ["### Pages scanned", "", doc.t("pages_intro") if pages else doc.t("pages_none"), "", *pages,
            *([""] if pages else [])]
    return out + pagespeed(doc)


# ------------------------------------------------------------------ AI presence and AI plan
def _not_done(s: dict) -> list[str]:
    return ["", *quote(s.get("message")), ""] if quote(s.get("message")) else [""]


def ai_presence(doc: Doc) -> list[str]:
    s = _d(doc.sections.get("ai_presence"))
    st, demo = one_line(s.get("status")) or None, bool(s.get("demo") or doc.flags.get("ai_presence"))
    out = ["## AI presence", "", f"- status: {val(st)}", f"- reason: {val(s.get('reason'))}", f"- demo: {val(demo)}"]
    if st != "done":
        return out + _not_done(s)
    out += [f"- questions_lang: {val(s.get('questions_lang'))}", f"- mention_rate: {val(_num(s.get('mention_rate')))}",
            f"- verdict: {val(s.get('verdict'))}", f"- cost_estimate_usd: {val(_num(s.get('cost_estimate_usd')))}", ""]
    if demo:
        out += [f"**{doc.t('demo_presence')}**", ""]
    if quote(s.get("verdict_text")):
        out += ["### Verdict", "", *quote(s.get("verdict_text")), ""]
    summary = [f"> - {inline(x)}" for x in _l(s.get("summary")) if one_line(x)]
    if summary:
        out += ["### Summary", "", *summary, ""]
    rows = lambda key: [r for r in _l(s.get(key)) if isinstance(r, dict)]  # noqa: E731
    eng_keys = ("asked", "mentioned", "recommended", "discovery_asked", "cited_own_site", "best_rank")
    engines = [[cell(e.get("id")), span(e.get("label"), table=True), *(val(_num(e.get(k))) for k in eng_keys),
                val(e.get("brand_known") if isinstance(e.get("brand_known"), bool) else None),
                val(_num(e.get("errors")))] for e in rows("engines")]
    out += ["### Engines", "", *table(("id", "label", *eng_keys, "brand_known", "errors"), engines)] if engines else []
    comps = [[span(c.get("name"), limit=120, table=True), val(_num(c.get("count")))] for c in rows("competitors")]
    out += ["### Competitors", "", *table(("name", "count"), comps)] if comps else []
    srcs = [[span(x.get("domain"), limit=120, table=True), val(_num(x.get("count"))), val(bool(x.get("own")))]
            for x in rows("sources")]
    out += ["### Sources", "", *table(("domain", "count", "own"), srcs)] if srcs else []
    qs = [[cell(q.get("type")), span(q.get("text"), limit=300, table=True)] for q in rows("questions")]
    out += ["### Questions", "", *table(("type", "text"), qs)] if qs else []
    flags = lambda a, k: val(a.get(k) if isinstance(a.get(k), bool) else None)  # noqa: E731
    answers = [[cell(a.get("engine")), cell(a.get("type")), flags(a, "mentioned"), flags(a, "own_cited"),
                val(_num(a.get("rank"))), flags(a, "error"), span(a.get("question"), limit=200, table=True),
                span(", ".join(one_line(o) for o in _l(a.get("others")) if one_line(o)), limit=200, table=True),
                span(a.get("excerpt"), limit=300, table=True)] for a in rows("answers")]
    head = ("engine", "type", "mentioned", "own_cited", "rank", "error", "question", "others", "excerpt")
    return out + (["### Answers", "", *table(head, answers)] if answers else [])


def ai_plan(doc: Doc) -> list[str]:
    s = _d(doc.sections.get("ai_plan"))
    st, demo = one_line(s.get("status")) or None, bool(s.get("demo") or doc.flags.get("ai_plan"))
    out = ["## AI plan", "", f"- status: {val(st)}", f"- reason: {val(s.get('reason'))}", f"- demo: {val(demo)}"]
    if st != "done":
        return out + _not_done(s)
    plan_lang = s.get("lang") if s.get("lang") in LANGS else None
    out += [f"- lang: {val(plan_lang)}", f"- model: {val(s.get('model'))}",
            f"- cost_usd: {val(_num(s.get('cost_usd')))}", ""]
    if demo:
        out += [f"**{doc.t('demo_plan')}**", ""]
    if plan_lang and plan_lang != doc.data_lang:
        out += [doc.t("plan_lang", plan_language=LANG_NAMES[doc.lang][plan_lang]), ""]
    if quote(s.get("summary")):
        out += ["### Summary", "", *quote(s.get("summary")), ""]
    steps = [x for x in _l(s.get("steps")) if isinstance(x, dict)]
    if steps:
        out += ["### Steps", ""]
    for k, step in enumerate(steps, 1):
        out += [f"#### Step {k}", "", f"- effort: {val(step.get('effort'))}",
                f"- title: {span(step.get('title')) or 'null'}", ""]
        for label in ("why", "how"):
            if quote(step.get(label)):
                out += [f"{label}:", "", *quote(step.get(label)), ""]
    wins = [f"> - {inline(w)}" for w in _l(s.get("quick_wins")) if one_line(w)]
    return out + (["### Quick wins", "", *wins, ""] if wins else [])


def render_markdown(analysis: dict, *, lang: str | None = None) -> str:
    """The analysis as Markdown for AI agents. `lang` ('he' / 'en') sets the language of our own sentences;
    default: the analysis's own `lang` (the analysis texts stay as they are). Same input, same output."""
    doc = Doc(analysis, lang)
    out: list[str] = []
    for part in (front_matter, head, status, insights, checks, ai_presence, ai_plan):
        for line in part(doc):
            if line == "" and (not out or out[-1] == ""):
                continue                              # one blank line between blocks (code is one element)
            out.append(line)
    return "\n".join(out).rstrip("\n") + "\n"


# ------------------------------------------------------------------ files and CLI
def load_analysis(path: Path) -> dict:
    """Read one API v1 analysis JSON; ValueError when it isn't one (e.g. a run log)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"can't read {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("sections"), dict) or "lang" not in data:
        raise ValueError(f"{path} is not an API v1 analysis (no 'lang' / 'sections')")
    return data


def expand_inputs(args: list[str]) -> list[Path]:
    """Files as given; a folder or a wildcard (PowerShell and cmd don't expand them) -> its *.json files, without
    the ones whose name starts with '_' (run logs, not analyses)."""
    out: list[Path] = []
    for arg in args:
        p = Path(arg)
        if p.is_dir():
            found = sorted(p.glob("*.json"))
        elif not p.exists() and any(ch in arg for ch in "*?["):
            found = sorted(Path(x) for x in glob.glob(arg))
        else:
            out.append(p)
            continue
        out += [f for f in found if not f.name.startswith("_")]
    return list(dict.fromkeys(out))


def out_name(src: Path, taken: set[str]) -> str:
    stem = src.name[:-5] if src.name.lower().endswith(".json") else src.name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "analysis"
    name, n = f"{stem}.md", 2
    while name.lower() in taken:
        name, n = f"{stem}-{n}.md", n + 1
    taken.add(name.lower())
    return name


def export(paths: list[Path], out_dir: Path, lang: str | None = None) -> tuple[list[Path], list[str]]:
    """Write one .md per analysis into out_dir. Returns (written files, problems)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written, problems, taken = [], [], set()
    for src in paths:
        try:
            analysis = load_analysis(src)
        except ValueError as e:
            problems.append(str(e))
            continue
        target = out_dir / out_name(Path(src), taken)
        target.write_text(render_markdown(analysis, lang=lang), encoding="utf-8", newline="\n")
        written.append(target)
    return written, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m web.export_md",
                                 description="Export API v1 analysis JSONs as Markdown for AI agents (one .md each).")
    ap.add_argument("inputs", nargs="+", help="analysis JSON files (or a folder / a wildcard: files starting "
                                              "with '_' are skipped)")
    ap.add_argument("--out", required=True, help="output folder (created if missing)")
    ap.add_argument("--lang", choices=LANGS, help="language of our own sentences (default: each analysis's 'lang')")
    args = ap.parse_args(argv)
    paths = expand_inputs(args.inputs)
    if not paths:
        print("No analysis files found.", file=sys.stderr)
        return 2
    written, problems = export(paths, Path(args.out), args.lang)
    for p in written:
        print(p)
    for msg in problems:
        print("skipped: " + msg, file=sys.stderr)
    return 0 if not problems else 1 if written else 2


if __name__ == "__main__":
    sys.exit(main())
