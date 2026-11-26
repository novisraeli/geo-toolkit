# Website (proof of concept)

A small-business owner pastes their website address and gets a free, plain-language report on
their SEO and their readiness for AI assistants (GEO), with the fixes that matter most first.
Hebrew first (right-to-left) with an English version. It's a lead magnet for a "we fix it for you"
service: the light AI-presence check needs an email, and every report ends with a contact form.

## Run it

```
pip install -r requirements.txt
python -m uvicorn web.app:app --port 8000          # then open http://localhost:8000
```

Windows: `.venv\Scripts\python.exe -m uvicorn web.app:app --port 8000`.
Hebrew is at `/`, English at `/en`. Reports are at `/r/<id>` (Hebrew) and `/en/r/<id>` (English); the
same report and the AI-check result switch language with the link at the top. The privacy notice is
at `/privacy` and `/en/privacy` (a DRAFT pending legal review; fill in the contact email).

**Offline demo:** set `DEMO_SITE=1` and every audit reads a bundled sample site (a bakery in
Ra'anana, in `web/demo_site/`) instead of the internet, with a canned PageSpeed answer.

```
# PowerShell
$env:DEMO_SITE="1"; .venv\Scripts\python.exe -m uvicorn web.app:app --port 8000
```

## What runs where

| Part | Module | Without it |
|---|---|---|
| Website audit (GEO checks, ranked fixes, snippets) | `geo_audit.py` (+ `geo_fixes.py`) | required |
| SEO checks + Google PageSpeed / Core Web Vitals | `geo_seo.py` | SEO score and speed show "coming soon" |
| Light AI-presence check (after email) | `geo_ai_light.py` | the email is still saved; the visitor is told it's coming soon |

`web/engine.py` imports the optional modules when first used, so they light up after a server
restart. Each audit crawls the site once (`geo_audit.crawl`) and hands the snapshot to
`geo_audit.audit_from_snapshot` and `geo_seo.seo_from_snapshot`, so every page is parsed once
(Classerica: about 3 seconds in all). The audit's business facts (name, category such as "יצרן
קלסרים וציוד משרדי", city, profile) are what the AI check asks about. When geo_seo ran, its links and
title / description checks replace the audit's own in the SEO section, so a finding shows once.

## Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `DEMO_SITE` | off | `1` = audit the bundled sample site, no internet needed |
| `AI_CHECK_MODE` | `demo` | `live` = real (paid) AI questions. Anything else = sample answers, clearly labelled, nothing spent. Keys are ignored in demo mode. |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `PERPLEXITY_API_KEY` | | Used only when `AI_CHECK_MODE=live`, for the engines in `AI_CHECK_ENGINES` |
| `AI_CHECK_ENGINES` | `gemini,perplexity` | 1-2 engines for the light check |
| `AI_CHECK_DAILY_LIMIT` | 20 (geo_ai_light) | Paid light checks per rolling 24 hours |
| `AI_CHECK_DAILY_USD` | 2.00 (geo_ai_light) | Estimated dollars per rolling 24 hours |
| `AI_CHECKS_PER_IP_PER_DAY` | 5 | AI-check requests per visitor IP per day |
| `PAGESPEED_API_KEY` | | Google PageSpeed Insights key (free). Without it Google refuses every call (no keyless quota) and the speed section says a key is needed |
| `RUN_PAGESPEED` | on | `0` to skip PageSpeed |
| `AUDIT_MAX_PAGES` | 5 | Pages per audit, homepage included (max 8) |
| `AUDIT_TIMEOUT_S` | 120 | Total time limit per audit |
| `AUDITS_PER_IP_PER_HOUR` | 15 | Audits per visitor IP per hour |
| `AUDIT_MAX_ACTIVE_PER_IP` / `AUDIT_MAX_ACTIVE` | 2 / 12 | Audits queued or running at once, per IP / overall |
| `AUDIT_WORKERS` | 4 | Audits running in parallel |
| `LEADS_PER_IP_PER_HOUR` | 10 | Contact-form posts per IP per hour |
| `RESULT_TTL_DAYS` | 30 | How long reports are kept |
| `GEO_WEB_DATA_DIR` | `data/` | Where `app.db` lives (gitignored) |
| `TRUST_PROXY` | off | `1` = take the visitor IP from `X-Forwarded-For` (only behind your own proxy) |
| `IP_HASH_SALT` | `geo-web` | Salt for the stored IP hashes; set a secret value in production |

## Data

SQLite at `data/app.db`: `jobs` (reports, deleted after 30 days), `leads` (emails from the AI
check and the contact form, each with its consent box ticked; kept until deletion is asked for),
`ai_checks` (the result in both languages), and geo_ai_light's own `ai_light_checks` budget table.
IPs are stored only as salted hashes. To see the leads:

```
python -c "import sqlite3; [print(r) for r in sqlite3.connect('data/app.db').execute('select created, kind, email, name, phone, url from leads')]"
```

## Security (built as if public)

- **SSRF:** only http/https on ports 80/443, no raw IPs (any notation), no local names, no
  user:password in the address. Every resolved address must be public (private, loopback,
  link-local, CGNAT, multicast, reserved and cloud-metadata ranges are refused, IPv4 and IPv6,
  including IPv4 inside IPv6). Checked when the visitor submits, again on every redirect hop, and
  at connect time: the connection goes to the exact address that was just checked, so DNS
  rebinding fails. Proxy settings from the environment are ignored. Each audit has a deadline and
  a request cap. Code: `web/urlcheck.py`, `web/safe_http.py`.
- **Abuse:** per-IP rate limits (in memory) on audits, AI checks and leads; max 2 running audits
  per IP and a global cap; one AI check per report; geo_ai_light's Budget caps paid checks per
  day, per dollar, per domain and per email; honeypot field on every form.
- **Browser:** strict Content-Security-Policy (no inline scripts or styles, no third-party
  anything), all assets served locally, everything from the scanned site escaped by Jinja,
  JSON-only APIs with a same-origin check, no API docs page.

Before going public: run behind HTTPS and a reverse proxy (`TRUST_PROXY=1`), move the rate limits
to a shared store if you run more than one process, set `IP_HASH_SALT`, have the privacy notice
reviewed and fill in its contact email, and add a way to email the AI result and leads to you.

## Tests

```
.venv\Scripts\python.exe -m pytest -q tests/test_web.py
```

Offline: DNS and sockets are faked for the SSRF tests, the audit engine is faked or runs on the
demo site, and the AI check runs in demo mode.
