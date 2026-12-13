import copy
import json
from decimal import Decimal
from pathlib import Path

import pytest

from pinecrest_email import qa
from pinecrest_email.generator import generate_for_product
from pinecrest_email.loader import Product, load_products
from tests.fakes import FakeProvider

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

STOVE = Product("PC-102", "Ember Mini Camp Stove", Decimal("49.00"),
                "Canister stove, 3.1 oz, boils 1L in 3.5 min, piezo igniter",
                "https://pinecrest.example/ember-stove")
BAG = Product("PC-103", "Driftwood 20F Sleeping Bag", Decimal("149.00"),
              "Down-alternative fill, rated to 20F, compresses to 9 x 15 in",
              "https://pinecrest.example/driftwood-bag")


def good_email(step, product=STOVE, **over):
    e = {
        "step": step,
        "send_delay": "1 day after browse",
        "subject_lines": [f"Still eyeing the {product.name}?", "Boil water in 3.5 min", "Your camp kitchen, lighter"],
        "preview_text": "At 3.1 oz it disappears in your pack. Take another look.",
        "body": (f"Hi {{{{ first_name }}}},\n\nThe {product.name} weighs 3.1 oz and boils 1L in 3.5 min. "
                 f"It's ${product.price_str}.\n\nSee it here: {product.url}"),
        "cta_text": "Take another look",
        "cta_url": product.url,
        "claims": [{"claim": "weighs 3.1 oz", "evidence": "3.1 oz"}],
    }
    e.update(over)
    return e


def flow_of(*emails):
    return {"emails": list(emails)}


def good_flow():
    return flow_of(good_email(1), good_email(2), good_email(3))


def checks(issues, severity=None):
    return {i.check for i in issues if severity is None or i.severity == severity}


# ---------------------------------------------------------------- happy path

def test_clean_flow_passes():
    issues = qa.run_checks(good_flow(), STOVE, CONFIG)
    assert issues == []
    assert qa.status_for(issues) == "PASS"


# ---------------------------------------------------------------- links

def test_missing_cta_link_is_error():
    f = good_flow()
    f["emails"][1]["cta_url"] = ""
    f["emails"][1]["body"] = "Hi there, the Ember Mini Camp Stove is waiting."
    issues = qa.check_links(f, STOVE, CONFIG)
    msgs = " ".join(i.message for i in issues)
    assert "Missing CTA link" in msgs and "no link" in msgs
    assert all(i.email == 2 for i in issues)


def test_wrong_product_link_is_error():
    f = good_flow()
    f["emails"][0]["cta_url"] = "https://pinecrest.example/basecamp-stove"
    issues = qa.check_links(f, STOVE, CONFIG)
    assert len(issues) == 1 and "does not match" in issues[0].message


def test_offsite_link_is_error():
    f = good_flow()
    f["emails"][2]["body"] += "\nRead reviews at https://www.amazon.com/ember"
    issues = qa.check_links(f, STOVE, CONFIG)
    assert any("outside the store" in i.message for i in issues)


def test_utm_and_trailing_slash_are_fine():
    f = good_flow()
    f["emails"][0]["cta_url"] = STOVE.url + "/?utm_source=email&utm_campaign=browse"
    assert qa.check_links(f, STOVE, CONFIG) == []


# ---------------------------------------------------------------- prices

@pytest.mark.parametrize("text", ["Now only $39.00", "just $45", "under $50", "49.99 USD", "for 39 dollars"])
def test_wrong_price_is_error(text):
    f = good_flow()
    f["emails"][1]["body"] += " " + text
    issues = qa.check_prices(f, STOVE)
    assert issues and issues[0].severity == qa.ERROR


@pytest.mark.parametrize("text", ["$49", "$49.00", "49 USD", "US$49.00"])
def test_correct_price_formats_pass(text):
    f = good_flow()
    f["emails"][1]["subject_lines"][0] = f"The Ember is {text}"
    assert qa.check_prices(f, STOVE) == []


# ---------------------------------------------------------------- specs / unsupported numbers

@pytest.mark.parametrize("text", [
    "weighs just 3 oz",            # rounded
    "boils water in under 3 minutes",  # invented performance
    "about 88 grams",              # unit conversion
    "puts out 10,000 BTU",         # spec from a different product
])
def test_invented_specs_are_errors(text):
    f = good_flow()
    f["emails"][0]["body"] += " It " + text + "."
    issues = qa.check_specs(f, STOVE)
    assert issues and all(i.check == "specs" for i in issues)


def test_spec_restatements_pass():
    f = flow_of(*(good_email(i, BAG,
                             subject_lines=["Warm to 20°F, packs to 9 x 15 inches", "Your 20-degree bag", "Driftwood: still yours?"],
                             body=f"The Driftwood 20F is rated to 20F and compresses to 9 x 15 in. {BAG.url}",
                             preview_text="Rated to 20F and packs down small, so it fits your next trip.",
                             claims=[]) for i in (1, 2, 3)))
    assert qa.check_specs(f, BAG) == []


