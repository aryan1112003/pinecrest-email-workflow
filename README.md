# Pinecrest Outdoor: browse-abandonment email generator with automatic QA

**Take-home, Part A, Option 1 (Email).** Give it any product row and it writes a 3-email browse-abandonment
flow. Each email gets **3 subject line options, preview text and body copy**. It then **QA-checks the result
automatically** for missing or wrong links, prices that don't match the data, and claims the product
description doesn't support. If QA finds errors, it sends them back to the AI for up to two automatic fixes, then
keeps the best draft.

```
products.csv ─► validate rows ─► AI writes flow (strict JSON) ─► QA ─► FAIL? ─► AI fixes (≤2) ─► report.html
                                                                │                                 flow.md / flow.json
                                                                └─ 8 deterministic checks + AI fact-checker   summary.csv
```

* Non-technical teammates: see **[SOP.md](SOP.md)**.
* Design and reasoning: **[PLAN.md](PLAN.md)**.
* Written answers: **[ANSWERS.md](ANSWERS.md)**.

---

## Quick start (5 minutes)

```bash
# 1. Python 3.10+  ->  install dependencies
pip install -r requirements.txt

# 2. Add your key
cp .env.example .env          # set PROVIDER and paste the matching key (Claude, Gemini, Mistral, Sarvam, OpenAI-compatible)

# 3. Run on the brief's 5 products and open the report
python run.py --open
```

On Windows you can **double-click `run.bat`** instead, or **drag any CSV onto `run.bat`**.

