"""Hardening: property-based fuzzing, hostile input files, report security, CLI contract, and how the
generator behaves when the AI or the network misbehaves."""
import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import run
from pinecrest_email import qa, report
from pinecrest_email.generator import _normalize, generate_for_product
from pinecrest_email.loader import Product, load_products
from tests.conftest import CONFIG, STOVE, clean_flow
from tests.fakes import FakeProvider

BAG = Product("PC-103", "Driftwood 20F Sleeping Bag", Decimal("149.00"),
              "Down-alternative fill, rated to 20F, compresses to 9 x 15 in", "https://pinecrest.example/driftwood-bag")
FUZZ = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=40),
    lambda inner: st.lists(inner, max_size=5) | st.dictionaries(st.text(max_size=12), inner, max_size=6),
    max_leaves=40,
)


# =============================================================== property-based fuzzing

@FUZZ
@given(json_values)
def test_normalize_and_qa_never_crash_on_any_model_output(raw):
    """Whatever JSON the model returns, the pipeline turns it into a verdict instead of crashing."""
    flow = _normalize(raw, CONFIG)
    issues = qa.run_checks(flow, STOVE, CONFIG)
    assert qa.status_for(issues) in ("PASS", "REVIEW", "FAIL")
    if not (isinstance(raw, dict) and isinstance(raw.get("emails"), list) and len(raw["emails"]) == 3):
        assert qa.status_for(issues) == "FAIL"


@FUZZ
@given(st.dictionaries(st.sampled_from(["subject_lines", "preview_text", "body", "cta_text", "cta_url", "claims"]),
                       json_values, max_size=6))
def test_qa_never_crashes_on_odd_email_fields(email):
    flow = _normalize({"emails": [email, email, email]}, CONFIG)
    qa.run_checks(flow, STOVE, CONFIG)


@FUZZ
@given(st.decimals(min_value=Decimal("0.01"), max_value=Decimal("99999.99"), places=2))
def test_any_other_price_is_always_an_error(amount):
    f = clean_flow()
    f["emails"][0]["body"] += f" Today only ${amount}."
    errors = [i for i in qa.check_prices(f, STOVE) if i.severity == qa.ERROR]
    assert bool(errors) == (amount != STOVE.price)


@FUZZ
@given(st.sampled_from(["${p}", "${p:.2f}", "US${p:.2f}", "{p:.2f} USD", "USD {p:.0f}", "{p:.0f} dollars"]))
def test_the_real_price_in_any_format_is_never_an_error(fmt):
    f = clean_flow()
    f["emails"][0]["body"] += " It is " + fmt.format(p=STOVE.price) + "."
    assert qa.check_prices(f, STOVE) == []


@FUZZ
@given(st.decimals(min_value=Decimal("0.1"), max_value=Decimal("500"), places=1),
       st.sampled_from(["oz", "ounces", "lb", "min", "F", "BTU", "g"]))
def test_any_spec_not_in_the_data_is_an_error(n, unit):
    f = clean_flow()
    f["emails"][1]["body"] += f" Rated {n} {unit}."
    allowed = qa.find_allowed_specs(f"{STOVE.name}. {STOVE.description}")
    errors = qa.check_specs(f, STOVE)
    parsed = qa.find_specs(f"{n} {unit}")
    assert bool(errors) == bool(parsed - allowed)


@FUZZ
@given(st.text(min_size=1, max_size=80))
def test_report_escapes_any_product_text(evil):
    p = {"sku": "X", "name": evil + "<script>alert(1)</script>", "price_usd": "1.00",
         "description": evil, "url": "https://pinecrest.example/x"}
    r = {"sku": "X", "product": p, "status": "PASS", "flow": clean_flow(), "issues": [], "attempts": []}
    out = report.report_html([r], {"run_id": "t", "input": "x.csv", "provider": "p", "model": "m", "fact_check": True})
    assert "<script>alert(1)</script>" not in out


def test_negative_temperature_is_not_the_same_as_the_rating():
    f = clean_flow(BAG)
    for e in f["emails"]:
        e["body"] = e["body"].replace("3.1 oz", "warm").replace("1L in 3.5 min", "camp")
        e["preview_text"] = "Rated to 20F and packs down to 9 x 15 in for your pack."
        e["subject_lines"] = ["Rated to 20F", "Packs to 9 x 15 in", "Still thinking about it?"]
    assert qa.check_specs(f, BAG) == []
    f["emails"][2]["body"] += " Comfortable down to -20F."
    assert any("-20 f" in i.message for i in qa.check_specs(f, BAG))


