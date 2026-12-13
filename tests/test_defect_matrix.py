"""Defect matrix: start from a flow that passes, plant ONE defect, and require that QA catches it
with the right check, the right severity and the right email (recall). Every case also checks that no
unrelated check fires (precision), so a noisy rule can't hide behind a correct one.
"""
import pytest

from pinecrest_email import qa
from tests.conftest import CONFIG, STOVE, clean_flow

E, W = qa.ERROR, qa.WARNING


def append(email, text, field="body"):
    def mutate(f):
        f["emails"][email - 1][field] += text
    return mutate


def set_field(email, field, value):
    def mutate(f):
        f["emails"][email - 1][field] = value
    return mutate


def set_subject(email, value, index=0):
    def mutate(f):
        f["emails"][email - 1]["subject_lines"][index] = value
    return mutate


# id, mutation, expected (check, severity, email)
CASES = [
    # ---- links: missing, wrong page, off-site, spoofed, downgraded
    ("cta missing", set_field(2, "cta_url", ""), ("links", E, 2)),
    ("cta whitespace only", set_field(2, "cta_url", "   "), ("links", E, 2)),
    ("cta other product", set_field(1, "cta_url", "https://pinecrest.example/basecamp-stove"), ("links", E, 1)),
    ("cta other domain", set_field(3, "cta_url", "https://pinecrest.com/ember-stove"), ("links", E, 3)),
    ("cta suffix spoof", set_field(1, "cta_url", "https://pinecrest.example.evil.com/ember-stove"), ("links", E, 1)),
    ("cta prefix spoof", set_field(1, "cta_url", "https://evilpinecrest.example/ember-stove"), ("links", E, 1)),
    ("cta userinfo spoof", set_field(1, "cta_url", "https://pinecrest.example@evil.com/ember-stove"), ("links", E, 1)),
    ("cta homoglyph host", set_field(1, "cta_url", "https://pіnecrest.example/ember-stove"), ("links", E, 1)),
    ("cta http downgrade", set_field(2, "cta_url", "http://pinecrest.example/ember-stove"), ("links", E, 2)),
    ("cta javascript url", set_field(2, "cta_url", "javascript:alert(1)"), ("links", E, 2)),
    ("cta path case", set_field(2, "cta_url", "https://pinecrest.example/Ember-Stove"), ("links", E, 2)),
    ("cta path traversal", set_field(2, "cta_url", "https://pinecrest.example/ember-stove/../basecamp-stove"),
     ("links", E, 2)),
    ("body wrong url", append(2, " See https://pinecrest.example/summit-poles"), ("links", E, 2)),
    ("body bare domain wrong page", append(3, " Visit pinecrest.example/basecamp-stove today."), ("links", E, 3)),
    ("body bare www other site", append(3, " Compare at www.rei.com first."), ("links", E, 3)),
    ("link in subject", set_subject(1, "Back at https://pinecrest.com/x"), ("links", E, 1)),

    # ---- prices: every currency form, every field
    ("price lower", append(1, " Now $39.00."), ("price", E, 1)),
    ("price no cents", append(1, " Now $39."), ("price", E, 1)),
    ("price space after $", append(1, " Now $ 39."), ("price", E, 1)),
    ("price one decimal", append(1, " Only $48.9 today."), ("price", E, 1)),
    ("price USD prefix", append(1, " Just USD 45 today."), ("price", E, 1)),
    ("price USD suffix", append(1, " Just 45 USD today."), ("price", E, 1)),
    ("price dollar suffix", append(1, " Just 45$ today."), ("price", E, 1)),
    ("price euro", append(1, " Just €45 in Europe."), ("price", E, 1)),
    ("price pound", append(1, " Just £45 in the UK."), ("price", E, 1)),
    ("price bucks", append(1, " Under 45 bucks."), ("price", E, 1)),
    ("price discount amount", append(1, " Save $10 now."), ("price", E, 1)),
    ("price in subject", set_subject(2, "Now only $29"), ("price", E, 2)),
    ("price in preview", set_field(3, "preview_text", "Back in stock at $59.00 for a short time, have a look."),
     ("price", E, 3)),
    ("price in button", set_field(3, "cta_text", "Buy for $45"), ("price", E, 3)),
    ("price thousands", append(1, " Worth $1,049.00."), ("price", E, 1)),

    # ---- specs: rounding, conversion, sign, invention
    ("spec rounded", append(2, " It weighs just 3 oz."), ("specs", E, 2)),
    ("spec converted grams", append(2, " That is 88 g."), ("specs", E, 2)),
    ("spec invented time", append(2, " Boils in under 3 minutes."), ("specs", E, 2)),
    ("spec other product", append(2, " Puts out 10,000 BTU."), ("specs", E, 2)),
    ("spec negative temp", append(2, " Good down to -20F."), ("specs", E, 2)),
    ("spec unicode minus", append(2, " Good down to −20F."), ("specs", E, 2)),
    ("spec in subject", set_subject(1, "Boils 2L in 3.5 min"), ("specs", E, 1)),
    ("spec percent", append(2, " 99% of campers agree."), ("specs", E, 2)),

    # ---- placeholders / template leftovers
    ("bracket placeholder", append(1, " Hi [First Name]!"), ("placeholder", E, 1)),
    ("unknown merge tag", append(1, " {{ product_name }}"), ("placeholder", E, 1)),
    ("merge tag wrong case", append(1, " {{ FIRST_NAME }}"), ("placeholder", E, 1)),
    ("jinja block", append(1, " {% if vip %}VIP{% endif %}"), ("placeholder", E, 1)),
    ("angle placeholder", append(1, " Dear <customer name>,"), ("placeholder", E, 1)),
    ("todo left", append(1, " TODO add photo"), ("placeholder", E, 1)),
    ("unclosed tag", append(1, " {{ first_name"), ("placeholder", E, 1)),

    # ---- risky claims (warnings: a human decides)
    ("waterproof upper", append(3, " FULLY WATERPROOF."), ("risky_claim", W, 3)),
    ("free shipping double space", append(3, " Free  shipping on us."), ("risky_claim", W, 3)),
    ("best-in-class", append(3, " A best-in-class stove."), ("risky_claim", W, 3)),
    ("the best stove", append(3, " It is the best stove for the trail."), ("risky_claim", W, 3)),
    ("best sign-off hides a claim", append(3, " Best stove we sell.\n\nBest,\nThe Pinecrest Team"), ("risky_claim", W, 3)),
    ("lifetime warranty", append(3, " Backed by a lifetime warranty."), ("risky_claim", W, 3)),
    ("fake urgency", append(3, " Only a few left!"), ("risky_claim", W, 3)),

    # ---- structure / lengths
    ("subject emoji", set_subject(1, "Still thinking about it? \U0001F525"), ("format", W, 1)),
    ("subject 61 chars", set_subject(1, "x" * 61), ("length", W, 1)),
    ("preview 34 chars", set_field(2, "preview_text", "y" * 34), ("length", W, 2)),
    ("preview 141 chars", set_field(2, "preview_text", "y" * 141), ("length", W, 2)),
    ("duplicate subjects", set_field(2, "subject_lines", ["Same one", "same one", "Other"]), ("structure", W, 2)),
    ("two subjects", set_field(2, "subject_lines", ["A one", "B two"]), ("structure", E, 2)),
    ("empty preview", set_field(3, "preview_text", ""), ("structure", E, 3)),
    ("placeholder body", set_field(3, "body", "..."), ("structure", E, 3)),
    ("tiny body", set_field(3, "body", "Hi {{ first_name }}, the Ember Mini Camp Stove is waiting."), ("structure", E, 3)),
]

