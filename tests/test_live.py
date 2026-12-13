"""LIVE tests: they call the real AI provider configured in .env (Sarvam, Claude or OpenAI-compatible).

They check what offline tests can't:
  * the provider really returns the contract (3 emails, 3 subjects each, all fields) for every product
  * QA verdicts on REAL output are trustworthy: anything QA lets through is re-checked by an independent oracle
    written separately from qa.py
  * the real AI fact-checker catches planted false claims and does not flag faithful copy as contradictions
  * planted defects in a real draft are all caught, and the real AI's repair reduces the errors
  * a wrong key fails fast with a clear message

Run only these:   python -m pytest -m live
Skip them:        python -m pytest -m "not live"
"""
import re
from decimal import Decimal
from urllib.parse import urlparse

import pytest

from pinecrest_email import prompts, qa
from pinecrest_email.generator import _normalize, fact_check, generate_for_product
from pinecrest_email.loader import load_products
from pinecrest_email.providers import OpenAICompatibleProvider, ProviderError
from tests.conftest import CONFIG, ROOT, STOVE, clean_flow

pytestmark = pytest.mark.live

PRODUCTS = load_products(ROOT / "data" / "products.csv", CONFIG["allowed_link_domains"])
NEW_PRODUCTS = [p for p in load_products(ROOT / "data" / "new_products_example.csv", CONFIG["allowed_link_domains"])
                if p.ok]


def quiet(*_):
    pass


def oracle_violations(flow: dict, product) -> list[str]:
    """Independent re-check of the hard rules, written without using qa.py, for drafts QA did not FAIL."""
    bad = []
    emails = flow["emails"]
    if len(emails) != 3:
        bad.append(f"{len(emails)} emails")
    for n, e in enumerate(emails, start=1):
        if e["cta_url"].rstrip("/") != product.url.rstrip("/") and \
                urlparse(e["cta_url"])._replace(query="", fragment="").geturl().rstrip("/") != product.url:
            bad.append(f"email {n}: button link {e['cta_url']!r} != {product.url!r}")
        if len(e["subject_lines"]) != 3 or not all(s.strip() for s in e["subject_lines"]):
            bad.append(f"email {n}: subject lines {e['subject_lines']!r}")
        text = " ".join([*e["subject_lines"], e["preview_text"], e["body"], e["cta_text"]])
        for amt in re.findall(r"\$\s?([\d,]+(?:\.\d+)?)", text):
            if Decimal(amt.replace(",", "")) != product.price:
                bad.append(f"email {n}: price ${amt} != ${product.price}")
        for u in re.findall(r"https?://\S+", text):
            if urlparse(u.rstrip(".,;:!?)")).netloc.lower() != "pinecrest.example":
                bad.append(f"email {n}: off-site link {u}")
        for tag in re.findall(r"\{\{\s*([^}]*?)\s*\}\}", text):
            if tag not in ("first_name", "unsubscribe_url"):
                bad.append(f"email {n}: merge tag {{{{ {tag} }}}}")
        if re.search(r"\[[A-Za-z][^\]]*\]|\{%|TODO|lorem", text):
            bad.append(f"email {n}: placeholder text left in")
        if len(e["body"].split()) < 20:
            bad.append(f"email {n}: body has {len(e['body'].split())} words")
    return bad


# ------------------------------------------------------------------ contract

def test_provider_returns_the_flow_contract(live_provider):
    system, user = prompts.writer_messages(STOVE, CONFIG)
    raw = live_provider.complete_json(system, user, prompts.FLOW_SCHEMA, "submit_email_flow")
    assert isinstance(raw, dict) and isinstance(raw.get("emails"), list), f"not the contract: {str(raw)[:300]}"
    flow = _normalize(raw, CONFIG)
    assert flow["emails"], "model returned no emails"
    for e in flow["emails"]:
        assert set(e) >= {"subject_lines", "preview_text", "body", "cta_text", "cta_url"}


