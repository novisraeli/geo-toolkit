# GEO toolkit (proof of concept)

Two tools for checking how visible a business is to AI assistants.

| File | What it does |
|---|---|
| `geo_audit.py` | Scans a website for the things AI assistants look for, ranks what to fix first for the kind of business, and writes an HTML report with ready-to-paste fixes. Understands English and Hebrew sites. |
| `geo_fixes.py` | The fix generators the audit uses (robots.txt, schema.org JSON-LD, FAQ, title/description, llms.txt, platform steps). No network access; reusable on its own. |
| `geo_visibility.py` | Asks ChatGPT, Claude, Gemini and Perplexity real customer questions (with web search on) and measures whether the business is mentioned, whether its site is cited, and who gets recommended instead. |
| `classerica.json` | Test config for Classerica: 10 questions in Hebrew and English. Copy it to make configs for other businesses. |

## Setup

```
pip install -r requirements.txt
```

(`requests` and `beautifulsoup4` for the tools; `pytest` only for the tests.)

## 1. Website audit (free, no keys needed)

```
python geo_audit.py https://www.classerica.com/
python geo_audit.py https://www.classerica.com/ --type b2b --html classerica.html --json classerica.json
```

Opens nothing by itself; open `geo_report.html` in your browser.

| Flag | What it does |
|---|---|
| `--type PROFILE` | The kind of business (see below). Without it the audit detects it and says why. |
| `--max-pages N` | Pages to scan, including the homepage (default 6). |
| `--html FILE` | Where to save the HTML report (default `geo_report.html`; `''` to skip). |
| `--json FILE` | Also save the full results as JSON. |

**Business types.** Each profile changes how much each check counts. Checks that barely apply
are still shown but marked "matters less" (status `info`) and left out of the score.

| `--type` | For | What changes |
|---|---|---|
| `general` | anything else (the fallback) | default weights |
| `local_shop` | retail | hours and address count more; product or catalog pages count as "services" |
| `restaurant` | food, cafe, bakery | hours, address, menu and prices count more; FAQ less |
| `clinic` | medical, dental, beauty | hours, address and phone count more; prices matter less |
| `professional_service` | lawyer, accountant, consultant | practice-area pages and FAQ count more; hours less; prices matter less |
| `home_service` | plumber, electrician, trades | phone and reviews count more; towns served or a map count as the address (a PO box is fine) |
| `b2b` | manufacturer, wholesaler, importer | FAQ, catalog pages, the name in text and Organization data count more; hours, prices and reviews matter less |

Detection looks at schema.org types first (e.g. `Restaurant`, `Dentist`), then business words in
Hebrew and English in titles, headings and text, then product signals (prices, shop features,
catalog pages). The report says what it used, e.g. "Detected: restaurant, from schema type Restaurant".

**Checks.** robots.txt access for AI search crawlers (training crawlers are reported, not scored),
what simulated AI crawlers actually get, readable text, schema.org business data, the business
name in readable text (each language it uses, plus logo and brand-image alt text), phone, phone
and WhatsApp numbers matching across pages (malformed links such as `972` + `0...` fail; one
number per branch is fine), address or service area, hours, services/products, prices, FAQ,
reviews, title and description, headings, HTTPS, sitemap, mobile, broken menu links, llms.txt.

**The HTML report**, top to bottom: the business type and why; **Fix these first** (the top 3-5
fixes ranked by impact × ease, each with why it matters and how); the score; every fix with its
**ready-to-paste snippet** (copy button) and where to put it on the detected platform (Wix,
WordPress + Yoast / Rank Math, Shopify, Squarespace, Weebly / Square, GoDaddy, Webflow or a custom
site); what's already working; what matters less for this type; technical details. The report
text is English; snippet text follows the site's language (Hebrew snippets read right to left).
Snippets: a merged robots.txt that lets the AI search crawlers in and keeps every existing rule,
schema.org JSON-LD for the business type (prefilled, with `[FILL IN: ...]` for the rest), FAQPage
JSON-LD from the site's own Q&As (or suggested questions when there's no FAQ), a title and meta
description, a sentence with the business name, and an llms.txt draft.

**JSON fields** (`--json`): `url`, `domain`, `scanned_at`, `score` (0-100, or `null` when nothing
could be checked), `profile` (`id`, `label`, `source`: chosen / detected / default, `reason`),
`language` (`he` / `en`), `platform` (`id`, `name`, `seo_plugin`, `evidence`), `fixes` (ranked:
`id`, `check_id`, `title`, `why`, `how`, `effort`, `impact` = score points, `priority` = impact ×
ease, `status`, `snippet`, `snippet_type`, `snippet_lang`, `where_to_put`, and `he` with the
Hebrew title/why/how), `checks` (`id`, `title`, `status`: pass / warn / fail / info / unknown,
`base_status` before the profile, `profile_note`, `weight`, `found`, `why`, `fix`, `snippet`),
`pages`, `crawlers` (robots.txt verdict per crawler), `crawler_views` (what each simulated crawler
got), `audited_as` (the crawler whose fuller view was audited, if any), `problem` (a site-wide
problem such as a bot wall or placeholder page), `problems` (pages we couldn't check or broken
links) and `notes`.