# =============================================================== hostile input files

def write_csv(tmp_path, text, name="p.csv", encoding="utf-8"):
    p = tmp_path / name
    p.write_text(text, encoding=encoding)
    return p


HEADER = "SKU,Name,Price (USD),Description,URL\n"
ROW = 'PC-1,Tent,"189.00","Freestanding, 4.8 lb",https://pinecrest.example/tent\n'


def test_excel_bom_reordered_and_extra_columns(tmp_path):
    p = write_csv(tmp_path, "﻿URL,Notes,Description,Price,SKU,Product Name\n"
                            'https://pinecrest.example/tent,internal,"Freestanding, 4.8 lb",$1,299.00,PC-1,Tent\n')
    # unquoted "$1,299.00" splits into two cells; the loader must reject the row, not silently mis-price it
    rows = load_products(p, CONFIG["allowed_link_domains"])
    assert len(rows) == 1 and not rows[0].ok or rows[0].price == Decimal("1299.00")


def test_quoted_thousands_price_and_blank_lines(tmp_path):
    p = write_csv(tmp_path, HEADER + "\n" + 'PC-1,Tent,"$1,299.00","Freestanding, 4.8 lb",https://pinecrest.example/tent\n\n,,,,\n')
    rows = load_products(p, CONFIG["allowed_link_domains"])
    assert len(rows) == 1 and rows[0].ok and rows[0].price == Decimal("1299.00")


@pytest.mark.parametrize("price,ok", [("0", False), ("-5", False), ("abc", False), ("", False), ("1e3", False),
                                      ("NaN", False), ("Infinity", False), ("49.999", False), ("49", True),
                                      (" 49.00 ", True), ("$49.00", True), ("49.00 USD", True)])
def test_price_validation(tmp_path, price, ok):
    p = write_csv(tmp_path, HEADER + f'PC-1,Tent,"{price}",Desc,https://pinecrest.example/tent\n')
    assert load_products(p, CONFIG["allowed_link_domains"])[0].ok is ok


@pytest.mark.parametrize("url,ok", [
    ("https://pinecrest.example/tent", True),
    ("http://pinecrest.example/tent", False),           # insecure product page
    ("ftp://pinecrest.example/tent", False),
    ("pinecrest.example/tent", False),
    ("https://evil.com/tent", False),
    ("https://pinecrest.example@evil.com/tent", False),
    ("https://pinecrest.example.evil.com/tent", False),
    ("javascript:alert(1)", False),
])
def test_product_url_validation(tmp_path, url, ok):
    p = write_csv(tmp_path, HEADER + f"PC-1,Tent,49.00,Desc,{url}\n")
    assert load_products(p, CONFIG["allowed_link_domains"])[0].ok is ok


def test_duplicate_sku_is_rejected(tmp_path):
    p = write_csv(tmp_path, HEADER + ROW + ROW.replace("Tent", "Other tent"))
    rows = load_products(p, CONFIG["allowed_link_domains"])
    assert rows[0].ok and not rows[1].ok and "Duplicate SKU" in rows[1].errors[0]


@pytest.mark.parametrize("sku", ["../../evil", "..\\..\\evil", "CON", "a/b", "C:evil", ".."])
def test_hostile_sku_cannot_escape_the_output_folder(tmp_path, sku):
    r = {"sku": sku, "product": {"sku": sku, "name": "x", "price_usd": "1.00", "description": "d",
                                 "url": "https://pinecrest.example/x"},
         "status": "PASS", "flow": clean_flow(), "issues": [], "attempts": []}
    out = tmp_path / "run"
    report.write_outputs([r], {"run_id": "t", "input": "x", "provider": "p", "model": "m", "fact_check": True}, out)
    written = [p.resolve() for p in tmp_path.rglob("*") if p.is_file()]
    assert written and all(out.resolve() in p.parents for p in written), written


def test_missing_column_and_empty_file_give_clear_errors(tmp_path):
    with pytest.raises(ValueError, match="missing column"):
        load_products(write_csv(tmp_path, "SKU,Name,Price\nPC-1,Tent,49\n"))
    with pytest.raises(ValueError, match="empty"):
        load_products(write_csv(tmp_path, "", name="e.csv"))