# ---------------------------------------------------------------- risky claims

@pytest.mark.parametrize("phrase", ["fully waterproof", "free shipping on this order", "our best stove", "20% off today",
                                    "backed by a lifetime warranty", "selling fast, only a few left"])
def test_risky_phrases_are_flagged(phrase):
    f = good_flow()
    f["emails"][2]["body"] += " " + phrase
    issues = qa.check_risky_phrases(f, STOVE, CONFIG)
    assert issues and all(i.severity == qa.WARNING for i in issues)


def test_risky_phrase_allowed_when_in_store_facts():
    cfg = copy.deepcopy(CONFIG)
    cfg["store_facts"] = ["Free shipping on orders over $50"]
    f = good_flow()
    f["emails"][2]["body"] += " Free shipping applies."
    assert qa.check_risky_phrases(f, STOVE, cfg) == []


def test_no_false_positive_on_wholesale_like_words():
    f = good_flow()
    f["emails"][2]["body"] += " Bestow? Resale? wholesale."
    msgs = [i.message for i in qa.check_risky_phrases(f, STOVE, CONFIG)]
    assert not any('"best"' in m or '"sale"' in m for m in msgs)
    f["emails"][2]["body"] += " Our best stove."  # a real superlative still flags
    assert any('"best"' in i.message for i in qa.check_risky_phrases(f, STOVE, CONFIG))


# ---------------------------------------------------------------- placeholders / structure / lengths

def test_placeholders_are_errors():
    f = good_flow()
    f["emails"][0]["body"] = "Hi [First Name], check out {{ product_name }} TODO"
    found = [i.message for i in qa.check_placeholders(f, CONFIG)]
    assert any("[First Name]" in m for m in found)
    assert any("product_name" in m for m in found)
    assert any("TODO" in m for m in found)


def test_allowed_merge_tags_pass():
    f = good_flow()
    f["emails"][0]["body"] += "\n\nUnsubscribe: {{ unsubscribe_url }}"
    assert qa.check_placeholders(f, CONFIG) == []


def test_wrong_number_of_emails_or_subjects():
    assert qa.check_structure(flow_of(good_email(1), good_email(2)), CONFIG)[0].severity == qa.ERROR
    f = good_flow()
    f["emails"][1]["subject_lines"] = ["only one"]
    assert "structure" in checks(qa.check_structure(f, CONFIG), qa.ERROR)


def test_long_subject_is_warning():
    f = good_flow()
    f["emails"][0]["subject_lines"][0] = "x" * 75
    issues = qa.check_lengths(f, CONFIG)
    assert issues[0].severity == qa.WARNING and "75 chars" in issues[0].message


def test_fake_evidence_is_flagged():
    f = good_flow()
    f["emails"][0]["claims"].append({"claim": "titanium burner", "evidence": "titanium construction"})
    issues = qa.check_claim_evidence(f, STOVE, CONFIG)
    assert len(issues) == 1 and "titanium" in issues[0].message


# ---------------------------------------------------------------- loader

def test_loader_reads_brief_data():
    products = load_products(ROOT / "data" / "products.csv", CONFIG["allowed_link_domains"])
    assert [p.sku for p in products] == ["PC-101", "PC-102", "PC-103", "PC-104", "PC-105"]
    assert all(p.ok for p in products)
    assert products[4].description.endswith("fits 12 in pan")


def test_loader_flags_bad_rows():
    products = load_products(ROOT / "data" / "new_products_example.csv", CONFIG["allowed_link_domains"])
    bad = {p.sku: p for p in products if not p.ok}
    assert list(bad) == ["PC-203"] and "Price" in bad["PC-203"].errors[0]


# ---------------------------------------------------------------- end to end (offline)

@pytest.mark.parametrize("sku_index", range(5))
def test_fake_end_to_end_clean(sku_index):
    p = load_products(ROOT / "data" / "products.csv")[sku_index]
    r = generate_for_product(p, FakeProvider(), CONFIG, log=lambda *_: None)
    assert r["status"] == "PASS", [i.message for i in r["issues"]]


def test_fake_injected_errors_are_caught_then_fixed():
    r = generate_for_product(STOVE, FakeProvider(inject_errors=True), CONFIG, log=lambda *_: None)
    first = r["attempts"][0]
    assert first["status"] == "FAIL"
    found = {i["check"] for i in first["issues"]}
    assert {"links", "price", "risky_claim", "fact_check"} <= found
    assert r["status"] == "PASS" and len(r["attempts"]) == 2