## 2. AI visibility check

Try it free first with made-up answers, to see the report:

```
python geo_visibility.py classerica.json --demo
```

For real answers, set an API key for each engine you want (engines without a key are skipped):

```
# Mac / Linux
export OPENAI_API_KEY=...
export ANTHROPIC_API_KEY=...
export GEMINI_API_KEY=...
export PERPLEXITY_API_KEY=...

# Windows PowerShell
$env:OPENAI_API_KEY="..."
```

Then:

```
python geo_visibility.py classerica.json --runs 1                  # cheapest first test
python geo_visibility.py classerica.json --runs 1 --save-raw raw   # same, and keep every raw API reply
python geo_visibility.py classerica.json --extract                 # full run, also lists competitors named
```

| Flag | What it does |
|---|---|
| `--demo` | Made-up answers, free. Good for checking the report. |
| `--runs N` | Ask each question N times per engine (default: `runs_per_prompt` in the config). Must be 1 or more. |
| `--extract` | A small Claude model lists the businesses each answer names. Needs `ANTHROPIC_API_KEY`; without it you get a warning and the run goes ahead without this part. |
| `--yes` | Skip the "Continue?" question. Required when there's no terminal to answer it (scripts, CI). |
| `--workers N` | Parallel requests in total (default 4). Each engine is also limited to 2 at a time; change that with `"max_concurrency"` in its `engines` entry. |
| `--html`, `--json`, `--jsonl` | Where to write the report, the full results, and the answer log. |
| `--save-raw DIR` | Save the raw JSON of every API reply under `DIR/<engine>/`. Use it on the first live runs: the files become test fixtures. |

**Outputs.** Every answer is appended to `<config>_visibility.jsonl` the moment it arrives, so a
crash late in a paid run doesn't lose what you've paid for. At the end the script writes
`<config>_visibility.html` and `<config>_visibility.json`, then prints the summary.

**Cost.** Questions × engines × runs = number of paid answers, each with web search. The
Classerica config is 10 × 4 × 2 = 80. Before a paid run the script prints a rough dollar
estimate per engine (a typical and a high figure, including `--extract` calls, Claude's
possible continuations, and search fees), then asks before spending. The prices behind it are
in `PRICE_ASSUMPTIONS` at the top of `geo_visibility.py`, with the date they were checked and
links to each pricing page. They're estimates, not quotes: real cost depends on answer length,
thinking, and how many searches each engine runs. Gemini's 5,000 free searches a month aren't
subtracted. Start with `--runs 1` and one key.

**How answers are counted.**
- An empty, refused, blocked or cut-off answer counts as a failed call, not as "didn't mention
  you". Failed calls are listed in the report and left out of the percentages. An engine whose
  calls all failed shows "n/a (N failed)" instead of 0%.
- "Cited" sources are the ones the answer points to; "looked at" sources are everything the
  engine retrieved while searching. Each engine reports the second list differently, so compare
  it within an engine.
- "List position" is where the business appears in a numbered or bulleted list (or table) in
  the answer. With `--extract` the report also shows "order named": the business's position
  among all the businesses the answer names, list or not.

**Perplexity.** Uses Perplexity's Agent API (`POST /v1/agent`) with `"effort": "fast"`, which
replaced the old `sonar` model. Perplexity ended support for the Sonar chat API on 2026-09-27
(old requests are still answered, translated into Agent API requests). To use it anyway, set
`"perplexity": {"api": "sonar", "model": "sonar"}` in the config. An old config that says
`"model": "sonar"` is mapped to the matching effort level automatically.

## Tests

```
.venv\Scripts\python.exe -m pytest -q          # Windows, everything
python -m pytest -q tests/test_audit.py        # Mac / Linux, the audit only
```

The tests run offline: they remove API keys from the environment and block network calls. The
API replies they use are in `tests/fixtures/visibility/<engine>/`, shaped like the examples in
each provider's docs. Replace them with real replies from `--save-raw` once you have some. The
audit tests serve small synthetic sites from `tests/fixtures/audit/<site>/` through a fake session.

## Things to know

- Model names change often. Update them in the `engines` section of the config if a call fails.
  Claude's effort level is set there too (`"effort": "medium"`).
- The country in the config (`"country": "IL"`) localises search on ChatGPT, Claude and
  Perplexity. Gemini's Google Search grounding has no location setting.
- API answers approximate what people see in the chat apps; they aren't identical.
- AI answers vary between runs, which is why each question is asked more than once.
- The audit's hours, prices and reviews checks matter less for B2B manufacturers like
  Classerica; the `b2b` profile (detected automatically) leaves them out of the score.