def test_non_utf8_file_is_read(tmp_path):
    p = tmp_path / "latin.csv"
    p.write_bytes((HEADER + "PC-1,Caf\xe9 Mug,24.50,Steel mug,https://pinecrest.example/mug\n").encode("cp1252"))
    rows = load_products(p, CONFIG["allowed_link_domains"])
    assert rows[0].ok and rows[0].name == "Café Mug"


# =============================================================== report security

def test_report_never_renders_a_dangerous_link():
    f = clean_flow()
    f["emails"][0]["cta_url"] = "javascript:alert(document.cookie)"
    f["emails"][1]["cta_url"] = "data:text/html,<script>alert(1)</script>"
    r = {"sku": "PC-102", "product": STOVE.as_prompt_dict(), "status": "FAIL", "flow": f,
         "issues": qa.run_checks(f, STOVE, CONFIG), "attempts": []}
    out = report.report_html([r], {"run_id": "t", "input": "x", "provider": "p", "model": "m", "fact_check": True})
    assert 'href="javascript:' not in out and 'href="data:' not in out
    md = report.flow_markdown(r)
    assert "](javascript:" not in md and "](data:" not in md


def test_csv_summary_is_safe_from_formula_injection(tmp_path):
    r = {"sku": "PC-1", "product": {"sku": "PC-1", "name": "=HYPERLINK(\"http://evil\")", "price_usd": "1.00",
                                   "description": "d", "url": "https://pinecrest.example/x"},
         "status": "PASS", "flow": clean_flow(), "issues": [], "attempts": []}
    report.write_outputs([r], {"run_id": "t", "input": "x", "provider": "p", "model": "m", "fact_check": True}, tmp_path)
    with open(tmp_path / "summary.csv", encoding="utf-8-sig") as fh:
        cells = [c for row in csv.reader(fh) for c in row]
    assert not any(c.startswith(("=", "+", "-", "@")) for c in cells if c)


# =============================================================== CLI contract

@pytest.fixture
def fake_cli(monkeypatch):
    monkeypatch.setattr(run, "get_provider", lambda *a, **k: FakeProvider())


def test_cli_exit_codes_and_outputs(tmp_path, fake_cli):
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 0
    run_dir = next(out.iterdir())
    for f in ["report.html", "summary.csv", "run.json", "PC-101/flow.md", "PC-105/flow.json", "PC-103/qa.json"]:
        assert (run_dir / f).exists(), f
    summary = list(csv.DictReader(open(run_dir / "summary.csv", encoding="utf-8-sig")))
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert len(summary) == 5 and meta["counts"]["PASS"] == sum(r["QA status"] == "PASS" for r in summary)


def test_cli_rejects_bad_input(tmp_path, fake_cli):
    assert run.main(["--input", str(tmp_path / "missing.csv"), "--out", str(tmp_path)]) == 2
    bad = write_csv(tmp_path, "a,b\n1,2\n")
    assert run.main(["--input", str(bad), "--out", str(tmp_path)]) == 2
    assert run.main(["--sku", "NOPE-1", "--out", str(tmp_path)]) == 2


def test_cli_sku_filter_is_case_insensitive(tmp_path, fake_cli):
    out = tmp_path / "o"
    assert run.main(["--sku", "pc-102", "--out", str(out)]) == 0
    assert [p.name for p in next(out.iterdir()).iterdir() if p.is_dir()] == ["PC-102"]


def test_cli_returns_1_when_anything_fails(tmp_path, monkeypatch):
    class AlwaysBroken(FakeProvider):
        def complete_json(self, system, user, schema, tool_name):
            if tool_name == "submit_fact_check":
                return {"findings": []}
            return {"emails": []}
    monkeypatch.setattr(run, "get_provider", lambda *a, **k: AlwaysBroken())
    assert run.main(["--sku", "PC-101", "--out", str(tmp_path)]) == 1


# =============================================================== generator under failure

class Scripted(FakeProvider):
    """Returns a scripted sequence of writer results; each item may be an exception to raise."""

    def __init__(self, writer_steps, fact_check=None):
        super().__init__()
        self.steps = list(writer_steps)
        self.fact = fact_check

    def complete_json(self, system, user, schema, tool_name):
        if tool_name == "submit_fact_check":
            if isinstance(self.fact, Exception):
                raise self.fact
            return self.fact if self.fact is not None else {"findings": []}
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def quiet(*_):
    pass