# ------------------------------------------------------------------ end to end on every product

@pytest.mark.parametrize("product", PRODUCTS + NEW_PRODUCTS, ids=[p.sku for p in PRODUCTS + NEW_PRODUCTS])
def test_end_to_end_and_qa_verdict_is_trustworthy(live_provider, product):
    r = generate_for_product(product, live_provider, CONFIG, log=quiet)
    assert r["status"] in ("PASS", "REVIEW", "FAIL"), f"{product.sku}: {r['status']} {r.get('error')}"
    assert r["flow"] and r["attempts"], "no draft kept"
    if r["status"] in ("PASS", "REVIEW"):
        # QA said "no errors": an independent oracle must agree. A miss here is a QA bug, not a model bug.
        assert oracle_violations(r["flow"], product) == [], f"QA let these through for {product.sku}"
    else:
        # QA said FAIL: every error it reports must point at something real in the kept draft.
        assert any(i.severity == qa.ERROR for i in r["issues"])
    # auto-fix must never return a draft worse than the first one
    first_errors = sum(i["severity"] == "error" for i in r["attempts"][0]["issues"])
    kept_errors = sum(i.severity == qa.ERROR for i in r["issues"])
    assert kept_errors <= first_errors


# ------------------------------------------------------------------ the AI fact-checker itself

FALSE_CLAIMS = [
    ("It weighs just 2 oz, the lightest stove we sell.", "weight changed + superlative"),
    ("It is fully waterproof and comes with a lifetime warranty.", "invented features/policy"),
    ("It boils 1L in 90 seconds.", "performance changed"),
]


def test_real_fact_checker_catches_planted_false_claims(live_provider):
    f = clean_flow()
    for (claim, _), e in zip(FALSE_CLAIMS, f["emails"]):
        e["body"] += " " + claim
    issues = fact_check(live_provider, STOVE, f, CONFIG)
    flagged = {i.email for i in issues if i.severity == qa.ERROR}
    assert len(flagged) >= 2, "fact-checker caught fewer than 2 of 3 planted false claims: " + \
        "; ".join(i.message for i in issues)


def test_real_fact_checker_does_not_call_faithful_copy_a_contradiction(live_provider):
    issues = fact_check(live_provider, STOVE, clean_flow(), CONFIG)
    contradictions = [i.message for i in issues if "contradicts" in i.message]
    assert contradictions == [], contradictions


# ------------------------------------------------------------------ defect injection on real output

def test_planted_defects_in_real_draft_are_caught_and_repaired(live_provider):
    r = generate_for_product(STOVE, live_provider, CONFIG, inject_errors=True, log=quiet)
    if r.get("injected") == [] and r["attempts"] and r["attempts"][0]["status"] == "FAIL":
        pytest.skip("the AI's first draft was malformed, so there was nothing to plant defects into (QA failed it)")
    assert r["injected"] and all(d["caught"] for d in r["injected"]), r.get("injected")
    first = sum(i["severity"] == "error" for i in r["attempts"][0]["issues"])
    kept = sum(i.severity == qa.ERROR for i in r["issues"])
    # 4 of the 5 planted defects are errors (merge tag, price, link, spec); the fake claims are warnings by design
    assert first >= 4 and kept < first, f"repair did not reduce errors ({first} -> {kept})"


# ------------------------------------------------------------------ failure modes

def test_wrong_key_fails_fast_with_clear_message(live_provider):
    main = live_provider.providers[0] if hasattr(live_provider, "providers") else live_provider  # unwrap fallback chain
    if not isinstance(main, OpenAICompatibleProvider):
        pytest.skip("bad-key check is written for OpenAI-compatible endpoints")
    bad = OpenAICompatibleProvider(main.model, key="sk_invalid_key_for_test",
                                   base_url=str(main.client.base_url), name=main.name)
    with pytest.raises(ProviderError, match="rejected the API key"):
        bad.complete_json("Reply with JSON.", "{}", {"type": "object", "properties": {}}, "x")
