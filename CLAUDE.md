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
- `geo_audit.py` — scans a website (homepage + up to 5 key pages, including catalog sections)
  for GEO signals: AI crawler access (robots.txt and what simulated crawlers really get),
  readable text, schema.org data, business name in readable text, phone, phone/WhatsApp
  consistency, address/service area, hours, services/products, prices, FAQ, reviews,
  title/description, headings, HTTPS, sitemap, mobile, broken links, llms.txt.
  Business-type profiles (`--type`, or auto-detected: general, local_shop, restaurant, clinic,
  professional_service, home_service, b2b) change the weights and mark checks that barely
  apply as `info`. Builds a ranked "Fix these first" list (impact × ease) and writes an HTML
  report with ready-to-paste fixes, plus `--json`. Pipeline: `crawl()` (all network I/O) →
  `build_context()` → `choose_profile()` → `run_checks()` → `build_fixes()`. English and Hebrew
  text patterns. Deps: requests, beautifulsoup4. Tests: `tests/test_audit.py` (synthetic sites
  in `tests/fixtures/audit/`, served by a FakeSession).
- `geo_fixes.py` — the fix generators, pure and network-free (seed of a "we fix it for you"
  service): platform detection + where-to-put steps, robots.txt merge, schema.org JSON-LD
  (escaped against `</script>` breakout), FAQPage, suggested FAQ questions, title/meta,
  llms.txt, name sentence, and the bilingual (English + Hebrew) fix catalogue and ranking.
- `geo_visibility.py` — asks the 4 AI engines real customer questions with web search on,
  N runs each, and measures: mentioned or not, own site cited, list rank, sources cited,
  other businesses named (`--extract` uses a small Claude model). Writes an HTML report.
  `--demo` gives fake answers for free testing. Uses raw HTTP via requests (no SDKs).
  Offline tests: `tests/test_visibility.py` (fixtures in `tests/fixtures/visibility/`).
- `classerica.json` — test config: 10 Hebrew/English questions, split into "brand"
  (asks about the business by name) and "discovery" (asks for a recommendation).
- `README.md` — setup and usage.

## Status
Audit (stage 2, 2026-11-26): business-type profiles, phone/WhatsApp consistency and
business-name checks, ranked "Fix these first", ready-to-paste fixes and platform steps are
built and tested offline (`tests/test_audit.py`, synthetic fixtures incl. a Hebrew B2B
manufacturer, a lawyer with a 9720... WhatsApp link, a WordPress plumber with a PO box and a
restaurant with branches). Live-checked on Classerica (b2b, 78 -> 80), Pearl Dental (clinic,
90 -> 88 on the same data: long description and logo alt now count), Uri Buri (restaurant,
84 -> 86) and Barda (local_shop, 68 -> 73 on the Nov 23 crawl; services no longer fails;
the site refused connections on Nov 26). Reports in `reports/stage2/` (gitignored).
Known audit limits: profile detection is keyword-based (a door shop tagged
HomeAndConstructionBusiness needs product words to read as a shop); brand names come from
/brands/ URLs (spelling may be off); the Wix/GoDaddy/Weebly menu paths in `geo_fixes.WHERE`
were written from documentation, not clicked through; the report UI is English only (Hebrew
fix text is in the JSON `fixes[].he`).
`geo_visibility.py`: demo run tested end to end (also with stdout redirected on Windows), and an
offline pytest suite: each
engine's request building and response parsing against fixtures shaped like the official docs
(API shapes checked 2026-11-22), error cases, mention/rank/domain matching, retries, the cost
estimate, `--runs` checks, and a demo run with a cp1252 stdout.
NOT yet tested: any live run of `geo_visibility.py` (the first build sandbox couldn't reach the AI APIs).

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
1. Show the Classerica report (`reports/stage2/classerica.html`) to the owner: do the top fixes
   (Organization schema with brands, English name in text, one WhatsApp number, shorter
   description, the broken About link) match what they'd do first? Paste one snippet on a test
   Wix page to confirm the where-to-put steps.
2. `python geo_visibility.py classerica.json --demo`, then a real run with `--runs 1 --save-raw raw`
   and one API key. Fix any parsing issues per engine, then expand to all engines.
3. Run the audit on 5-10 more Israeli small-business sites (one per profile) and tune profile
   detection and the ranking; re-run Barda when it's reachable.
4. Ideas after that: Hebrew report UI (the Hebrew fix text already exists in `geo_fixes.FIX_TEXT`);
   one combined audit + visibility report; the "we fix it for you" service on top of `geo_fixes.py`.