def test_network_error_on_first_call_is_error_status():
    r = generate_for_product(STOVE, Scripted([TimeoutError("read timed out")]), CONFIG, log=quiet)
    assert r["status"] == "ERROR" and "timed out" in r["error"] and r["flow"] is None


def test_network_error_during_autofix_keeps_the_best_draft():
    bad = clean_flow()
    bad["emails"][0]["cta_url"] = ""
    r = generate_for_product(STOVE, Scripted([bad, ConnectionError("reset")]), CONFIG, log=quiet)
    assert r["status"] == "FAIL" and r["flow"] == bad and "reset" in r["error"]


def test_fact_checker_outage_does_not_lose_the_draft_or_pass_it_silently():
    r = generate_for_product(STOVE, Scripted([clean_flow()], fact_check=ConnectionError("down")), CONFIG, log=quiet)
    assert r["status"] == "REVIEW" and r["flow"] is not None
    assert any("fact-checker could not run" in i.message for i in r["issues"])


@pytest.mark.parametrize("findings", [
    "not a dict", {"findings": "nope"}, {"findings": [None, 3, "x", {"verdict": "unsupported"}]},
    {"findings": [{"verdict": "unsupported", "quote": "q", "email": "2"}]},
])
def test_garbage_fact_check_output_is_handled(findings):
    r = generate_for_product(STOVE, Scripted([clean_flow()], fact_check=findings), CONFIG, log=quiet)
    assert r["status"] in ("PASS", "FAIL", "REVIEW")


def test_fact_checker_contradiction_fails_a_clean_looking_draft():
    finding = {"findings": [{"email": 2, "quote": "dinner starts sooner", "verdict": "contradicts", "reason": "r"}]}
    r = generate_for_product(STOVE, Scripted([clean_flow()] * 3, fact_check=finding), CONFIG, log=quiet)
    assert r["status"] == "FAIL" and len(r["attempts"]) == 3


def test_autofix_feedback_contains_every_error_and_the_previous_draft():
    seen_prompts = []

    class Spy(Scripted):
        def complete_json(self, system, user, schema, tool_name):
            if tool_name != "submit_fact_check":
                seen_prompts.append(user)
            return super().complete_json(system, user, schema, tool_name)

    bad = clean_flow()
    bad["emails"][1]["body"] += " Now $39."
    bad["emails"][2]["cta_url"] = "https://pinecrest.com/ember-stove"
    generate_for_product(STOVE, Spy([bad, clean_flow()]), CONFIG, log=quiet)
    retry = seen_prompts[1]
    assert "FAILED QA" in retry and "$39" in retry and "pinecrest.com" in retry and "PREVIOUS DRAFT" in retry


def test_skipped_rows_never_call_the_ai():
    class Explodes(FakeProvider):
        def complete_json(self, *a, **k):
            raise AssertionError("AI must not be called for an invalid row")
    bad = Product("PC-9", "", None, "", "", errors=["Name is empty"])
    assert generate_for_product(bad, Explodes(), CONFIG, log=quiet)["status"] == "SKIPPED"


def test_injected_defects_are_all_caught():
    r = generate_for_product(STOVE, Scripted([clean_flow(), clean_flow()]), CONFIG, inject_errors=True, log=quiet)
    assert r["injected"] and all(d["caught"] for d in r["injected"])
    assert r["attempts"][0]["status"] == "FAIL" and r["status"] == "PASS"


# =============================================================== account problems stop the run early

class NoCredit(FakeProvider):
    calls = 0

    def complete_json(self, *a, **k):
        from pinecrest_email.providers import ProviderError
        NoCredit.calls += 1
        raise ProviderError("anthropic accepted the key, but the account has no API credit left.", fatal=True)


