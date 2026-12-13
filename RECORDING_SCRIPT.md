# 5-minute Loom script

**Setup before recording:** `.env` has a working key. Delete old folders in `output/`. Open in tabs: the repo
folder, `data/products.csv`, `config.json` and a terminal in the repo folder. Zoom the terminal font up.

| Time | Show | Say (roughly) |
|---|---|---|
| 0:00–0:30 | README diagram | "I picked Option 1, email. It takes any product row, writes a 3-email browse-abandonment flow with 3 subject lines, preview and body per email, then automatically QA-checks links, prices and unsupported claims. If QA finds errors, it sends them back to the AI once to fix." |
| 0:30–1:00 | `products.csv`, `config.json` | "Input is just the product table as CSV. The brand voice, send timing and any real store policies live in config. `store_facts` is empty, so the AI can't invent free shipping or discounts." |
| 1:00–2:15 | Terminal: `python run.py --open` | "Run it on all 5 products." Narrate the log: draft 1 PASS/FAIL, auto-fixing, draft 2. "Each product is one writer call, plus a separate fact-checker call that never saw the writing prompt." |
| 2:15–3:30 | `report.html` | Summary table: statuses and what to do. Open one product: the 3 email cards, the subject options with character counts, the CTA link. Point at any yellow or red flags and the *Auto-fix history* dropdown. |
| 3:30–4:15 | Terminal: `python run.py --provider mock --inject-errors --max-fixes 0 --sku PC-102 --open` | "To prove the QA works, this demo mode plants a wrong price, a wrong link and a 'waterproof' claim." Show them caught in red: price mismatch, link mismatch, missing CTA, fact-checker flag. |
| 4:15–4:45 | Terminal: `python run.py --input data/new_products_example.csv --open` | "New data, no code changes: three new products. One row has no price, so it's SKIPPED and never sent to the AI." |
| 4:45–5:00 | `SOP.md`, `flow.md` | "A teammate double-clicks run.bat, reads the report, does a 2-minute human check, and pastes `flow.md` into Klaviyo. Tests cover every QA rule. That's it." |
