# Plan: Pinecrest Outdoor take-home (AI & Automation Specialist)

## 1. What the brief asks for

| Part | Requirement | How this plan covers it |
|---|---|---|
| A | Build ONE working AI workflow for a marketing task | **Option 1: Email.** A browse-abandonment flow generator with automatic QA |
| A, Option 1 | Takes **any** product row and produces a **3-email** browse-abandonment flow | `run.py` reads any CSV with the 5 standard columns. One flow per row, or a single SKU with `--sku` |
| A, Option 1 | For each email: **3 subject options, preview text, body copy** | A strict JSON schema is enforced on the model output and checked again in QA |
| A, Option 1 | Automatic QA: **missing links, prices that don't match, unsupported claims** | `qa.py`: deterministic link, price and spec checks, a risky-claim scan, and an LLM "fact-checker" pass |
| B | Workflow others can run on new data | GitHub-ready repo, `run.bat` for double-click, CSV in and report out, no code edits needed |
| B | 5-minute screen recording | `RECORDING_SCRIPT.md`, a minute-by-minute script to record in Loom |
| B | One-page SOP for a non-technical teammate | `SOP.md` |
| B | Three short answers (3–5 sentences each) | `ANSWERS.md` |

### Why Option 1
* It is the option where the AI does the most real work (creative copy), so the job's core skill shows best.
* It also needs the most serious guardrails (prices, links, invented claims), which shows the "automation you can trust" side.
* Options 2 and 3 are mostly rule-checking (character counts, ROAS thresholds). Those rules are reused here inside the QA layer anyway.

## 2. How it works

```
products.csv ──► 1. Load & validate rows ──► 2. Generate flow (LLM, JSON schema)
                    (missing URL/price?)          3 emails × {3 subjects, preview, body, CTA}
                                                         │
                                                         ▼
                                              3. QA (automatic)
                                                 a. Structure: 3 emails, 3 subjects each, lengths
                                                 b. Links: CTA present, matches product URL, domain allow-list
                                                 c. Prices: every $ amount == product price
                                                 d. Specs: every number+unit appears in description
                                                 e. Risky words: discounts, warranties, "waterproof", "best"…
                                                 f. LLM fact-check: each product claim vs. description
                                                         │
                                         FAIL? ──► 4. Auto-fix: up to 2 rewrites with the QA errors as feedback; keep the best draft
                                                         │
                                                         ▼
                                              5. Outputs per product + one HTML report
                                                 output/<run>/report.html  (open in browser)
                                                 output/<run>/<SKU>/flow.md, flow.json, qa.json
                                                 output/<run>/summary.csv   (PASS / REVIEW / FAIL)
```

### The 3-email flow
| # | Send time after browse | Job | Angle |
|---|---|---|---|
| 1 | +2 hours | Reminder | "Still thinking about the {name}?" Picture plus 1–2 key specs and a CTA back to the product |
| 2 | +1 day | Educate | Turn the description's specs into real trail benefits (what 3.1 oz *means* in a pack) |
| 3 | +3 days | Last nudge | Short, low pressure, invites a reply with questions. **No invented discount or urgency** |

### Guardrails built into the prompt (prevention)
* Use only facts from the product row plus an optional, editable `config.json → store_facts` list (empty by default).
* No discounts, free shipping, warranties, reviews, ratings, stock levels or "best/#1" claims unless they are in `store_facts`.
* The price must be written exactly as given (`$189.00` or `$189`).
* The CTA URL must be the product URL. Allowed merge tags: `{{ first_name }}`, `{{ unsubscribe_url }}`.
* The model also returns a `claims` list (each product claim plus the exact description words that back it). QA uses this list for traceability.

### QA checks (detection)
| Check | Type | Severity |
|---|---|---|
| Row missing name/price/URL/description, bad URL, non-numeric price | deterministic | FAIL (row skipped) |
| Not exactly 3 emails / 3 subjects; empty preview/body | deterministic | FAIL |
| CTA link missing, or ≠ product URL, or outside `pinecrest.example` | deterministic | FAIL |
| Any `$` / `USD` amount ≠ product price | deterministic | FAIL |
| Number + unit (oz, lb, in, min, F, BTU, L, °) not in description | deterministic | FAIL |
| Risky phrase (e.g. "% off", "free shipping", "lifetime", "waterproof", "best") not backed by description/store_facts | deterministic | REVIEW |
| Unfilled placeholders (`[Name]`, `{{foo}}` not allowed, `TODO`) | deterministic | FAIL |
| Subject > 60 chars, preview outside 35–140 chars | deterministic | REVIEW |
| LLM fact-checker finds a claim not supported by description | AI | FAIL |

