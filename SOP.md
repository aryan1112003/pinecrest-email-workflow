# SOP: Writing browse-abandonment emails with the Pinecrest email tool

**What it does:** For each product in a spreadsheet it writes the 3 "you looked at this" emails (3 subject lines,
preview text and body each) and checks them for wrong prices, wrong or missing links and made-up claims.
**Time:** ~2 min to run, ~10 min reading per product. **Who to ask:** the AI & Automation Specialist.

---

### One-time setup (10 minutes, do once per computer)
1. Install **Python** from python.org. During the install, **tick "Add Python to PATH"**.
2. Get the `pinecrest-email-workflow` folder (download ZIP from GitHub → right-click → *Extract All*).
3. Double-click **`start_ui.bat`**. The first time, it creates a settings file and opens it in Notepad.
4. In Notepad, set `PROVIDER=` to the AI you were given a key for (`anthropic`, `gemini`, `mistral` or `sarvam`) and
   paste the key on its line (for example `GEMINI_API_KEY=`), then **save (Ctrl+S) and close**.
   *Never share this key or paste it in Slack.*

### Every time you need emails
1. **Prepare the products.** Open `data/products.csv` in Excel or Google Sheets. Keep the 5 column headings exactly:
   `SKU, Name, Price (USD), Description, URL`. Add or replace rows, one product per row.
   * The price is a plain number, e.g. `49.00`. The URL is the full product page link.
   * **The description is the only source of facts.** If it isn't in the description, the emails can't say it.
   * Save as **CSV** (Excel: *File → Save As → CSV UTF-8*).
2. **Run it.** Double-click **`start_ui.bat`**. The app opens in your browser (keep the black window open).
   Click a file under **1. Choose the products**, or drop your CSV there. Untick any product you don't want, then
   click **Write emails**. Progress shows live; when it finishes, the results appear with an **Open full report** button.
   *(No browser needed? Double-click `run.bat`, or drag a CSV onto it: the report opens when done.)*
3. **Read the results table, then the full report.**

| Status | What it means | What you do |
|---|---|---|
| 🟢 **PASS** | All checks passed | Read it once for tone, then use it |
| 🟡 **REVIEW** | Only warnings (e.g. a subject a bit long, the word "best") | Read the yellow notes, edit if needed, then use it |
| 🔴 **FAIL** | Errors left after the tool tried to fix itself twice | **Don't use it.** Run again, or fix the red items by hand. If a red note is clearly harmless (e.g. it flags "here is the link"), you may overrule it |
| ⚪ **SKIPPED** | That spreadsheet row is incomplete (e.g. no price) | Fix the row, save, run again |
| 🔴 **ERROR** | Couldn't reach the AI (key, internet, quota) | Check the key in `.env` and your internet, then run again |

4. **Human check (always, even for PASS). Takes 2 minutes per product:**
   - [ ] Click the button link in the report. Does it open the right product?
   - [ ] Is the price in the email the same as on the live website today?
   - [ ] Does every claim match the product page? Nothing about discounts, shipping, warranty or reviews.
   - [ ] Does it sound like Pinecrest? Do the subject lines read as full sentences (not cut off)? Pick your favourite of the 3.
5. **Use the copy.** In the run folder, open `<SKU>/flow.md` and copy each email into Klaviyo or Shopify Email
   (subject, preview text, body, button link). Set the delays shown: **+2 hours, +1 day, +3 days** after browse.
   Send yourself a test email before turning the flow on.

### Where things are
* Results: `output/<date and time of run>/`, a new folder per run. To change tone, send times or allowed offers,
  ask the specialist to update `config.json`. Don't edit the code files.

### If something goes wrong
* *"Python is not installed"*: redo setup step 1 and make sure "Add to PATH" is ticked.
* *"CSV is missing column(s)"*: a heading was renamed. Restore the 5 headings exactly.
* Same product keeps FAILing: read the red notes. Usually the description is thin or has a typo. Fix it, run again.