def test_no_credit_stops_the_batch_after_one_call(tmp_path, monkeypatch, capsys):
    NoCredit.calls = 0
    monkeypatch.setattr(run, "get_provider", lambda *a, **k: NoCredit())
    assert run.main(["--out", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert NoCredit.calls == 1, "kept calling the AI after an account-level failure"
    assert "Stopped:" in out and "no API credit" in out and "PC-105" in out
    meta = json.loads(next(tmp_path.iterdir()).joinpath("run.json").read_text(encoding="utf-8"))
    assert meta["counts"]["ERROR"] == 5


def test_fatal_error_in_fact_checker_is_not_hidden_as_a_warning():
    from pinecrest_email.providers import ProviderError
    r = generate_for_product(STOVE, Scripted([clean_flow()], fact_check=ProviderError("no credit", fatal=True)),
                             CONFIG, log=quiet)
    assert r["fatal"] and r["error"] == "no credit"


@pytest.mark.parametrize("status,body,expect", [
    (400, "Your credit balance is too low to access the Anthropic API.", "no API credit"),
    (429, "You exceeded your current quota (insufficient_quota)", "no API credit"),
    (402, "Payment required", "no API credit"),
    (401, "invalid x-api-key", "rejected the API key"),
    (403, "forbidden", "rejected the API key"),
    (400, "Please pass a valid API key", "rejected the API key"),          # how Gemini reports a bad key
    (403, "The Gemini API free tier is not available for this project", "no API credit"),
    (402, "You need a subscription to access this API.", "no API credit"),  # Mistral
])
def test_account_errors_are_explained(status, body, expect):
    from pinecrest_email.providers import account_error

    class E(Exception):
        status_code = status
    err = account_error("anthropic", E(body))
    assert err is not None and err.fatal and expect in str(err)


@pytest.mark.parametrize("status,body", [
    (500, "overloaded"), (429, "rate limit, slow down"), (400, "bad schema"),
    (429, "You exceeded your current quota, please check your plan and billing details."),  # Gemini free quota
])
def test_temporary_errors_are_not_fatal(status, body):
    from pinecrest_email.providers import account_error

    class E(Exception):
        status_code = status
    assert account_error("anthropic", E(body)) is None


@pytest.mark.parametrize("raw,expect", [(2, 2), (2.0, 2), ("2", 2), ("Email 2", 2), ("email #2", 2),
                                        (None, 2), ("", 2), (9, 2), (True, 2), ("two", 2)])
def test_fact_check_finding_is_tied_to_the_right_email(raw, expect):
    """Models send the email number in many shapes; when it's missing or wrong, the quote locates it."""
    f = clean_flow()
    f["emails"][1]["body"] += " It is fully waterproof."
    finding = {"findings": [{"email": raw, "quote": "It is fully waterproof.", "verdict": "unsupported", "reason": "r"}]}
    issues = generate_for_product(STOVE, Scripted([f], fact_check=finding), CONFIG, max_fixes=0, log=quiet)["issues"]
    fc = [i for i in issues if i.check == "fact_check"]
    assert [i.email for i in fc] == [expect]


def test_fact_check_quote_found_in_two_emails_is_not_guessed():
    f = clean_flow()
    for e in f["emails"][:2]:
        e["body"] += " It is fully waterproof."
    finding = {"findings": [{"email": None, "quote": "fully waterproof", "verdict": "unsupported", "reason": "r"}]}
    issues = generate_for_product(STOVE, Scripted([f], fact_check=finding), CONFIG, max_fixes=0, log=quiet)["issues"]
    assert [i.email for i in issues if i.check == "fact_check"] == [None]


# =============================================================== report display details (found in a browser check)

@pytest.mark.parametrize("url,clickable", [
    ("https://pinecrest.example/tarn-mug", True),
    ("http://pinecrest.example/tarn-mug", True),
    ("https://pinecrest.example:24.0/tarn-mug", False),   # price pasted in as a port (seen from sarvam-105b)
    ("https://pinecrest.example:99999/x", False),
    ("https://pinecrest.example/a b", False),
    ("https:///no-host", False),
    ("javascript:alert(1)", False),
    ("", False),
])
def test_only_well_formed_links_are_clickable(url, clickable):
    assert (report._safe_href(url) is not None) is clickable


@pytest.mark.parametrize("info,label", [
    ({"provider": "sarvam/sarvam-105b", "model": "sarvam-105b"}, "sarvam/sarvam-105b"),
    ({"provider": "gemini/gemini-3.5-flash -> sarvam/sarvam-105b", "model": "sarvam-105b"},
     "gemini/gemini-3.5-flash -> sarvam/sarvam-105b"),
    ({"provider": "gemini", "model": "gemini-3.5-flash"}, "gemini / gemini-3.5-flash"),
])
def test_report_header_names_the_model_once(info, label):
    assert report.ai_label(info) == label
