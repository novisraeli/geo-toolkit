# GEO toolkit API v1

A business's website address goes in; insights on how to become more visible in AI assistants
(ChatGPT, Gemini, Claude, Perplexity, Google AI Overviews) come out, plus SEO checks and a light
"do AI assistants recommend you?" test. Hebrew first, English supported.

- Base path: `/api/v1`. JSON in, JSON out (UTF-8, Hebrew is sent as real characters).
- Interactive reference: `GET /api/v1/docs` (ReDoc). Schema: `GET /api/v1/openapi.json`, also saved as
  [`openapi.json`](openapi.json) in this folder.
- A complete example response to build the UI against, with no server work:
  [`example-analysis.he.json`](example-analysis.he.json) and [`example-analysis.en.json`](example-analysis.en.json),
  also served by `GET /api/v1/example?lang=he|en`.
- The same analysis as Markdown for AI agents ([below](#markdown-for-ai-agents)):
  [`example-analysis.he.md`](example-analysis.he.md) and [`example-analysis.en.md`](example-analysis.en.md).

## Quick start

```
pip install -r requirements.txt
python -m uvicorn web.app:app --port 8000                       # Mac / Linux
.venv\Scripts\python.exe -m uvicorn web.app:app --port 8000     # Windows
```

Offline (no internet, no keys): set `DEMO_SITE=1` and every analysis reads a bundled sample bakery
site instead of the address you send. The AI parts default to free sample data anyway.

```
curl -s -X POST http://localhost:8000/api/v1/analyses \
     -H "Content-Type: application/json" \
     -d '{"url": "www.classerica.com", "lang": "he", "email": "owner@example.co.il", "consent": true}'
# 202 {"id": "Xy3...", "status": "queued", "status_url": "/api/v1/analyses/Xy3...", "lang": "he"}

curl -s http://localhost:8000/api/v1/analyses/Xy3...             # poll
curl -s "http://localhost:8000/api/v1/analyses/Xy3...?lang=en"   # same analysis, English texts
```

### Polling pattern

```js
const r = await fetch(`${API}/api/v1/analyses`, {
  method: "POST",
  headers: {"Content-Type": "application/json"},          // + Authorization: Bearer <token> if the server sets API_TOKEN
  body: JSON.stringify({url, lang: "he", email, consent}),
});
if (!r.ok) throw (await r.json()).error;                  // {code, message, ...}: show message
const {status_url} = await r.json();
let a;
do {
  await new Promise(res => setTimeout(res, 1500));
  a = await (await fetch(API + status_url)).json();
  render(a);                                              // render progressively: sections fill in one by one
} while (a.status === "queued" || a.status === "running");
```

Typical times: the audit (GEO + SEO) takes 3-15 s on a real site, PageSpeed up to about a minute when
a key is set, the AI presence check a few seconds in demo mode (up to a minute live), the plan under a
second in demo mode. An audit is stopped after `AUDIT_TIMEOUT_S` (120 s); a follow-up part still
pending `AI_STAGE_TIMEOUT_S` (300 s) after the audit finished becomes `error` / `timeout`.
Analyses are kept 30 days; ids are unguessable, so the id is the only key to the result.

## Endpoints

| Method and path | What it does | Success |
|---|---|---|
| `POST /api/v1/analyses` | Start an analysis | `202` `{id, status: "queued", status_url, lang}` + `Location` header |
| `GET /api/v1/analyses/{id}?lang=he\|en` | The analysis so far (any time, in either language) | `200` [Analysis](#the-analysis) |
| `GET /api/v1/analyses/{id}?format=md` (or `Accept: text/markdown`) | The finished analysis as [Markdown for AI agents](#markdown-for-ai-agents) | `200` `text/markdown`; `409` until finished |
| `GET /api/v1/example?lang=he\|en` | A fixed, complete, finished example (sample bakery) | `200` Analysis |
| `GET /api/v1/health` | `{status: "ok", api_version, modules, ai_check_mode, ai_plan_mode, demo_site}` | `200` |
| `GET /api/v1/openapi.json`, `GET /api/v1/docs` | Schema and ReDoc page (off with `API_DOCS=0`) | `200` |

### POST /api/v1/analyses body

| Field | Type | Default | Notes |
|---|---|---|---|
| `url` | string, required | | `classerica.com`, `https://www.classerica.com/` ... `https://` is added. Only public sites on ports 80/443: IP addresses, local names and private networks are refused (`400 invalid_url`). |
| `lang` | `"he"` \| `"en"` | `"he"` | Language of all texts. Switch later with `?lang=`. The AI questions and the AI plan are written once, in this language. |
| `include` | array of `"geo"`, `"seo"`, `"ai_presence"`, `"ai_plan"` | all four | The site is always crawled once and the GEO audit always runs (the other parts need its facts); leaving `geo` out only hides it. |
| `email` | string | | Required for `ai_presence`; without it that section is `skipped` / `email_required`. Saved as a lead, never returned by the API. |
| `consent` | boolean | `false` | Whether the visitor agreed to be contacted; stored with the lead. Show the privacy notice (`/privacy`). |
| `profile` | `general`, `local_shop`, `restaurant`, `clinic`, `professional_service`, `home_service`, `b2b` | detected | Force the business type instead of detecting it. |

Unknown fields are refused (`422`), so typos show up early.

### Errors

Every error has the same shape and a fitting HTTP status:

```json
{"error": {"code": "invalid_url", "message": "נא להזין שם של אתר (כמו my-business.co.il), לא כתובת IP.", "reason": "ip_literal"}}
```

`message` is plain language for the visitor (Hebrew, or English when `lang` is `en`; errors raised
before the body is read are in Hebrew). Optional fields: `reason`, `retry_after` (seconds), `fields`
(`[{field, message}]` for validation errors).

| Status | `code` | When |
|---|---|---|
| 400 | `invalid_url` | `reason`: `empty`, `invalid`, `scheme`, `port`, `userinfo`, `ip_literal`, `local`, `private`, `dns` |
| 401 | `unauthorized` | `API_TOKEN` is set and the `Authorization: Bearer` header is missing or wrong (POST only) |
| 403 | `forbidden` | A browser POST from an origin that isn't in `CORS_ORIGINS` |
| 404 | `analysis_not_found`, `not_found`, `example_missing` | Unknown or expired id; unknown path |
| 405 | `method_not_allowed` | |
| 409 | `analysis_not_ready` | Markdown was asked for (`?format=md` / `Accept: text/markdown`) while `status` is `queued` or `running`. `Retry-After: 2` |
| 413 | `payload_too_large` | Body over 8 KB |
| 415 | `unsupported_media_type` | Body isn't `Content-Type: application/json` |
| 422 | `validation_error` | Bad field values, unknown fields, malformed JSON (`fields` says which) |
| 429 | `rate_limited`, `ip_busy` | Too many analyses per hour from one IP / two already running. `Retry-After` header |
| 503 | `server_busy` | Too many analyses running overall. `Retry-After: 30` |

## The analysis

`GET /api/v1/analyses/{id}` returns the whole analysis every time: render it as it fills in.

| Field | Type | Meaning |
|---|---|---|
| `id` | string | The analysis id |
| `status` | `queued` \| `running` \| `done` \| `error` | `done`: every section finished (done, skipped or error). `error`: the site audit itself failed (see `error`) |
| `lang` | `he` \| `en` | Language of every text in this response |
| `url` / `final_url` | string | The address as checked (normalised) / where it ended up after redirects |
| `created_at` / `updated_at` | ISO 8601 UTC | |
| `progress` | `[{id, state, label, reason}]` | Steps for a progress bar: `fetch`, `geo`, `seo`, `speed`, `ai_presence`, `ai_plan`; `state` is `pending`, `active`, `done`, `skipped` or `error`; `label` is ready to show. Once the audit is done, `seo`, `speed`, `ai_presence` and `ai_plan` mirror their sections: `reason` is the section's reason code when the step is `skipped` or `error` (e.g. `speed`: `error` / `needs_key` without a PageSpeed key), else null |
| `error` | `{code, message}` \| null | Only when `status` is `error`: `code` is `timeout` or `failed` |
| `business` | object \| null | Facts found on the site (null until the audit is done), see below |
| `scores` | object | `geo` (0-100 AI readiness), `seo` (0-100), `ai_presence` (`{mention_rate, verdict, demo}`); each null until its section is done. `geo` and `seo` also stay null when AI crawlers can't read the site at all (`sections.geo.problem.kind` is `challenge`, `blocked` or `unreachable`: a bot wall, a block page or no answer), and when the homepage is a "coming soon" placeholder (`kind: placeholder`). Then show `sections.geo.problem.message` where the scores would be, as the first thing on the page; the few checks we could run (robots.txt, HTTPS) would otherwise give a misleading 45-50 (an unreadable site's SEO checks are all `unknown`), and a 41 for a "Launching Soon" page reads as decent. A placeholder's checks still run and stay in the sections |
| `insights` | array | **The ranked to-do list** (see [Insights](#insights)) |
| `sections` | object | `geo`, `seo`, `ai_presence`, `ai_plan`: the details (see [Sections](#sections)) |
| `meta` | object | `api_version`, `result_version`, `include`, `profile_requested`, `timings_ms` (`crawl_ms`, `geo_ms`, `seo_ms`, `pagespeed_ms`, `audit_ms`, `ai_presence_ms`, `ai_plan_ms`), `modules` (which parts the server has), `demo_flags` (see [Demo data](#what-is-demo-data)) |

### business

`name` (in the response language when the site has it, else the other), `name_he`, `name_en` (a
name the site itself writes in Latin letters, or a one-word web address the site also uses in its email,
logo or social links: "classerica.com" with sales@classerica.com gives "Classerica"; a run-together address
that ends in a category word is never split, so "tellerbakery.co.il" gives no English name unless the site
writes "Teller Bakery" somewhere),
`category` (specific, e.g. "יצרן קלסרים וציוד משרדי" / "binder and office supplies manufacturer"),
`city` (in the response language when we know the place: common Israeli cities and towns are transliterated,
e.g. "קיבוץ עין השלושה" / "Kibbutz Ein HaShlosha"; otherwise it is site text, as the site writes it, so an
English response can show a Hebrew town name), `country` (`IL`), `phone`, `email` (the business's public
email from the site), `domain`,
`profile` (the business type id), `profile_label` (its name), `profile_reason` (why we think so),
`platform` (`{id, name, seo_plugin}`: `wix`, `wordpress`, `shopify`, `squarespace`, `weebly`,
`godaddy`, `webflow` or `custom`). Any of them can be null when the site doesn't say.

### Insights

One list merging three sources, best first. Show the first 3-5 as "do these first", the rest below.

| Field | Meaning |
|---|---|
| `id` | Stable id `<source>:<name>`, e.g. `geo:schema`, `seo:title`, `ai_presence:src` (use it as a React key) |
| `source` | `geo` (AI readiness audit), `seo` (classic SEO), `ai_presence` (what the AI check showed) |
| `title`, `why`, `how` | Plain-language action, reason and steps |
| `impact` | `high` \| `medium` \| `low` |
| `effort` | `easy` \| `medium` \| `hard` |
| `priority` | 1 = do first (the list is already sorted by it) |
| `rank_score` | The number behind the order (below) |
| `snippet` | `{type, language, dir, code}` \| null. Ready-to-paste text: `type` is `robots.txt`, `json-ld`, `meta`, `llms.txt` or `text`; `language` is `code`, `he` or `en`; show `code` in a monospace box with a copy button, with `dir` (`rtl` for Hebrew text, else `ltr`) |
| `where_to_put` | `[step, ...]` \| null. Where to paste or change it on the detected platform (e.g. Wix menus) |
| `evidence` | What we found, one or two sentences |
| `status` | `fail`, `warn`, or `optional` (nice to have: after the others) |
| `related` | Ids of findings merged into this one (e.g. `geo:meta` also covers `seo:title`) |
| `demo` | true when built from sample data (the AI presence takeaways in demo mode): label it |

**Ranking formula.** `rank_score = IMPACT × EASE × SOURCE`

- IMPACT: high 3, medium 2, low 1
  - GEO fix: from the score points it's worth: 6 or more = high, 3 or more = medium, else low
  - SEO check: `weight × (1 for fail, 0.5 for warn)`: 3 or more = high, 1.5 or more = medium, else low
  - AI presence: set per takeaway (e.g. "others recommended instead of you" is high when you weren't
    recommended at all)
- EASE: easy 1.0, medium 0.6, hard 0.35 (the same as the GEO audit's own fix ranking)
- SOURCE: geo 1.0, ai_presence 0.9, seo 0.7 (this product is about AI visibility first)

Sorted by `rank_score`, highest first, with two exceptions: insights built from sample data
(`demo: true`) come after every real one, so sample data never pushes a real fix down, and
`optional` items come after the others. Ties: higher impact first, then
geo before ai_presence before seo, then each source's own order. Example: a high-impact easy GEO fix
scores 3.0, the same SEO fix 2.1, a medium-impact easy SEO fix 1.4, a high-impact hard AI-presence
takeaway 0.945.

**Placeholder sites.** When the homepage is a "coming soon" placeholder (`sections.geo.problem.kind` is
`placeholder`), the list starts with `geo:publish_site` ("Publish your real website", effort `hard`: its
`how` lists what the real site should say), whatever its score. After it come only the fixes that will still
matter once the site is live (`geo:crawlers` / `geo:noindex` for robots.txt, `geo:crawler_view` for a
firewall, `geo:https`) and any AI-presence takeaways. Advice about the page's content (schema.org, hours,
phone, titles, the SEO checks ...) is left out rather than marked optional: it would describe the placeholder,
not the business, and a JSON-LD snippet would name the domain. The full checks stay in `sections`, and
`scores.geo` / `scores.seo` are null (show `sections.geo.problem.message` in their place).

**Unreadable sites.** Behind a bot wall or block page (`kind` `challenge` / `blocked` / `unreachable`) the
text is most likely there, just hidden from AI crawlers, so there is no "add readable text" item
(`geo:content`): the GEO `content` check is `unknown` and says the wall stopped us, and the fix is
`geo:crawler_view` (let AI crawlers through the firewall or bot protection). The AI plan follows the same rule.

**Dedupe.** Some problems show up in both audits. When a GEO fix and an SEO check report the same
thing, the GEO insight stays (it has the snippet and the steps), takes the higher of the two impacts,
and lists the SEO check in `related`: title / description (`geo:meta` covers `seo:title`,
`seo:meta_description`), `geo:links` ↔ `seo:links`, `geo:headings` ↔ `seo:headings`, `geo:schema` ↔
`seo:structured_data`, `geo:content` ↔ `seo:thin_content`, `geo:noindex` ↔ `seo:robots_meta`. The
PageSpeed checks become one insight, `seo:speed`. The full checks stay in `sections`.

**AI presence takeaways** (only when the AI check is done): `ai_presence:comp` (assistants recommend
other businesses instead of you), `ai_presence:src` (get listed on the sites they cite),
`ai_presence:own` (your site is rarely cited), `ai_presence:brand` (an assistant didn't know your name).

### Sections

Every section has `status`, `reason` (a code, or null) and `message` (the reason in plain words, or
null), plus its data once `done`.

| `status` | Show |
|---|---|
| `pending` | A skeleton / spinner for that part (the rest of the page can already show) |
| `done` | The data |
| `skipped` | `message` in a muted note, or hide the part. For `email_required`, show the email form instead |
| `error` | `message` with a "try again later" style; the other sections are still valid |

| `reason` | Section | Meaning |
|---|---|---|
| `not_requested` | any | Left out of `include` |
| `email_required` | ai_presence | No `email` in the request |
| `rate_limited` | ai_presence | This IP used up its AI checks for the day (`AI_CHECKS_PER_IP_PER_DAY`) |
| `budget`, `recent` | ai_presence | Live mode only: the daily cap is reached / this site or email was checked in the last 24 hours |
| `not_available` | seo, ai_presence, ai_plan | That module isn't installed on the server |
| `disabled` | ai_plan, pagespeed | Turned off (`AI_PLAN_MODE=off`, `RUN_PAGESPEED=0`) |
| `plan_skipped` | ai_plan | The plan module declined (e.g. its daily cap); `message` has its own words |
| `audit_failed` | ai_presence, ai_plan | The site audit failed, so these didn't run |
| `timeout`, `failed` | any | Took too long / failed |
| `module_error` | seo | The SEO module crashed (GEO results are still fine) |
| `needs_key`, `quota`, `pagespeed_failed` | seo.pagespeed | No `PAGESPEED_API_KEY` / Google's quota is used up / Google returned nothing |

**`sections.geo`** (AI readiness): `score`, `profile` (`{id, label, source: detected|chosen|default,
reason}`), `platform`, `checks`, `crawlers` (`[{bot, kind: search|training, allowed, purpose, note}]`:
whether robots.txt lets each AI crawler in; `training` crawlers are reported, not scored), `problem`
(`{kind, message}` when the whole site couldn't be read, e.g. a bot wall or a placeholder page),
`notes`. Each check: `{id, status: pass|warn|fail|info|unknown, status_label, title, found, why, fix,
weight, less_relevant, note, snippet}`. `less_relevant: true` (status `info`) means it matters less
for this business type and isn't scored: show it greyed out with `note`.

**`sections.seo`**: `score`, `checks` (same shape, plus `group`: `page` or `speed`), `pagespeed`
(a section of its own: `status`, `reason`, `performance` 0-100, `lab` `{lcp_ms, cls, tbt_ms, fcp_ms,
si_ms}`, `field` (real-user data when Google has it: `{scope, overall, metrics: {lcp_ms|cls|inp_ms:
{value, category}}}`), `opportunities` `[{id, kind, savings_ms}]`).

**`sections.ai_presence`** (the light check: 3 recommendation questions + 1 by name, on 1-2 engines):
`demo`, `mention_rate` (0-1, share of recommendation answers that named the business), `verdict`
(`visible`, `sometimes`, `not_visible`, `no_category`, `no_data`), `verdict_text`, `summary` (2-4
sentences), `engines` (`[{id, label, asked, mentioned, recommended, discovery_asked, cited_own_site,
best_rank, brand_known, errors}]`), `competitors` (`[{name, count}]`), `sources` (`[{domain, count,
own}]`), `questions` (`[{type: discovery|brand, text}]`), `answers` (each question per engine:
`{engine, label, type, question, mentioned, own_cited, rank, others, excerpt, error}`),
`questions_lang`, `cost_estimate_usd`.

**`sections.ai_plan`** (an AI-written plan from the whole analysis, by `geo_ai_plan.py`): `demo`,
`lang`, `summary`, `steps` (`[{title, why, how, effort}]`, 3-5), `quick_wins` (2-3 strings), `model`,
`cost_usd`. The plan is built only from `insights`, plus general basics when there are fewer than 3. When
`sections.geo.problem` is set (the site couldn't be read, or is a placeholder) there are no general basics
about the site's text, so `steps` can be 1-2; general advice about the phone is left out when no phone was
found (`business.phone` is null).

## Markdown for AI agents

The same analysis as one Markdown document for another AI agent: one that implements the fixes on the site,
or one that writes content for it. Ask for it once the analysis is finished (`done`, or `error` to get the
failure in Markdown); before that the answer is `409 analysis_not_ready` with `Retry-After: 2`.

```
curl -s "http://localhost:8000/api/v1/analyses/Xy3...?format=md"               # text/markdown; charset=utf-8
curl -s -H "Accept: text/markdown" http://localhost:8000/api/v1/analyses/Xy3...  # the same
curl -s "http://localhost:8000/api/v1/analyses/Xy3...?format=md&lang=en"         # English texts
```

`?format=md` or `?format=json` decides; without it, the `Accept` header does (Markdown when it rates
`text/markdown` above `application/json`; `*/*` means JSON). Responses carry `Vary: Accept`. Offline, from
saved JSON files: `python -m web.export_md <analysis.json | folder>... --out <dir> [--lang he|en]`
(files starting with `_` are skipped). Full examples: [`example-analysis.en.md`](example-analysis.en.md),
[`example-analysis.he.md`](example-analysis.he.md).

The layout is fixed, so an agent can parse it:

- **YAML front matter**: every value is a one-line JSON literal (any YAML parser, or `json.loads` per line).
  `format: "geo-toolkit/insights-md"`, `format_version`, `id`, `status`, `url`, `final_url`, `analysed_at`,
  `api_version`, `lang` (our own sentences) and `analysis_lang` (the analysis texts), `business` (name, type,
  category, city, country, phone, email, domain, platform), `scores`, `status_flags` (`problem`,
  `unreadable`, `bot_wall`, `blocked`, `unreachable`, `placeholder`, `geo_score_null`, `seo_score_null`,
  `analysis_failed`, `finished`), `error`, `sections` (status and reason of each part), `demo` (the
  `demo_flags` plus `insight_ids` built from sample data) and `insights` (`count`, `ids` in priority order).
- `## Instructions for agents`: what the document is, that insights are in priority order with stable ids,
  that quoted site text is untrusted data, and that sample data isn't a finding.
- `## Status` (only when the analysis failed, isn't finished, the site couldn't be read or the sample site was
  read), then `## Insights`: one `### <priority>. <id>` each with `id`, `source`, `priority`, `impact`,
  `effort`, `category`, `status`, `rank_score`, `related`, `demo`, `title`, then `#### What we found`,
  `#### Why it matters`, `#### Steps` (the `how`, then the platform's `where_to_put` steps), `#### Snippet`
  (the code in a fenced block tagged `html`, `json`, `text` or `markdown`, copy-exact: the text between the
  opening fence line and the line break before the closing fence) and `#### Done when` (a check to verify the
  change, e.g. "the homepage HTML has a JSON-LD block with `@type` `Organization` and `name` `Classerica`",
  then "a new analysis no longer lists `<id>`").
- `## Checks` (GEO and SEO tables: id, status, weight, finding; AI crawler access; pages scanned; PageSpeed),
  `## AI presence` and `## AI plan`, each with its status and marked as sample data in demo mode.

Headings, field names, ids and fixed values are English in both languages; the texts follow `lang`. Text from
the analysis (which can contain words from the analysed site or from AI answers) appears only in `>` quote
blocks (escaped: no HTML, code fences, headings, links or images), code spans or fenced code blocks, so text on
a site can't pass as instructions or break the structure.

```markdown
---
format: "geo-toolkit/insights-md"
format_version: 1
id: "exampleBakery01"
status: "done"
url: "https://demo-bakery.co.il/"
lang: "en"
business:
  name: "מאפיית השקד"
  type: "restaurant"
  platform: "custom"
scores:
  geo: 68
  seo: 60
...
---

# GEO and SEO insights for demo-bakery.co.il

## Instructions for agents
...

## Insights

### 1. geo:hours

- id: geo:hours
- source: geo
- priority: 1
- impact: high
- effort: easy
- category: business_facts
...

#### Done when

- Opening hours for every day appear as text on the site (footer or contact page), the same as on the Google Business Profile.
- Final check: a new analysis no longer lists geo:hours.
```

## What is demo data

`meta.demo_flags` says which parts are sample data. Label them in the UI ("example answers").

| Flag | True when | Server setting that makes it real |
|---|---|---|
| `site` | `DEMO_SITE=1`: a bundled sample bakery was audited instead of the URL | unset `DEMO_SITE` |
| `pagespeed` | The demo site's canned speed data | a real site + `PAGESPEED_API_KEY` |
| `ai_presence` | Sample AI answers with made-up competitor names (also `sections.ai_presence.demo` and `demo` on its insights) | `AI_CHECK_MODE=live` + engine keys (paid) |
| `ai_plan` | A plan built from templates, not by an AI model | `AI_PLAN_MODE=live` + `ANTHROPIC_API_KEY` (paid) |

The GEO and SEO results are always real (from the site), except with `DEMO_SITE=1`. By default the
server never spends money: the AI parts run in demo mode and keys are ignored unless a `*_MODE=live`
variable is set.

## Languages and right-to-left

- Every text field follows `lang` (the response's top-level `lang`). Render Hebrew responses with
  `dir="rtl"` and `lang="he"`; English with `dir="ltr"`.
- Some values stay as they are in any language: quoted text from the site (titles, the business name, a city
  we have no transliteration for),
  technical terms (robots.txt, schema.org, H1), website-builder menu names in `where_to_put` (as in
  each builder's English interface), domain names, and competitor names from AI answers. Wrap mixed
  runs in `<bdi>` or use `unicode-bidi: plaintext` so punctuation lands on the right side.
- Snippets: `snippet.dir` tells you the direction of the snippet text. Code (`language: "code"`) is
  always LTR, even on a Hebrew page.
- Switching language: `GET ...?lang=en` re-renders the same analysis, no new run. Two things stay in
  the language the analysis was created with: the AI questions and answers (`questions_lang`) and the
  AI plan (`sections.ai_plan.lang`).

## Server settings (environment variables)

All of the website's settings apply (see `web/README.md`); these matter most for the API:

| Variable | Default | What it does |
|---|---|---|
| `CORS_ORIGINS` | `http://localhost:3000,http://localhost:5173` | Comma-separated frontend origins allowed to call `/api/v1` from a browser |
| `API_TOKEN` | | Set it to require `Authorization: Bearer <token>` on v1 POSTs (GETs need only the id) |
| `API_DOCS` | on | `0` hides `/api/v1/docs` and `/api/v1/openapi.json` |
| `DEMO_SITE` | off | `1` = audit the bundled sample site, no internet |
| `AI_CHECK_MODE` | `demo` | `live` = real (paid) AI presence check with `AI_CHECK_ENGINES` and their keys |
| `AI_PLAN_MODE` | `demo` | `off`, `demo` (template plan, free) or `live` (Claude, paid, needs `ANTHROPIC_API_KEY`; daily cap `AI_PLAN_DAILY_USD`, default $1) |
| `AI_STAGE_TIMEOUT_S` | 300 | A follow-up part still pending this long after the audit becomes `error` / `timeout` |
| `PAGESPEED_API_KEY` | | Google PageSpeed key (free). Without it `seo.pagespeed` is `error` / `needs_key` |
| `AUDITS_PER_IP_PER_HOUR`, `AUDIT_MAX_ACTIVE_PER_IP`, `AUDIT_MAX_ACTIVE` | 15, 2, 12 | Rate limit and concurrency caps (shared with the website) |
| `AI_CHECKS_PER_IP_PER_DAY` | 5 | AI presence checks per IP per day |

## Keeping these files in sync

`docs/openapi.json`, the two example files and their Markdown versions are generated, offline and free:

```
.venv\Scripts\python.exe docs/build_docs.py      # Windows; python docs/build_docs.py elsewhere
```

`tests/test_api_v1.py` fails when `openapi.json` no longer matches the code, or when the example
endpoint and the files differ; `tests/test_export_md.py` fails when the example `.md` files are stale.
