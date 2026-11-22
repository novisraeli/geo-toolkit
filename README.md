# GEO toolkit (proof of concept)

Two tools for checking how visible a business is to AI assistants.

| File | What it does |
|---|---|
| `geo_audit.py` | Scans a website for 15 things AI assistants look for and writes an HTML report. Understands English and Hebrew sites. |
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
.venv\Scripts\python.exe -m pytest -q tests/test_visibility.py     # Windows
python -m pytest -q tests/test_visibility.py                       # Mac / Linux
```

The tests run offline: they remove API keys from the environment and block network calls. The
API replies they use are in `tests/fixtures/visibility/<engine>/`, shaped like the examples in
each provider's docs. Replace them with real replies from `--save-raw` once you have some.

## Things to know

- Model names change often. Update them in the `engines` section of the config if a call fails.
  Claude's effort level is set there too (`"effort": "medium"`).
- The country in the config (`"country": "IL"`) localises search on ChatGPT, Claude and
  Perplexity. Gemini's Google Search grounding has no location setting.
- API answers approximate what people see in the chat apps; they aren't identical.
- AI answers vary between runs, which is why each question is asked more than once.
- The audit's hours/prices checks matter less for B2B manufacturers like Classerica.
