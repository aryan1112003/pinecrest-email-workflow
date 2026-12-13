# Three short answers

### 1. Where would your workflow give a wrong answer, and how would a teammate catch it?
In real test runs QA blocked every hard error the model made (wrong link domains, "9 x 10 in" for a 9 x 15 bag,
"rated to 200F", an invented "30% discount"), so the weak spot is softer: qualitative claims with no number or banned
word, like calling the 20F bag "great for winter trips", which only the AI fact-checker can catch and which it can
miss. The other weak spot is bad input: QA checks the copy against the CSV, so a stale price or description can PASS
and still be wrong on the live site. A teammate catches both with the 2-minute human check in the SOP: click the
button link, compare the price with the live page, and read each claim against the product page. Anything the tool
is unsure about is already flagged yellow (REVIEW) or red (FAIL) in the report, with the exact sentence quoted.

### 2. Roughly how much time would it save per week compared with doing the task by hand? Show your math.
By hand, one product's flow (3 emails × 3 subject lines, a preview line and a body) takes about **45 min** to write
and **15 min** to check prices, links and specs against the product page, so **~60 min per product**. With the
workflow it is about **2 min** to run plus **~10 min** of human review, so **~12 min per product**, saving **~48 min
per product**. If the team builds or refreshes flows for **5 products a week** (new arrivals, price changes, seasonal
swaps), that is 5 × 48 min ≈ **4 hours saved per week**. Back-filling a catalog is where it really pays off:
200 SKUs would be roughly 200 h by hand versus about 40 h of review, and the AI cost is a few cents per product.

### 3. What would you build next for this team, and why?
I'd connect the two ends so nobody copies and pastes. I'd pull products straight from the Shopify product feed, so
prices and descriptions are always live (this removes the stale-CSV risk from answer 1), and push PASS flows into
Klaviyo as **draft** templates with the subject lines set up as an A/B test. Then I'd feed the open and click results
back weekly, so the brand-voice prompt learns which subject styles actually win for Pinecrest customers. That turns a
copy generator into a closed loop that gets better every week, and the same pipeline (data in → AI → automatic QA
→ human approve) can be reused for the SEO meta tags and the weekly PPC search-term review.
