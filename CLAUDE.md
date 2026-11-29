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
- `web/` — the website (FastAPI + Jinja, Hebrew first, English at /en, built as if public: SSRF
  guard, rate limits, strict CSP). `app.py` (app factory), `pages.py` (landing, report, privacy,
  AI fragment), `api.py` (JSON: audit, AI check, contact), `engine.py` (the adapter to the modules:
  one crawl, then `audit_from_snapshot` + `seo_from_snapshot`; business facts to the AI check),
  `jobs.py` (background audits and AI checks), `report.py` (result -> page data, per language),
  `i18n.py` / `i18n_checks.py` (UI strings; Hebrew for reports stored before checks had Hebrew),
  `store.py` (SQLite: jobs 30 days, leads, AI checks), `urlcheck.py` + `safe_http.py` (SSRF-safe
  fetching), `limits.py`, `security.py`, `recording.py`, `demo.py` + `demo_site/` (offline sample
  bakery), `config.py` (env settings), `templates/`, `static/`. Run docs: `web/README.md`.
  JSON API v1 for a separate frontend (`/api/v1`, guide `docs/API.md`): `api_v1.py` (routes, CORS-only
  for v1, optional `API_TOKEN`, `{error: {code, message}}`), `schemas.py` (Pydantic, drives the OpenAPI),
  `analysis.py` + `analysis_sections.py` (the response, any language from stored data),
  `insights.py` + `ai_insights.py` (one ranked list: impact x ease x source, GEO/SEO dedupe, demo
  items last), `followups.py` (AI presence then AI plan after the audit), `where_he.py` (Hebrew
  where-to-put steps per platform), `v1_text.py` (v1 strings). Store: `analyses` table.
- `geo_audit.py` — the GEO audit. `crawl()` (all network I/O) -> `audit_from_snapshot()` (pure:
  `build_context` -> `choose_profile` -> `run_checks` -> `build_fixes` -> `business_summary`);
  `audit()` = both. Checks: AI crawler access (robots.txt and simulated crawlers), readable text,
  schema.org, name in text, phone, phone/WhatsApp consistency, address/service area, hours,
  services/products, prices, FAQ, reviews, title/description, headings, HTTPS, sitemap, mobile,
  broken links, llms.txt. Every check has English text and Hebrew in `check.he`
  (title/found/why/fix); `he_phrase()` translates the template-made error phrases. Business-type
  profiles (general, local_shop, restaurant, clinic, professional_service, home_service, b2b) set
  weights and mark checks that barely apply as `info`. `business` = name (he/en), category (he/en,
  from the profile + product words in title/menu/headings), city, phone, email, profile.
- `geo_fixes.py` — fix generators, pure and network-free: platform detection + where-to-put steps,
  robots.txt merge, schema.org JSON-LD, FAQPage, suggested FAQ questions, title/meta, llms.txt,
  name sentence, and the bilingual fix catalogue and ranking (`fixes[].he`).
- `geo_seo.py` — classic SEO checks (title, description, headings, canonical, language, images,
  social, links, robots meta, favicon, structured data, URLs, thin content) + PageSpeed / Core Web
  Vitals, in Hebrew or English. `seo_from_snapshot()` works on the audit's crawl.
- `geo_ai_light.py` — the website's light AI-presence check (after email): 3 discovery + 1 brand
  question on 1-2 cheap engines, Budget caps (daily count, dollars, per domain, per email). B2B is
  asked about by country. Demo mode (no keys, the default on the site) gives realistic labelled
  sample answers (named in 1 of 3 recommendation answers, invented competitor names). Results
  carry their words in both languages (`by_lang`).
- `geo_visibility.py` — the full multi-engine checker (CLI): the 4 AI engines with web search, N
  runs, mentions, own-site citations, list rank, sources, competitors (`--extract`); `--demo` is
  free. Public helpers used by geo_ai_light: `run_all(progress=False)`, `per_answer_cost()`,
  `simple_names()`.
