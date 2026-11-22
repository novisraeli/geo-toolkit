# GEO toolkit for small businesses

## What this project is
A product idea: tools that check how visible a small business is to AI assistants
(ChatGPT, Claude, Gemini, Perplexity, Google AI Overviews) and tell the owner, in plain
language, what to fix. GEO = Generative Engine Optimization. Main market is likely Israel,
so Hebrew support matters. Current stage: proof of concept.

## How to work with me
- Act as the manager agent: plan the work, delegate focused tasks to subagents when it helps
  (e.g. one per AI engine when debugging API calls), and give me short progress updates.
- Explain things in plain language. Ask before anything that costs money (paid API runs).
- Never commit or print API keys. Keys come from environment variables.

## Files
- `geo_audit.py` — scans a website (homepage + up to 5 key pages) for 15 GEO signals:
  AI crawler access in robots.txt, readable text without JavaScript, schema.org LocalBusiness,
  phone, address, hours, services, prices, FAQ, reviews, title/description, headings,
  HTTPS, sitemap, mobile. Writes a plain-language HTML report (`geo_report.html`).
  English and Hebrew text patterns. Deps: requests, beautifulsoup4.
- `geo_visibility.py` — asks the 4 AI engines real customer questions with web search on,
  N runs each, and measures: mentioned or not, own site cited, list rank, sources cited,
  other businesses named (`--extract` uses a small Claude model). Writes an HTML report.
  `--demo` gives fake answers for free testing. Uses raw HTTP via requests (no SDKs).
  Offline tests: `tests/test_visibility.py` (fixtures in `tests/fixtures/visibility/`).
- `classerica.json` — test config: 10 Hebrew/English questions, split into "brand"
  (asks about the business by name) and "discovery" (asks for a recommendation).
- `README.md` — setup and usage.

## Status
Tested: demo run end to end (also with stdout redirected on Windows); the audit on an offline
Hebrew replica of Classerica's pages. `geo_visibility.py` has an offline pytest suite: each
engine's request building and response parsing against fixtures shaped like the official docs
(API shapes checked 2026-11-22), error cases, mention/rank/domain matching, retries, the cost
estimate, `--runs` checks, and a demo run with a cp1252 stdout.
NOT yet tested: any live run. The first build sandbox couldn't reach the AI APIs or the site.

Things to verify on the first live run of `geo_visibility.py` (use `--runs 1 --save-raw raw`,
then turn the saved replies into test fixtures):
- Models: gpt-5.5, claude-sonnet-5-5 (effort medium), gemini-3.8-flash, Perplexity Agent API
  with effort "fast". Extract model is claude-haiku-5-5 with structured JSON output.
- Anthropic: header `anthropic-version: 2026-10-21` and the basic `web_search_20250305` tool
  (kept on purpose: the dynamic-filtering versions would weaken citations). Is country "IL"
  accepted in `user_location`? How often does `pause_turn` happen?
- OpenAI: `include: ["web_search_call.action.sources"]` fills the "looked at" sources.
- Perplexity: does `web_search.user_location.country` work, and does the answer cite with
  annotations or with [n] markers (the parser handles both)? Sonar chat support ended
  2026-09-27; it's only kept as `"api": "sonar"` in the config.
- Gemini citation URLs are redirect links; the domain is usually the chunk title, otherwise
  it's read from the redirect's Location header (free HEAD request). Check that works.
- Compare the printed cost estimate with the real bill and fix `PRICE_ASSUMPTIONS`.

## Test business: Classerica (קלסריקה), https://www.classerica.com/
Israeli manufacturer/importer of binders, office supplies, paper, notebooks and Hadar
accounting books, based in Kibbutz Ein HaShlosha. Hebrew Wix site. B2B, so the audit's
hours/prices checks matter less for it. Findings from a manual read:
- Strong: FAQ page with 15 clear Q&As (Israeli manufacturer? location? bulk orders?).
- Gap: English name "Classerica" barely appears in page text (mostly only the domain).
- Gap: brand names (Classic, Class Office, ColorBox, Hadar...) appear mainly as images.
- Check: WhatsApp button numbers differ between the homepage and the FAQ page.
- Unverified: outside web presence looked thin in a limited search.

## Next steps (in order)
1. `python geo_audit.py https://www.classerica.com/` and sanity-check the report against the
   real site. Fix false positives/negatives.
2. `python geo_visibility.py classerica.json --demo`, then a real run with `--runs 1 --save-raw raw`
   and one API key. Fix any parsing issues per engine, then expand to all engines.
3. Ideas after that: Hebrew version of the reports; business-type profiles (local shop vs
   B2B manufacturer) that change which checks matter; one combined report; testing on
   5-10 more Israeli small business sites.