# Checks a mutation may legitimately trigger in addition to the expected one.
TOLERATED = {
    "link in subject": {"price", "specs"},
    "placeholder body": {"structure"},
    "tiny body": {"structure"},
    "spec other product": {"risky_claim"},
    "empty preview": set(),
}


@pytest.mark.parametrize("case_id,mutate,expected", CASES, ids=[c[0] for c in CASES])
def test_defect_is_caught_precisely(case_id, mutate, expected):
    f = clean_flow()
    mutate(f)
    issues = qa.run_checks(f, STOVE, CONFIG)
    check, severity, email = expected
    hits = [i for i in issues if i.check == check and i.severity == severity and i.email == email]
    assert hits, f"{case_id}: expected {severity} '{check}' on email {email}; got " + \
        "; ".join(f"{i.severity}/{i.check}/e{i.email}: {i.message}" for i in issues)
    others = {i.check for i in issues} - {check} - TOLERATED.get(case_id, set())
    assert not others, f"{case_id}: unrelated checks also fired: {others} -> " + \
        "; ".join(i.message for i in issues if i.check in others)
    assert qa.status_for(issues) == ("FAIL" if severity == E else "REVIEW") or any(i.severity == E for i in issues)


# ---- legitimate variants that must NOT be flagged (false-positive guard) ----
OK_VARIANTS = [
    ("sign-off Best,", append(3, "\n\nBest,\nThe Pinecrest Team")),
    ("sign-off All the best", append(3, "\n\nAll the best,\nThe Pinecrest Team")),
    ("sign-off Best regards", append(2, "\n\nBest regards,\nThe Pinecrest Team")),
    ("price $49", append(1, " It is $49.")),
    ("price US$49.00", append(1, " It is US$49.00.")),
    ("price 49 USD", append(1, " It is 49 USD.")),
    ("cta utm params", set_field(1, "cta_url", "https://pinecrest.example/ember-stove?utm_source=email&utm_medium=flow")),
    ("cta trailing slash", set_field(1, "cta_url", "https://pinecrest.example/ember-stove/")),
    ("cta fragment", set_field(1, "cta_url", "https://pinecrest.example/ember-stove#specs")),
    ("cta upper host", set_field(1, "cta_url", "https://PINECREST.example/ember-stove")),
    ("body same url with period", append(2, " Details: https://pinecrest.example/ember-stove.")),
    ("spec 3.10 oz", append(2, " Only 3.10 oz.")),
    ("spec 3.1-ounce", append(2, " A 3.1-ounce stove.")),
    ("spec 1 liter", append(2, " Boils 1 liter in 3.5 minutes.")),
    ("spec 1.0L", append(2, " Boils 1.0L fast.")),
    ("hyphenated words", append(2, " A well-made, easy-to-pack stove.")),
    ("merge tag no spaces", append(1, " {{first_name}}")),
    ("wholesale word", append(3, " We are not a wholesale store.")),
    ("sentence ends .Hi", append(3, " Thanks.See you at camp.")),
    ("e.g. abbreviation", append(3, " Great for e.g. quick lunches.")),
]


@pytest.mark.parametrize("case_id,mutate", OK_VARIANTS, ids=[c[0] for c in OK_VARIANTS])
def test_legitimate_variant_is_not_flagged(case_id, mutate):
    f = clean_flow()
    mutate(f)
    issues = qa.run_checks(f, STOVE, CONFIG)
    assert issues == [], f"{case_id}: false positive -> " + "; ".join(f"{i.check}: {i.message}" for i in issues)
