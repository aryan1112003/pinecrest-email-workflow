"""The web UI (app.py), tested through HTTP exactly as the browser page uses it.

Runs started from the UI are real `run.py` processes talking to the local stand-in AI server from test_e2e.py,
so the whole path (upload -> preview -> run -> progress -> results -> files) is covered without the internet.
"""
from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

import app as ui
from tests.test_e2e import AIServer

PROVIDER_KEYS = ["ANTHROPIC_API_KEY", "GEMINI_API_KEY_BACKUP", "MISTRAL_API_KEY", "SARVAM_API_KEY", "OPENAI_API_KEY",
                 "FALLBACK_PROVIDERS", "GEMINI_MODEL", "OPENAI_BASE_URL"]


@pytest.fixture(scope="module")
def ai():
    server = AIServer()
    yield server
    server.close()


@pytest.fixture
def server(ai, tmp_path, monkeypatch):
    # The UI starts run.py with this process's environment. Empty values win over the real .env (dotenv never
    # overrides), so no real key or real provider is ever used by these tests.
    for k in PROVIDER_KEYS:
        monkeypatch.setenv(k, "")
    monkeypatch.setenv("PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "ui-test-key")
    monkeypatch.setenv("GEMINI_BASE_URL", ai.url("good"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    app, httpd, url = ui.serve(0, out_dir=tmp_path / "output", env_file=tmp_path / "missing.env")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield app, httpd.server_address[1], tmp_path
    httpd.shutdown()
    httpd.server_close()


def call(port, method, path, body=None, headers=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    h = {"Host": host or f"127.0.0.1:{port}", **(headers or {})}
    if method == "POST":
        h.setdefault("X-Pinecrest", "1")
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, dict(r.getheaders()), data


def jcall(*a, **k):
    status, headers, data = call(*a, **k)
    return status, json.loads(data)


def wait_for(port, job_id, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        status, job = jcall(port, "GET", f"/api/job/{job_id}")
        assert status == 200
        if job["state"] == "done":
            return job
        time.sleep(0.3)
    raise AssertionError("run did not finish")


# ------------------------------------------------------------------ page and settings

def test_page_loads_and_settings_never_reveal_keys(server):
    _, port, _ = server
    status, headers, body = call(port, "GET", "/")
    assert status == 200 and b"Email flow builder" in body and headers["Content-Type"].startswith("text/html")
    status, cfg = jcall(port, "GET", "/api/config")
    assert cfg["chain"][0] == {"name": "gemini", "key_set": True, "known": True}
    assert "ui-test-key" not in json.dumps(cfg)


def test_sample_files_and_their_preview(server):
    _, port, _ = server
    _, samples = jcall(port, "GET", "/api/samples")
    assert {"products.csv", "new_products_example.csv"} <= {s["id"] for s in samples}
    _, prev = jcall(port, "GET", "/api/preview/products.csv")
    assert [p["sku"] for p in prev["products"]] == ["PC-101", "PC-102", "PC-103", "PC-104", "PC-105"]
    assert all(p["ok"] for p in prev["products"])
    _, new = jcall(port, "GET", "/api/preview/new_products_example.csv")
    bad = {p["sku"]: p for p in new["products"]}["PC-203"]
    assert not bad["ok"] and "price" in bad["errors"][0].lower()


# ------------------------------------------------------------------ uploads

def test_upload_a_good_csv_with_accents(server):
    _, port, tmp = server
    csv_bytes = ("SKU,Name,Price (USD),Description,URL\n"
                 "PC-301,Café Press,29.00,\"12 oz, stainless\",https://pinecrest.example/cafe\n").encode("utf-8")
    status, prev = jcall(port, "POST", "/api/upload", body=csv_bytes, headers={"X-Filename": "D%C3%A9cembre%20drop.csv"})
    assert status == 200 and prev["products"][0]["name"] == "Café Press" and prev["products"][0]["ok"]
    assert prev["file"].endswith("-D-cembre-drop.csv") and (tmp / "output" / "_uploads" / prev["file"]).exists()


@pytest.mark.parametrize("body,needle", [
    (b"", "empty"),
    (b"Product,Cost\nTent,10\n", "column"),
    (b"x" * (ui.MAX_UPLOAD + 10), "5 MB"),
], ids=["empty", "wrong-columns", "too-big"])
def test_bad_uploads_get_a_clear_message(server, body, needle):
    _, port, _ = server
    status, err = jcall(port, "POST", "/api/upload", body=body, headers={"X-Filename": "bad.csv"})
    assert status == 400 and needle.lower() in err["error"].lower(), err


# ------------------------------------------------------------------ security

def test_posts_need_the_app_header_so_other_websites_cannot_start_runs(server):
    _, port, _ = server
    status, _, _ = call(port, "POST", "/api/run", body=b'{"file":"products.csv","skus":["PC-101"]}',
                        headers={"X-Pinecrest": "0", "Content-Type": "application/json"})
    assert status == 403


@pytest.mark.parametrize("host", ["evil.example:8765", "attacker.test", "127.0.0.1:1"])
def test_requests_for_other_host_names_are_refused(server, host):
    _, port, _ = server
    assert call(port, "GET", "/api/config", host=host)[0] == 403
    assert call(port, "POST", "/api/upload", body=b"a", host=host)[0] == 403


@pytest.mark.parametrize("path", ["/api/preview/..%2Frun.py", "/api/preview/..%2F.env", "/api/preview/x.txt",
                                  "/runs/2026-01-01_000000/report.html", "/runs/../.env", "/api/run/..%2F..",
                                  "/api/job/nope"])
def test_nothing_outside_the_data_and_output_folders_is_reachable(server, path):
    _, port, _ = server
    status, _, body = call(port, "GET", path)
    assert status == 404 and b"OPENAI" not in body and b"import" not in body


def test_a_run_cannot_point_at_an_arbitrary_file(server):
    _, port, _ = server
    for f in ["../config.json", "C:\\Windows\\win.ini", "..\\.env", ""]:
        status, err = jcall(port, "POST", "/api/run", body=json.dumps({"file": f, "skus": ["PC-101"]}).encode(),
                            headers={"Content-Type": "application/json"})
        assert status == 400, (f, err)


# ------------------------------------------------------------------ a full run through the UI

def test_full_run_from_the_ui(server):
    app, port, tmp = server
    status, started = jcall(port, "POST", "/api/run", headers={"Content-Type": "application/json"},
                            body=json.dumps({"file": "products.csv", "skus": ["PC-101", "PC-105"],
                                             "fact_check": True}).encode())
    assert status == 200
    # only one run at a time
    status, err = jcall(port, "POST", "/api/run", headers={"Content-Type": "application/json"},
                        body=json.dumps({"file": "products.csv", "skus": ["PC-102"]}).encode())
    assert status == 409 and "already" in err["error"]
    # a reloaded page finds the running job and re-attaches to its progress
    _, cfg = jcall(port, "GET", "/api/config")
    assert cfg["busy"] and cfg["job"] == started["job"]

    job = wait_for(port, started["job"])
    assert job["exit_code"] == 0 and job["run_id"], job["log"]
    assert any("Done: 2 PASS" in line for line in job["log"]), job["log"]

    _, res = jcall(port, "GET", f"/api/run/{job['run_id']}")
    assert [(r["SKU"], r["QA status"]) for r in res["rows"]] == [("PC-101", "PASS"), ("PC-105", "PASS")]

    status, headers, html = call(port, "GET", f"/runs/{job['run_id']}/report.html")
    assert status == 200 and b"Ridgeline 2-Person Tent" in html
    assert "default-src 'none'" in headers["Content-Security-Policy"], "no script may run inside the report"
    status, headers, md = call(port, "GET", f"/runs/{job['run_id']}/PC-105/flow.md")
    assert status == 200 and b"**Subject line options**" in md and headers["Content-Type"].startswith("text/markdown")
    status, headers, _ = call(port, "GET", f"/runs/{job['run_id']}/summary.csv?download=1")
    assert status == 200 and "attachment" in headers["Content-Disposition"]

    _, runs = jcall(port, "GET", "/api/runs")
    assert runs[0]["run_id"] == job["run_id"] and runs[0]["counts"]["PASS"] == 2
    assert all(r["run_id"] != "_uploads" for r in runs)


def test_a_run_with_no_ticked_products_is_refused(server):
    _, port, _ = server
    status, err = jcall(port, "POST", "/api/run", headers={"Content-Type": "application/json"},
                        body=json.dumps({"file": "products.csv", "skus": []}).encode())
    assert status == 400 and "Tick" in err["error"]


def test_setup_problem_is_shown_not_hidden(server, monkeypatch):
    """No key: the run ends without a report and the log carries run.py's clear setup message."""
    _, port, _ = server
    monkeypatch.setenv("GEMINI_API_KEY", "")
    status, started = jcall(port, "POST", "/api/run", headers={"Content-Type": "application/json"},
                            body=json.dumps({"file": "products.csv", "skus": ["PC-101"]}).encode())
    job = wait_for(port, started["job"])
    assert job["exit_code"] == 2 and job["run_id"] is None
    assert any("GEMINI_API_KEY is not set" in line for line in job["log"]), job["log"]
