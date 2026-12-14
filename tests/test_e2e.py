"""Black-box end-to-end tests: the real program, run the way a teammate runs it.

Each test copies the project into a fresh folder (no .env, path with spaces and accents, like a Downloads folder),
starts `python run.py` as a separate process, and points it at a local stand-in AI server that speaks the same
HTTP API as Gemini / Mistral / Sarvam. Everything between the command line and the HTTP wire is the shipped code:
argument parsing, .env handling, the OpenAI client, retries, backup keys, the fallback chain, QA, auto-fix,
report writing and exit codes. Only the model's answers are scripted, so the tests are repeatable and free.
The same flows against the real AIs are covered by test_live.py.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections import defaultdict
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.fakes import FakeProvider

ROOT = Path(__file__).resolve().parents[1]
BRIEF_SKUS = ["PC-101", "PC-102", "PC-103", "PC-104", "PC-105"]
PROVIDER_VARS = re.compile(r"^(PROVIDER|FALLBACK_PROVIDERS|TEMPERATURE|MAX_OUTPUT_TOKENS|"
                           r"(ANTHROPIC|OPENAI|GEMINI|MISTRAL|SARVAM)_\w+|HTTPS?_PROXY|ALL_PROXY)$", re.I)


# =============================================================== stand-in AI server

class AIServer:
    """Speaks the OpenAI-compatible chat API. The first path segment picks a behaviour, e.g. /good/v1."""

    def __init__(self):
        self.requests: list[dict] = []
        self.calls = defaultdict(int)
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # keep test output clean
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                route = self.path.strip("/").split("/")[0]
                with server._lock:
                    server.calls[route] += 1
                    n = server.calls[route]
                    server.requests.append({"route": route, "auth": self.headers.get("Authorization", ""),
                                            "body": body})
                status, payload = server.respond(route, n, body, self.headers.get("Authorization", ""))
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("retry-after-ms", "1")  # keep the client's own retries fast
                self.end_headers()
                self.wfile.write(raw)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self, route: str) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/{route}/v1"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    # ------------------------------------------------------------- behaviours
    @staticmethod
    def _error(status: int, message: str):
        return status, {"error": {"message": message, "code": status, "type": "error"}}

    @staticmethod
    def _ok(content: str):
        return 200, {"id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": "stand-in",
                     "choices": [{"index": 0, "finish_reason": "stop",
                                  "message": {"role": "assistant", "content": content}}],
                     "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}

    def respond(self, route: str, n: int, body: dict, auth: str):
        system = body["messages"][0]["content"]
        user = body["messages"][-1]["content"] if len(body["messages"]) == 2 else body["messages"][1]["content"]
        tool = "submit_fact_check" if '"findings"' in system else "submit_email_flow"
        if route == "quota":
            return self._error(429, "Resource has been exhausted (e.g. check quota).")
        if route == "nocredit":
            return self._error(402, "Insufficient credits. You need a subscription to access this API.")
        if route == "badkey":
            return self._error(401, "Invalid API key provided.")
        if route == "keyed":  # only the backup key works
            if "backup-key" not in auth:
                return self._error(429, "Resource has been exhausted (e.g. check quota).")
            route = "good"
        if route == "flaky" and n % 2 == 1:  # every other call is a server error the client must retry
            return self._error(500, "Internal error, please retry.")
        if route == "garbage":
            return self._ok("Sorry, I can't help with that today.")
        if route == "always-liar" and tool == "submit_email_flow":
            product = json.loads(re.search(r"PRODUCT DATA:\n(\{.*?\n\})", user, re.S).group(1))
            return self._ok(json.dumps(FakeProvider._flow(product, broken=True)))
        fake = FakeProvider(inject_errors=route == "liar")
        if tool == "submit_email_flow" and "FAILED QA" in str(body["messages"]):
            user = user + "\nFAILED QA"
        return self._ok(json.dumps(fake.complete_json(system, user, {}, tool)))


@pytest.fixture(scope="module")
def ai():
    server = AIServer()
    yield server
    server.close()


@pytest.fixture
def app(tmp_path):
    """A fresh copy of the project in a folder whose name has spaces and accents, with no .env."""
    dest = tmp_path / "Pinecrest Email Wörkflow (copy)"
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns(
        ".env", "output", ".git", "__pycache__", ".pytest_cache", "tests", "*.pyc"))
    return dest


def run_cli(app: Path, *args: str, env: dict | None = None, timeout: int = 240) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not PROVIDER_VARS.match(k)}
    clean.update({"PYTHONIOENCODING": "utf-8", "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
    clean.update(env or {})
    proc = subprocess.run([sys.executable, "run.py", *args], cwd=app, env=clean, capture_output=True,
                          text=True, encoding="utf-8", timeout=timeout)
    proc.log = proc.stdout + proc.stderr  # type: ignore[attr-defined]
    return proc


def gemini_env(ai: AIServer, route: str = "good", **extra) -> dict:
    return {"PROVIDER": "gemini", "GEMINI_API_KEY": "test-key-1", "GEMINI_BASE_URL": ai.url(route), **extra}


def only_run_dir(app: Path) -> Path:
    dirs = [d for d in (app / "output").iterdir() if d.is_dir()]
    assert len(dirs) == 1, dirs
    return dirs[0]


def read_summary(run_dir: Path) -> list[dict]:
    with open(run_dir / "summary.csv", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


# =============================================================== the brief, checked on real output files

def test_brief_acceptance_full_batch(ai, app):
    """Brief Part A, end to end: product rows in -> a 3-email flow per product, each email with 3 subject lines,
    preview text, body and a button to the product -> automatic QA -> report a teammate can read."""
    proc = run_cli(app, env=gemini_env(ai))
    assert proc.returncode == 0, proc.log
    assert "Done: 5 PASS, 0 REVIEW, 0 FAIL, 0 SKIPPED, 0 ERROR" in proc.stdout, proc.log
    run_dir = only_run_dir(app)
    products = {r["SKU"]: r for r in csv.DictReader(open(app / "data" / "products.csv", encoding="utf-8"))}

    for sku in BRIEF_SKUS:
        flow = json.loads((run_dir / sku / "flow.json").read_text(encoding="utf-8"))
        emails = flow["emails"]
        assert [e["step"] for e in emails] == [1, 2, 3], sku
        for e in emails:
            assert len(e["subject_lines"]) == 3 and all(s.strip() for s in e["subject_lines"]), (sku, e["step"])
            assert e["preview_text"].strip() and len(e["body"]) > 80, (sku, e["step"])
            assert e["cta_url"] == products[sku]["URL"], (sku, e["step"])
        md = (run_dir / sku / "flow.md").read_text(encoding="utf-8")
        assert md.count("**Subject line options**") == 3 and md.count("**Preview text:**") == 3
        assert md.count(f"]({products[sku]['URL']})") == 3, "every email needs a clickable button to the product"
        qa = json.loads((run_dir / sku / "qa.json").read_text(encoding="utf-8"))
        assert qa["status"] == "PASS" and not [i for i in qa["issues"] if i["severity"] == "error"]

    summary = read_summary(run_dir)
    assert [r["SKU"] for r in summary] == BRIEF_SKUS and {r["QA status"] for r in summary} == {"PASS"}
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["provider"] == "gemini" and meta["counts"]["PASS"] == 5
    html = (run_dir / "report.html").read_text(encoding="utf-8")
    for sku in BRIEF_SKUS:
        assert sku in html and products[sku]["Name"] in html


def test_every_request_is_well_formed_on_the_wire(ai, app):
    """What actually goes over HTTP: the key in the header, JSON mode, temperature 0, the product facts."""
    before = len(ai.requests)
    proc = run_cli(app, "--sku", "PC-105", env=gemini_env(ai))
    assert proc.returncode == 0, proc.log
    sent = [r for r in ai.requests[before:] if r["route"] == "good"]
    assert len(sent) == 2, "one writer call and one fact-check call for a clean first draft"
    for r in sent:
        b = r["body"]
        assert r["auth"] == "Bearer test-key-1"
        assert b["response_format"] == {"type": "json_object"} and b["temperature"] == 0
        assert b["reasoning_effort"] == "none", "Gemini's thinking is switched off to keep it fast"
        assert "two 10,000 BTU burners" in b["messages"][1]["content"]
        assert "https://pinecrest.example/basecamp-stove" in b["messages"][1]["content"]


def test_qa_catches_a_lying_ai_and_the_auto_fix_repairs_it(ai, app):
    """The AI's first draft has a wrong price, a wrong link, a missing button and a 'waterproof' claim.
    QA must catch it, send it back once with the problems listed, and keep the corrected draft."""
    before = len(ai.requests)
    proc = run_cli(app, "--sku", "PC-102", env=gemini_env(ai, "liar"))
    assert proc.returncode == 0, proc.log
    writer_calls = [r for r in ai.requests[before:] if '"emails"' in r["body"]["messages"][0]["content"]]
    assert len(writer_calls) == 2, "first draft + exactly one repair"
    repair_prompt = writer_calls[1]["body"]["messages"][-1]["content"]
    assert "FAILED QA" in repair_prompt and "39.00" in repair_prompt, "the repair request lists the wrong price"
    run_dir = only_run_dir(app)
    qa = json.loads((run_dir / "PC-102" / "qa.json").read_text(encoding="utf-8"))
    assert qa["status"] == "PASS" and len(qa["attempts"]) == 2
    first = qa["attempts"][0]
    first_errors = {i["check"] for i in first["issues"] if i["severity"] == "error"}
    assert first["status"] == "FAIL" and {"price", "links"} <= first_errors, first_errors
    flow = json.loads((run_dir / "PC-102" / "flow.json").read_text(encoding="utf-8"))
    text = json.dumps(flow)
    assert "39.00" not in text and "/sale" not in text and "waterproof" not in text.lower()


def test_an_ai_that_keeps_lying_is_blocked_not_shipped(ai, app):
    proc = run_cli(app, "--sku", "PC-101", "--sku", "PC-104", env=gemini_env(ai, "always-liar"))
    assert proc.returncode == 1, "a FAIL must make the run exit 1, so a scheduler notices"
    run_dir = only_run_dir(app)
    assert {r["QA status"] for r in read_summary(run_dir)} == {"FAIL"}
    html = (run_dir / "report.html").read_text(encoding="utf-8")
    assert "FAIL" in html and "price" in html.lower() and "link" in html.lower()
    md = (run_dir / "PC-101" / "flow.md").read_text(encoding="utf-8")
    assert "**ERROR**" in md and "QA status: FAIL" in md


def test_garbage_from_the_ai_never_becomes_a_pass(ai, app):
    proc = run_cli(app, "--sku", "PC-103", env=gemini_env(ai, "garbage"))
    assert proc.returncode == 1, proc.log
    row = read_summary(only_run_dir(app))[0]
    assert row["QA status"] in ("FAIL", "ERROR") and row["QA status"] != "PASS"


# =============================================================== provider failures over real HTTP

def test_server_errors_are_retried_and_the_run_still_succeeds(ai, app):
    proc = run_cli(app, "--sku", "PC-101", env=gemini_env(ai, "flaky"))
    assert proc.returncode == 0, proc.log
    assert read_summary(only_run_dir(app))[0]["QA status"] == "PASS"


def test_backup_key_takes_over_when_the_first_is_out_of_quota(ai, app):
    proc = run_cli(app, "--sku", "PC-102", env=gemini_env(ai, "keyed", GEMINI_API_KEY_BACKUP="backup-key"))
    assert proc.returncode == 0, proc.log
    assert "switching to backup key 2" in proc.stdout
    assert read_summary(only_run_dir(app))[0]["QA status"] == "PASS"


def test_fallback_chain_reaches_the_next_ai_and_records_who_wrote_it(ai, app):
    """Gemini key 1 out of quota, Gemini key 2 with no plan, Mistral with no plan -> Sarvam writes everything."""
    env = {"PROVIDER": "gemini", "FALLBACK_PROVIDERS": "mistral,sarvam",
           "GEMINI_API_KEY": "k1", "GEMINI_API_KEY_BACKUP": "k2", "GEMINI_BASE_URL": ai.url("quota"),
           "MISTRAL_API_KEY": "m1", "MISTRAL_BASE_URL": ai.url("nocredit"),
           "SARVAM_API_KEY": "s1", "SARVAM_BASE_URL": ai.url("good")}
    proc = run_cli(app, "--sku", "PC-101", "--sku", "PC-103", env=env)
    assert proc.returncode == 0, proc.log
    assert "switching to mistral" in proc.stdout and "switching to sarvam" in proc.stdout, proc.log
    meta = json.loads((only_run_dir(app) / "run.json").read_text(encoding="utf-8"))
    assert meta["provider"].startswith("sarvam") and "gemini" in meta["provider_chain"], meta
    assert meta["counts"]["PASS"] == 2


def test_fallback_skips_providers_without_a_key(ai, app):
    env = gemini_env(ai, "good", FALLBACK_PROVIDERS="mistral,sarvam")
    proc = run_cli(app, "--sku", "PC-101", env=env)
    assert proc.returncode == 0, proc.log
    assert "mistral not used" in proc.stdout and "sarvam not used" in proc.stdout


def test_no_credit_anywhere_stops_after_one_product_and_still_writes_a_report(ai, app):
    before = ai.calls["nocredit"]
    proc = run_cli(app, env=gemini_env(ai, "nocredit"))
    assert proc.returncode == 1
    assert "Stopped:" in proc.stdout and "no API credit or paid plan" in proc.stdout
    assert "Not run: PC-102, PC-103, PC-104, PC-105" in proc.stdout
    assert ai.calls["nocredit"] - before <= 3, "must not keep calling a provider that has no credit"
    summary = read_summary(only_run_dir(app))
    assert [r["QA status"] for r in summary] == ["ERROR"] * 5
    assert (only_run_dir(app) / "report.html").exists()


def test_wrong_key_gives_one_clear_message(ai, app):
    proc = run_cli(app, "--sku", "PC-101", env=gemini_env(ai, "badkey"))
    assert proc.returncode == 1 and "rejected the API key" in proc.stdout, proc.log
    assert "Traceback" not in proc.log


# =============================================================== setup and input problems a teammate will hit

def test_fresh_install_without_env_explains_what_to_do(app):
    proc = run_cli(app, "--sku", "PC-101")
    assert proc.returncode == 2 and "is not set" in proc.stdout and ".env" in proc.stdout
    assert "Traceback" not in proc.log


def test_unknown_provider_and_missing_file_are_setup_errors(ai, app):
    assert run_cli(app, "--provider", "mock", env=gemini_env(ai)).returncode == 2
    proc = run_cli(app, "--input", "does not exist.csv", env=gemini_env(ai))
    assert proc.returncode == 2 and "Could not read the product file" in proc.stdout
    assert "Traceback" not in proc.log


def test_dragged_in_csv_with_odd_name_and_bad_rows(ai, app):
    """The new-data path: a file with spaces and accents in its name, from Excel (ANSI encoding), with a row
    missing its price. The good rows are written, the bad row is SKIPPED with a reason, the run is not lost."""
    csv_path = app / "Nouveaux produits – décembre.csv"
    csv_path.write_bytes(
        "SKU,Name,Price (USD),Description,URL\r\n"
        "PC-301,Café Press Kit,29.00,\"Stainless steel, 12 oz, fits in a mug\",https://pinecrest.example/cafe-press\r\n"
        "PC-302,Lantern,,\"200 lumens, 4 oz\",https://pinecrest.example/lantern\r\n".encode("cp1252"))
    proc = run_cli(app, "--input", str(csv_path), env=gemini_env(ai))
    assert proc.returncode == 0, proc.log
    summary = {r["SKU"]: r for r in read_summary(only_run_dir(app))}
    assert summary["PC-301"]["QA status"] == "PASS" and summary["PC-301"]["Name"] == "Café Press Kit"
    assert summary["PC-302"]["QA status"] == "SKIPPED" and "price" in summary["PC-302"]["Issues"].lower()


def test_two_people_running_at_the_same_moment_do_not_overwrite_each_other(ai, app):
    clean = {k: v for k, v in os.environ.items() if not PROVIDER_VARS.match(k)}
    clean.update(gemini_env(ai), PYTHONIOENCODING="utf-8", NO_PROXY="127.0.0.1,localhost")
    procs = [subprocess.Popen([sys.executable, "run.py", "--sku", sku], cwd=app, env=clean,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
             for sku in ("PC-101", "PC-102", "PC-103")]
    for p in procs:
        p.wait(timeout=240)
        assert p.returncode == 0, p.stdout.read().decode("utf-8", "replace")
    run_dirs = [d for d in (app / "output").iterdir() if d.is_dir()]
    assert len(run_dirs) == 3, "each run needs its own folder"
    seen = sorted(sku for d in run_dirs for sku in (r["SKU"] for r in read_summary(d)))
    assert seen == ["PC-101", "PC-102", "PC-103"]


def test_same_input_gives_the_same_verdicts(ai, app):
    for _ in range(2):
        assert run_cli(app, "--sku", "PC-104", "--sku", "PC-105", env=gemini_env(ai)).returncode == 0
    a, b = sorted(d for d in (app / "output").iterdir() if d.is_dir())
    assert read_summary(a) == read_summary(b)
    for sku in ("PC-104", "PC-105"):
        assert (a / sku / "flow.json").read_bytes() == (b / sku / "flow.json").read_bytes()


def test_a_large_catalogue_runs_in_one_go(ai, app):
    """60 products in one file: every one gets a flow and a row in the summary, in input order."""
    rows = ["SKU,Name,Price (USD),Description,URL"]
    for i in range(60):
        rows.append(f"PC-9{i:02d},Trail Item {i},{10 + i}.00,\"Packs to {i + 1} in, weighs {i + 2} oz\","
                    f"https://pinecrest.example/item-{i}")
    big = app / "data" / "big.csv"
    big.write_text("\n".join(rows) + "\n", encoding="utf-8")
    proc = run_cli(app, "--input", str(big), "--no-fact-check", env=gemini_env(ai), timeout=600)
    assert proc.returncode == 0, proc.log[-2000:]
    summary = read_summary(only_run_dir(app))
    assert [r["SKU"] for r in summary] == [f"PC-9{i:02d}" for i in range(60)]
    assert {r["QA status"] for r in summary} == {"PASS"}


# =============================================================== the HTML report as a document

class _Structure(HTMLParser):
    VOID = {"meta", "br", "hr", "img", "input", "link", "col", "area", "base", "wbr", "source"}

    def __init__(self):
        super().__init__()
        self.stack: list[str] = []
        self.problems: list[str] = []
        self.external: list[str] = []
        self.scripts = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self.scripts += 1
        for key in ("src", "href"):
            v = a.get(key) or ""
            if tag in ("link", "script", "img") and v.startswith(("http:", "https:", "//")):
                self.external.append(v)
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.problems.append(f"</{tag}> closes <{self.stack[-1] if self.stack else 'nothing'}>")
            if tag in self.stack:
                while self.stack and self.stack.pop() != tag:
                    pass
        else:
            self.stack.pop()


def test_report_is_well_formed_self_contained_and_escapes_product_text(ai, app):
    hostile = app / "data" / "hostile.csv"
    hostile.write_text(
        "SKU,Name,Price (USD),Description,URL\n"
        "PC-666,<script>alert(1)</script> Stove & Co,49.00,\"3.1 oz, <img src=x onerror=alert(2)>\","
        "https://pinecrest.example/stove\n", encoding="utf-8")
    proc = run_cli(app, "--input", str(hostile), env=gemini_env(ai))
    html = (only_run_dir(app) / "report.html").read_text(encoding="utf-8")
    assert proc.returncode in (0, 1), proc.log
    assert "<script>alert(1)</script>" not in html and "<img src=x" not in html
    assert "&lt;script&gt;" in html
    parser = _Structure()
    parser.feed(html)
    assert not parser.problems, parser.problems[:5]
    assert not parser.external, "the report must open offline, with no outside files"
    assert html.lstrip().lower().startswith("<!doctype html>") and '<meta charset="utf-8">' in html.lower()


def test_run_folders_are_claimed_atomically(tmp_path):
    """Two runs that start in the same second must not share (and overwrite) one output folder."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_mod", ROOT / "run.py")
    run_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run_mod)
    claimed = [run_mod.new_run_dir(tmp_path / "out", "2026-12-14_101500") for _ in range(4)]
    assert len({d.name for d in claimed}) == 4 and all(d.is_dir() for d in claimed)
    assert [d.name for d in claimed] == ["2026-12-14_101500", "2026-12-14_101500_2",
                                         "2026-12-14_101500_3", "2026-12-14_101500_4"]