- `geo_ai_plan.py` — the AI-written GEO plan from a v1 analysis: `generate_plan(analysis, lang, mode,
  key, budget)` (demo = template plan; live = Claude Haiku) and its own `PlanBudget`.
- `docs/` — `API.md` (for the frontend developer), `openapi.json` and `example-analysis.he/en.json`
  (generated offline by `docs/build_docs.py`; a test fails when they're stale).
- `classerica.json` — test config for geo_visibility: 10 Hebrew/English brand + discovery questions.
- `tests/` — offline suites per module (`test_audit`, `test_seo`, `test_ai_light`,
  `test_visibility`, `test_web`, `test_api_v1`, `test_ai_plan`); `conftest.py` blocks network calls
  and removes API keys.
- `README.md` — what the product is, setup, website and CLI usage.

## Status (2026-11-29)
Website POC works end to end on a live site: Classerica's audit takes about 3 s through the API
(was 11.5 s for the GEO part alone before the single-parse snapshot path), the Hebrew report is
fully Hebrew (only quoted site text and technical terms stay in English), business facts come out
as "קלסריקה / Classerica, יצרן קלסרים וציוד משרדי, b2b", and the sample AI check asks recommendation
questions. SEO module integrated; speed needs a `PAGESPEED_API_KEY`. Privacy notice is a draft.
Test suite: 955 offline tests, all green.
API v1 (2026-11-29): `POST /api/v1/analyses` + polling `GET`, live-checked on Classerica (about 8 s,
GEO 80 / SEO 81, b2b, Wix; Hebrew response fully Hebrew except menu names and technical terms). Top 5
insights: schema.org Organization data, the name "Classerica" in text, matching WhatsApp numbers,
title/description, the broken /about link. AI presence and plan ran in demo mode (free).
Audit (stage 2): profiles, ranking and fixes live-checked on Classerica (b2b, 80), Pearl Dental,
Uri Buri and Barda; reports in `reports/stage2/` (gitignored).
Known limits: profile detection and the product-word list are keyword-based; brand names come from
/brands/ URLs; the Wix/GoDaddy/Weebly menu paths in `geo_fixes.WHERE` were written from docs; the
CLI HTML report is English only.
NOT yet tested: any live (paid) run of `geo_visibility.py` or of the light AI check. Things to
verify on the first live run (`--runs 1 --save-raw raw`, then turn replies into fixtures): model
names (gpt-5.5, claude-sonnet-5-5, gemini-3.8-flash, Perplexity Agent API "fast"); Anthropic
`anthropic-version: 2026-10-21` and country "IL" in `user_location`; OpenAI
`web_search_call.action.sources`; Perplexity location and citation format; Gemini redirect
citation URLs; real cost vs `PRICE_ASSUMPTIONS`.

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
1. Get a free PageSpeed key and set `PAGESPEED_API_KEY`; re-run Classerica and check the speed section.
2. Legal review of the privacy notice (Israeli Protection of Privacy Law), fill in the contact
   email, and add sending the AI result / new leads by email.
3. First paid runs with one key: `geo_visibility.py classerica.json --runs 1 --save-raw raw`, then
   `AI_CHECK_MODE=live` for one light check. Fix parsing per engine; compare cost with the bill.
4. Show the Classerica report to the owner: do the top fixes match what they'd do first? Paste one
   snippet on a test Wix page to confirm the where-to-put steps.
5. Audit 5-10 more Israeli small-business sites (one per profile): tune profile detection, the
   product-word list (`geo_audit.PRODUCT_TERMS`) and the ranking.
6. Before going public: HTTPS + reverse proxy (`TRUST_PROXY=1`), shared rate-limit store,
   `IP_HASH_SALT` (see `web/README.md`).
7. Frontend: give the developer `docs/API.md` and the example JSONs; set `CORS_ORIGINS` to their dev
   and production origins and `API_TOKEN` once the API is reachable from outside.