Status per product: **PASS** (no flags), **REVIEW** (warnings only, a human reads them), **FAIL** (errors left after the auto-fix retry; do not send).

## 3. Tech choices
* **Python 3.10+ CLI.** Runs on any laptop, nothing to host, easy to schedule or call from n8n/Make (Execute Command or HTTP).
* **Model providers, chosen in `.env`:**
  * `anthropic` (default): Claude Sonnet 5.5 for writing and for fact-checking. Uses forced tool-use, so the JSON is always valid.
  * `openai`: any OpenAI-compatible endpoint (OpenAI, Groq, or local **Ollama** at `http://localhost:11434/v1`).
  * `gemini`: Google Gemini `gemini-3.5-flash` (OpenAI-compatible endpoint), with optional backup keys.
  * `mistral`: Mistral `mistral-medium-latest`.
  * `sarvam`: Sarvam AI `sarvam-105b` through its OpenAI-compatible endpoint.
  * `FALLBACK_PROVIDERS` lists other real AIs to try when the main one is out of credit or quota. There is never a canned fallback.
  * Online only: there is no offline mode. `--inject-errors` plants known defects in a **real** AI draft to prove QA catches them.
* **Outputs a marketer can use:** an HTML report (open in browser), Markdown to paste into Klaviyo or Shopify Email, JSON for automation, and a CSV summary.
* **Tests:** 263 fast tests (defect matrix, fuzzing, hostile inputs, security, black-box end-to-end runs of the real program, failure modes) plus 13 live tests against the real AI.

## 4. Repo layout
```
pinecrest-email-workflow/
├── PLAN.md                  ← this file
├── README.md                ← setup + how it works (technical)
├── SOP.md                   ← one-page SOP (non-technical)
├── ANSWERS.md               ← the three short answers
├── RECORDING_SCRIPT.md      ← 5-minute Loom script
├── run.py                   ← entry point
├── run.bat                  ← double-click runner for Windows
├── config.json              ← brand voice, send delays, store_facts, allowed domains
├── .env.example             ← API key + provider settings
├── requirements.txt
├── data/
│   ├── products.csv         ← the 5 products from the brief
│   └── new_products_example.csv ← unseen data, proves it runs on new rows
├── pinecrest_email/
│   ├── loader.py            ← CSV read + row validation
│   ├── prompts.py           ← writer + fact-checker prompts, JSON schema
│   ├── providers.py         ← anthropic / gemini / mistral / sarvam / openai-compatible + fallback
│   ├── generator.py         ← generate → QA → auto-fix loop
│   ├── qa.py                ← all QA rules
│   └── report.py            ← HTML / Markdown / CSV output
└── tests/
    └── test_qa.py
```

## 5. Build order (status)
1. ✅ Data files and config
2. ✅ Loader with row validation
3. ✅ QA module, written **before** the generator so the rules define "good"
4. ✅ Prompts and providers (Anthropic, Sarvam, OpenAI-compatible)
5. ✅ Generator with the auto-fix retry loop (the previous draft and its QA errors go back to the writer)
6. ✅ Reports (HTML, MD, JSON, CSV)
7. ✅ CLI and `run.bat` (double-click or drag-and-drop a CSV), plus a local web app (`start_ui.bat`): choose or drop a CSV, tick products, run, live progress, results and past runs
8. ✅ Tests: 276 passing (263 fast + 13 live). Writing them found and fixed 29 real bugs:
    - QA gaps: link spoofing, other currencies, template leftovers
    - loader bugs: shifted columns, bad prices, duplicate SKUs
    - security: path traversal, unsafe links, CSV formula injection
    - end-to-end and browser checks: two runs started in the same second could share one output folder; garbled links like `pinecrest.example:24.0` were clickable in the report; the report header named the model twice
9. ✅ Docs: README, SOP, ANSWERS, RECORDING_SCRIPT
10. ✅ Real run with Sarvam `sarvam-105b`: brief data, then new data. Tuned from the results:
    - placeholder-copy check
    - graded fact-checker verdicts
    - temperature 0
    - keep the best draft
    - 2 fix rounds

## 6. Submission checklist
- [ ] Push `pinecrest-email-workflow/` to a public GitHub repo
- [ ] Add `ANTHROPIC_API_KEY` to `.env`, run `run.bat`, check `report.html`
- [ ] Record the 5-minute Loom following `RECORDING_SCRIPT.md`
- [ ] Export `SOP.md` to PDF (one page) if they want a doc
- [ ] Paste `ANSWERS.md` into the submission email