### Web app (for non-technical teammates)
```bash
python app.py                 # or double-click start_ui.bat; opens http://127.0.0.1:8765
```
A one-page app in the browser: pick a file from `data/` or drop in a CSV, see every row checked before anything runs
(rows with a missing price or bad link are shown in red and can't be ticked), tick the products, click **Write emails**,
watch live progress, then see PASS / REVIEW / FAIL per product with **Open full report**, `flow.md` for Klaviyo and
`summary.csv`. Past runs are listed for reopening. It uses only the Python standard library and runs the same `run.py`
as the command line, so the results are identical.
Safety: it listens on this computer only (127.0.0.1), never shows API keys, refuses other host names (DNS rebinding),
needs a custom header on every write (so another website can't start a run and spend your AI credit), only reads
product files from `data/` or its own uploads, and serves the report with a no-scripts Content-Security-Policy.

The workflow is **online only**: every run uses a real AI model (there is no offline or template mode).

### Prove the QA works on real output
```bash
python run.py --sku PC-102 --inject-errors --open
```
This lets the AI write a real draft, then plants 5 known defects in it: an unknown merge tag, a wrong price, a
button link to another website, an invented "1 oz" spec, and "waterproof / free shipping" claims. The log and the
report show which QA check caught each one (expected 5/5), then the real AI repairs the draft.

### Other options
| Command | What it does |
|---|---|
| `python run.py --input data/new_products_example.csv` | Run on new data (includes a bad row that gets SKIPPED) |
| `python run.py --sku PC-102 --sku PC-105` | Only some products |
| `python run.py --provider gemini` | Use Google Gemini (`gemini-3.5-flash`, key from aistudio.google.com) |
| `python run.py --provider mistral` | Use Mistral (`mistral-medium-latest`, needs a paid API plan) |
| `python run.py --provider sarvam` | Use Sarvam AI (`sarvam-105b`, key from dashboard.sarvam.ai) |
| `python run.py --provider openai --model gpt-4o-mini` | Use OpenAI instead of Claude |
| `OPENAI_BASE_URL=http://localhost:11434/v1 python run.py --provider openai --model llama3.1` | Free, local model via Ollama |
| `python run.py --max-fixes 3` | Allow 3 auto-fix rounds (default 2; `0` turns auto-fix off) |
| `python run.py --no-fact-check` | Skip the AI fact-checker (cheaper; deterministic QA still runs) |

Exit code: `0` means everything is PASS or REVIEW, `1` means something FAILED or errored, `2` means a setup or input problem.
Automation tools can rely on these codes.

---

## Input

A CSV with these columns (the brief's table, saved from Excel or Google Sheets as CSV):

| SKU | Name | Price (USD) | Description | URL |
|---|---|---|---|---|
| PC-102 | Ember Mini Camp Stove | 49.00 | Canister stove, 3.1 oz, boils 1L in 3.5 min, piezo igniter | https://pinecrest.example/ember-stove |

Common header variations (`Price`, `Product Name`, `Link`…) are accepted. Rows with a missing or invalid name,
price, description or URL are **SKIPPED** and reported. They never reach the AI.

## Output

Each run writes to `output/<date_time>/`:

| File | For |
|---|---|
| `report.html` | **People.** One page with every product: status, QA flags highlighted, and all 3 emails laid out |
| `<SKU>/flow.md` | Copy-paste into Klaviyo, Shopify Email or Mailchimp |
| `<SKU>/flow.json` | Machines: subjects, preview, body, CTA, plus the claims and evidence list |
| `<SKU>/qa.json` | Every QA issue and the auto-fix history |
| `summary.csv` | One row per product: status, error and warning counts, issues |

**Statuses:** `PASS` (no flags) · `REVIEW` (warnings only, a human decides) · `FAIL` (errors left after auto-fix,
do not send) · `SKIPPED` (bad input row) · `ERROR` (API problem).

---

## How the QA works

The QA works in two layers. **Prevention** comes from the prompt: the model is told the hard rules and has to
list every claim with the evidence it quotes. **Detection** comes from QA that doesn't trust the model.

| # | Check | How | Severity |
|---|---|---|---|
| 1 | **Structure**: exactly 3 emails, 3 different subjects, preview and body present, no placeholder copy (`...`, `<subject line>`, `N/A`), body at least 20 words | code | error |
| 2 | **Links**: CTA present; every link (CTA and body) points to *this* product's URL on `pinecrest.example`. UTM params and trailing slashes are OK | code | error |
| 3 | **Prices**: every `$`, `USD`, `dollars` amount in subjects, preview, body and CTA must equal the product price | code | error |
| 4 | **Specs**: every *number + unit* (oz, lb, in, min, F/°F/degree, BTU, L, %, person, season…) must exist in the name or description. Catches rounding ("3 oz"), conversions ("88 g") and inventions ("under 3 minutes") | code | error |
| 5 | **Placeholders**: `[First Name]`, unknown `{{ tags }}`, `TODO` | code | error |
| 6 | **Risky phrases**: discounts, free shipping, warranty, "waterproof", "best", "only a few left"… unless backed by the description or `store_facts` | code | warning |
| 7 | **Lengths**: subject ≤ 60 chars, preview 35–140 chars, body ≤ 180 words; product name appears | code | warning |
| 8 | **Evidence trace**: the evidence the model quoted for each claim must really be in the product data | code | warning |
| 9 | **AI fact-checker**: a *separate* model call that never saw the writing prompt reads only the product data and the emails, and labels every claim: supported / opinion (ignored), **stretch** (a benefit that goes a bit beyond a listed fact), **unsupported** (a new fact) or **contradicts** (a changed number, name or size) | AI | contradicts / unsupported = error, stretch = warning |

Checks 1–8 are deterministic, so they give the same answer every run. Check 9 catches the qualitative inventions
that code can't, like "perfect for winter camping" or "pitches in seconds".

**Auto-fix keeps the best draft, not the last one.** Each retry is given the best draft so far plus its QA flags.
Drafts are ranked by broken structure first, then error count, then total flags, so a "fix" that makes things worse
is thrown away.

### What QA caught in real runs (Sarvam `sarvam-105b`)
Wrong domains in links (`pinecrest.com`, `pinecrest.step`, `pine2.example`), changed specs ("9 x 10 in" for 9 x 15,
"3.2 min" for 3.5, "rated to 200F", "9.9 oz"), a garbled merge tag (`{{ first_103 }}`), an invented "30% discount",
"pitch it without stakes" for a freestanding tent, and drafts that just copied the template's placeholder text.
None of these reached a PASS.

### Same products on Gemini (`gemini-3.5-flash`)
All 5 brief products came out with **0 errors on the first draft**: exact specs, exact price, correct link, no
auto-fix needed (25–93 s per product on the free tier). The only flag was the word "best" in the email sign-off
"Best,". That was a QA false alarm, now fixed (sign-offs are ignored, "the best stove" is still flagged), and with
it all 5 re-check as **PASS**.

## Configuration (`config.json`): no code changes needed
* `brand_voice`: the tone of the copy.
* `emails`: the send delay and goal of each of the 3 emails.
* `store_facts`: store-wide policies the copy **may** mention, e.g. `"Free shipping on orders over $75"`. Empty by
  default, so the AI can't invent offers.
* `allowed_link_domains`, `allowed_merge_tags`, `limits`, `risky_phrases`.

## Project layout
```
run.py                 CLI entry point          run.bat     Windows double-click / drag-and-drop
app.py, ui/index.html  local web app            start_ui.bat  double-click to open the web app
config.json            brand + rules            .env        provider + API key (not committed)
pinecrest_email/
  loader.py            CSV -> validated products
  prompts.py           writer + fact-checker prompts, JSON schemas
  providers.py         Claude (tool-use JSON) | Gemini / Mistral / Sarvam / OpenAI / Ollama (OpenAI-compatible),
                       backup keys and the real-AI fallback chain
  defects.py           plants known defects in a real draft for the --inject-errors demo
  generator.py         write -> QA -> fact-check -> auto-fix loop
  qa.py                all deterministic QA rules
  report.py            HTML / Markdown / JSON / CSV outputs
tests/                 297 tests: 284 fast tests + 13 live tests against the real AI (see Tests)
```

## Tests
```bash
pip install -r requirements-dev.txt
python -m pytest              # everything: 284 fast tests, then 13 live tests that call the AI in .env
python -m pytest -m "not live"   # fast tests only (no internet needed, ~3 min)
python -m pytest -m live         # live tests only (~2 min, a few cents)
```
Live tests are skipped, and listed as skipped, when `.env` has no key. If the key is valid but the account has no credit (or the key is wrong), the run stops after the first call with a clear message instead of failing every product.

| Suite | What it proves |
|---|---|
| `test_defect_matrix.py` | **60 planted defects**, one per case: wrong or spoofed links (`pinecrest.example.evil.com`, `user@host`, homoglyph, `http://`, `javascript:`, bare domains), prices in every format (`USD 45`, `45$`, `€45`, `$ 39`), rounded, converted or negative specs, template leftovers (`{% %}`, `<name>`, `{{ FIRST_NAME }}`). Each must be caught by the right check, at the right severity, in the right email, with no unrelated check firing. 17 legitimate variants (UTM links, `$49`, `3.10 oz`, `1 liter`…) must **not** be flagged. |
| `test_hardening.py` | **Property-based fuzzing** (Hypothesis, 300 random cases each): no model output can crash QA; every non-matching price is caught; the real price in any format never is; HTML is always escaped. **Hostile files**: unquoted commas, BOM, ANSI encoding, `1e3`/`NaN`/`49.999` prices, duplicate SKUs, `http://`, spoofed product URLs. **Security**: a SKU like `../../x` can't write outside the output folder; `javascript:` links are never rendered as clickable; `summary.csv` is safe from spreadsheet formula injection. **CLI contract**: exit codes 0/1/2 and outputs. **Failure modes**: network errors mid-run, fact-checker outage, garbage AI output. |
| `test_e2e.py` | **The real program, black-box.** Each test copies the project into a fresh folder (no `.env`, a path with spaces and accents), starts `python run.py` as its own process and points it at a local stand-in AI server that speaks the same HTTP API as Gemini, Mistral and Sarvam. Covers: the brief's acceptance criteria checked on the written files (3 emails × 3 subject lines, preview, body, button to the product, QA verdict, report); what goes over the wire (key, JSON mode, temperature 0); a lying AI caught and repaired by the auto-fix; an AI that keeps lying is blocked with exit code 1; garbage replies never become a PASS; server errors retried; backup key and full fallback chain over real HTTP; no credit stops after one product but still writes the report; fresh install without `.env`; an Excel (ANSI) file with an accented name and a bad row; three people running at the same moment; same input gives the same verdicts; a 60-product catalogue; the HTML report is well-formed, opens offline and escapes hostile product text. |
| `test_ui.py` | **The web app over HTTP**, as the page uses it: settings never reveal keys; sample files and previews; uploads (accents, wrong columns, empty, too big); security (missing app header, foreign host names, path traversal to `run.py`/`.env`, runs pointed at arbitrary files); a full run started from the UI with live progress, results, report with no-scripts CSP, `flow.md` and `summary.csv` download; one run at a time; a reloaded page re-attaches to the running job; a missing key is shown, not hidden. |
| `test_qa.py`, `test_providers.py` | Unit tests for each rule, the loader, provider parsing and retries, best-draft selection. |
| `test_live.py` | **Real AI.** Output contract, all 7 valid products end to end, an **independent oracle** (written without `qa.py`) re-checks every draft QA let through, the real fact-checker catches planted false claims and doesn't flag faithful copy, planted defects in a real draft are caught and repaired, a bad key fails fast, and `python run.py` runs start to finish on the real AI with the exit code, console summary and every output file agreeing. |

Fast tests use a scripted fake model that lives only in `tests/fakes.py`; it is not part of the shipped workflow.

## Using it from n8n / Make / Zapier
The CLI is designed to sit behind an automation:
* **n8n**: a *Schedule* or *Google Sheets* trigger exports products to CSV, then an *Execute Command* node runs
  `python run.py --input /data/products.csv --out /data/out`, then *Read Binary File* reads `summary.csv` and
  `<SKU>/flow.json`, then an *IF* node on status: PASS goes to a Klaviyo draft, FAIL or REVIEW goes to a Slack message to the marketer.
* The exit code (`0` or `1`) is a simple go/no-go signal.

## Model notes
* **Fallbacks, real AI only.** Set `FALLBACK_PROVIDERS=mistral,sarvam` in `.env` and the run moves to the next
  provider when the current one can't be used at all: key refused, no credit, or quota used up. A provider can
  also have backup keys (`GEMINI_API_KEY_BACKUP=key2,key3`), tried before moving on. The log says each switch,
  and `run.json` records which AI wrote the copy. There is **never** a canned or template fallback: if every AI
  fails, the product is marked ERROR. Temporary errors (server 500, a slow reply) don't trigger a switch.
* **Gemini** (`gemini-3.5-flash`) gave the cleanest copy in testing: exact specs, price and link on the first draft.
  Thinking is turned off (`GEMINI_REASONING_EFFORT=none`) for speed. Even so, the free tier can take 1–2 minutes per call.
* **Claude** uses forced tool-use, so its JSON always matches the schema.
* **OpenAI-compatible models (Gemini, Mistral, Sarvam, Ollama…)** are shown a filled-in example of the output shape instead of a raw
  JSON Schema (smaller models tend to copy a schema back). Replies that aren't valid JSON or are missing keys are
  retried up to 3 times. JSON mode and temperature 0 are used: on `sarvam-105b`, errors per product went from 0–1 at
  temperature 0 to as many as 15 at 0.6. Override with `TEMPERATURE` or `MAX_OUTPUT_TOKENS` in `.env`.
* With `sarvam-105b` expect more REVIEW/FAIL results than with Claude. It sometimes garbles URLs and numbers, and its
  subject lines can end mid-word. QA blocks the garbled facts, but cut-off subjects are only caught by a human read.

## Known limits
* Qualitative claims are only caught by the AI fact-checker, which is good but not perfect. A human still reads
  anything in `REVIEW` and spot-checks `PASS`.
* Prices written in words ("under two hundred bucks") are not caught by the price regex. The fact-checker usually
  flags them.
* QA checks against the CSV, not the live site. If the CSV is stale, the copy will be "correct" but wrong.
