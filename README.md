# GEO toolkit (proof of concept)

Two tools for checking how visible a business is to AI assistants.

| File | What it does |
|---|---|
| `geo_audit.py` | Scans a website for 15 things AI assistants look for and writes an HTML report. Understands English and Hebrew sites. |
| `geo_visibility.py` | Asks ChatGPT, Claude, Gemini and Perplexity real customer questions (with web search on) and measures whether the business is mentioned, whether its site is cited, and who gets recommended instead. |
| `classerica.json` | Test config for Classerica: 10 questions in Hebrew and English. Copy it to make configs for other businesses. |

## Setup

```
pip install requests beautifulsoup4
```

## 1. Website audit (free, no keys needed)

```
python geo_audit.py https://www.classerica.com/
```

Opens nothing by itself; open `geo_report.html` in your browser.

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
python geo_visibility.py classerica.json --runs 1          # cheapest first test
python geo_visibility.py classerica.json --extract         # full run, also lists competitors named
```

**Cost:** questions × engines × runs = number of paid API calls, each with web search.
The Classerica config is 10 × 4 × 2 = 80 calls. Start with `--runs 1` and one key,
and check each provider's current pricing.

`--extract` uses a small Claude model (needs `ANTHROPIC_API_KEY`) to list the businesses each answer names.

## Things to know

- Model names change often. Update them in the `engines` section of the config if a call fails.
- API answers approximate what people see in the chat apps; they aren't identical.
- AI answers vary between runs, which is why each question is asked more than once.
- The audit's hours/prices checks matter less for B2B manufacturers like Classerica.