def test_fake_injected_errors_stay_failed_without_autofix():
    r = generate_for_product(STOVE, FakeProvider(inject_errors=True), CONFIG, max_fixes=0, log=lambda *_: None)
    assert r["status"] == "FAIL" and len(r["attempts"]) == 1


def test_evidence_with_trailing_period_is_fine():
    f = good_flow()
    f["emails"][0]["claims"] = [{"claim": "x", "evidence": "Canister stove, 3.1 oz, boils 1L in 3.5 min."}]
    assert qa.check_claim_evidence(f, STOVE, CONFIG) == []


@pytest.mark.parametrize("value", ["...", "…", "<subject line>", "N/A", "string"])
def test_placeholder_copy_is_error(value):
    f = good_flow()
    f["emails"][0]["subject_lines"] = [value, value + " ", "x"]
    f["emails"][1]["preview_text"] = value
    f["emails"][2]["body"] = value
    issues = qa.check_structure(f, CONFIG)
    assert {i.email for i in issues if i.severity == qa.ERROR and "placeholder" in i.message} == {1, 2, 3}


def test_tiny_body_is_error():
    f = good_flow()
    f["emails"][0]["body"] = "Buy it: https://pinecrest.example/ember-stove"
    assert any("too short" in i.message for i in qa.check_structure(f, CONFIG))


def test_keeps_best_draft_when_autofix_makes_it_worse():
    class Flaky(FakeProvider):
        n = 0

        def complete_json(self, system, user, schema, tool_name):
            if tool_name == "submit_fact_check":
                return {"findings": []}
            Flaky.n += 1
            flow = FakeProvider._flow(STOVE.as_prompt_dict(), broken=False)
            if Flaky.n == 1:
                flow["emails"][0]["cta_url"] = ""          # draft 1: 1 error
            else:
                for e in flow["emails"]:                   # later drafts: 3+ errors each
                    e["cta_url"] = ""
            return flow

    r = generate_for_product(STOVE, Flaky(), CONFIG, max_fixes=2, log=lambda *_: None)
    assert len(r["attempts"]) == 3 and r["best_attempt"] == 1
    assert sum(i.severity == qa.ERROR for i in r["issues"]) == len(
        [i for i in r["attempts"][0]["issues"] if i["severity"] == "error"])


def test_normalize_survives_odd_model_shapes():
    from pinecrest_email.generator import _normalize
    flow = _normalize({"emails": ["oops", {"subject_lines": "one", "claims": ["a claim", 5], "body": ["a", "b"]}]}, CONFIG)
    assert flow["emails"][0]["subject_lines"] == [] and flow["emails"][1]["subject_lines"] == ["one"]
    assert flow["emails"][1]["claims"] == [{"claim": "a claim", "evidence": ""}]
    assert flow["emails"][1]["body"] == "a b"
    assert qa.status_for(qa.run_checks(flow, STOVE, CONFIG)) == "FAIL"


def test_malformed_draft_never_beats_complete_draft():
    class OneEmailFirst(FakeProvider):
        n = 0

        def complete_json(self, system, user, schema, tool_name):
            if tool_name == "submit_fact_check":
                return {"findings": []}
            OneEmailFirst.n += 1
            flow = FakeProvider._flow(STOVE.as_prompt_dict(), broken=False)
            if OneEmailFirst.n == 1:
                flow["emails"] = flow["emails"][:1]       # 1 structure error, but unusable
            else:
                for e in flow["emails"]:                   # 3+ ordinary errors, but a real flow
                    e["cta_url"] = ""
            return flow

    r = generate_for_product(STOVE, OneEmailFirst(), CONFIG, max_fixes=1, log=lambda *_: None)
    assert r["best_attempt"] == 2 and len(r["flow"]["emails"]) == 3


@pytest.mark.parametrize("desc,copy", [
    ("400 lumens, rechargeable via USB-C, 3 light modes, 2.6 oz", "Switch between 3 modes as the light fades."),
    ("Propane, two 10,000 BTU burners, wind guards, fits 12 in pan", "Two burners mean dinner and coffee at once."),
])
def test_counts_with_words_between_are_supported(desc, copy):
    p = Product("PC-9", "Test Item", Decimal("10.00"), desc, "https://pinecrest.example/x")
    f = flow_of(*(good_email(i, p, body=copy, subject_lines=["a", "b", "c"], preview_text="x" * 40) for i in (1, 2, 3)))
    assert qa.check_specs(f, p) == []


def test_loose_matching_does_not_allow_other_counts():
    p = Product("PC-9", "Test Item", Decimal("10.00"), "400 lumens, 3 light modes", "https://pinecrest.example/x")
    f = flow_of(*(good_email(i, p, body="Pick from 5 modes.", subject_lines=["a", "b", "c"], preview_text="x" * 40)
                  for i in (1, 2, 3)))
    assert qa.check_specs(f, p) and "5 mode" in qa.check_specs(f, p)[0].message
