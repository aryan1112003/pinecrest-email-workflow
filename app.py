"""Pinecrest email flows - local web UI.

    python app.py            (or double-click start_ui.bat)

Opens http://127.0.0.1:8765 in the browser: pick or drop a product CSV, tick products, click Run, watch progress,
then read the report. Runs use exactly the same code as the command line: the UI starts `run.py` and shows its output.
Only standard-library Python is needed. The server listens on this computer only (127.0.0.1).
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from pinecrest_email.loader import load_products  # noqa: E402

UI_DIR = HERE / "ui"
DATA_DIR = HERE / "data"
MAX_UPLOAD = 5 * 1024 * 1024
PROVIDERS = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "mistral": "MISTRAL_API_KEY",
             "sarvam": "SARVAM_API_KEY", "openai": "OPENAI_API_KEY"}
RUN_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}(_\d+)?$")


class App:
    """Server state: where results go, and the one run that may be going at a time."""

    def __init__(self, out_dir: Path, env_file: Path | None = None):
        self.out_dir = out_dir
        self.upload_dir = out_dir / "_uploads"
        self.env_file = env_file if env_file is not None else HERE / ".env"
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ settings (never returns key values)
    def env(self) -> dict:
        values = dict(os.environ)
        try:
            from dotenv import dotenv_values
            if self.env_file.exists():
                values = {**{k: v for k, v in dotenv_values(self.env_file).items() if v}, **values}
        except ImportError:
            pass
        return values

    def config(self) -> dict:
        env = self.env()
        primary = (env.get("PROVIDER") or "anthropic").strip().lower()
        fallbacks = [f.strip().lower() for f in (env.get("FALLBACK_PROVIDERS") or "").split(",") if f.strip()]
        chain = [primary] + [f for f in fallbacks if f != primary]
        return {
            "env_file": self.env_file.exists(),
            "chain": [{"name": p, "key_set": bool(env.get(PROVIDERS.get(p, ""), "").strip()),
                       "known": p in PROVIDERS} for p in chain],
            "busy": self.running() is not None,
            "job": (self.running() or {}).get("id"),
        }

    # ------------------------------------------------------------------ product files
    def sample_files(self) -> list[dict]:
        return [{"id": p.name, "label": p.name} for p in sorted(DATA_DIR.glob("*.csv"))]

    def resolve_input(self, file_id: str) -> Path:
        """Only files from data/ or from this app's uploads can be used: never an arbitrary path."""
        name = Path(file_id).name
        if name != file_id or not name.lower().endswith(".csv"):
            raise ValueError("Unknown product file")
        for folder in (DATA_DIR, self.upload_dir):
            p = folder / name
            if p.is_file():
                return p
        raise ValueError("Unknown product file")

    def preview(self, path: Path) -> dict:
        config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
        products = load_products(path, config.get("allowed_link_domains"))
        return {"file": path.name, "products": [
            {"sku": p.sku, "name": p.name, "price": p.price_str, "description": p.description, "url": p.url,
             "ok": p.ok, "errors": p.errors} for p in products]}

    def save_upload(self, filename: str, data: bytes) -> Path:
        if not data:
            raise ValueError("The file is empty")
        if len(data) > MAX_UPLOAD:
            raise ValueError("The file is larger than 5 MB")
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(filename or "products").stem).strip("-")[:40] or "products"
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        path = self.upload_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}-{stem}.csv"
        path.write_bytes(data)
        return path

    # ------------------------------------------------------------------ runs
    def running(self) -> dict | None:
        return next((j for j in self.jobs.values() if j["state"] == "running"), None)

    def start(self, input_path: Path, skus: list[str], fact_check: bool) -> dict:
        with self.lock:
            if self.running():
                raise RuntimeError("A run is already going. Wait for it to finish.")
            args = [sys.executable, "-u", str(HERE / "run.py"), "--input", str(input_path), "--out", str(self.out_dir)]
            for s in skus:
                args += ["--sku", s]
            if not fact_check:
                args.append("--no-fact-check")
            job = {"id": uuid.uuid4().hex[:12], "state": "running", "log": [], "run_id": None,
                   "exit_code": None, "started": time.time(), "file": input_path.name, "skus": skus}
            self.jobs[job["id"]] = job
            env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
            proc = subprocess.Popen(args, cwd=HERE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace")
            threading.Thread(target=self._follow, args=(job, proc), daemon=True).start()
            return job

    def _follow(self, job: dict, proc: subprocess.Popen):
        for line in proc.stdout:
            line = line.rstrip()
            job["log"].append(line)
            m = re.match(r"Report: (.+)report\.html$", line)
            if m:
                job["run_id"] = Path(m.group(1).rstrip("\\/")).name
        job["exit_code"] = proc.wait()
        job["state"] = "done"

    def runs(self) -> list[dict]:
        out = []
        if not self.out_dir.exists():
            return out
        for d in sorted(self.out_dir.iterdir(), reverse=True):
            meta = d / "run.json"
            if d.is_dir() and RUN_ID_RE.match(d.name) and meta.exists():
                try:
                    info = json.loads(meta.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                out.append({"run_id": d.name, "counts": info.get("counts", {}), "provider": info.get("provider", ""),
                            "input": Path(str(info.get("input", ""))).name})
        return out[:30]

    def run_summary(self, run_id: str) -> dict:
        d = self.run_dir(run_id)
        info = json.loads((d / "run.json").read_text(encoding="utf-8"))
        import csv
        with open(d / "summary.csv", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        return {"run_id": run_id, "info": info, "rows": rows}

    def run_dir(self, run_id: str) -> Path:
        if not RUN_ID_RE.match(run_id or ""):
            raise ValueError("Unknown run")
        d = self.out_dir / run_id
        if not (d / "run.json").exists():
            raise ValueError("Unknown run")
        return d


def make_handler(app: App, port_holder: list):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Pinecrest/1"

        def log_message(self, *a):
            pass

        # -------------------------------------------------------------- helpers
        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200):
            self._send(status, json.dumps(obj).encode(), "application/json; charset=utf-8")

        def _error(self, status: int, message: str):
            self._json({"error": message}, status)

        def _host_ok(self) -> bool:
            # Blocks DNS-rebinding: only answer to the names this server really has.
            host = (self.headers.get("Host") or "").lower()
            return host in {f"127.0.0.1:{port_holder[0]}", f"localhost:{port_holder[0]}"}

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD + 1024:
                raise ValueError("The file is larger than 5 MB")
            return self.rfile.read(n) if n else b""

        # -------------------------------------------------------------- GET
        def do_GET(self):
            if not self._host_ok():
                return self._error(HTTPStatus.FORBIDDEN, "Open the app at http://127.0.0.1")
            path = unquote(urlparse(self.path).path)
            try:
                if path in ("/", "/index.html"):
                    return self._send(200, (UI_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
                if path == "/api/config":
                    return self._json(app.config())
                if path == "/api/samples":
                    return self._json(app.sample_files())
                if path.startswith("/api/preview/"):
                    return self._json(app.preview(app.resolve_input(path[len("/api/preview/"):])))
                if path == "/api/runs":
                    return self._json(app.runs())
                if path.startswith("/api/job/"):
                    job = app.jobs.get(path[len("/api/job/"):])
                    return self._json(job) if job else self._error(404, "Unknown job")
                if path.startswith("/api/run/"):
                    return self._json(app.run_summary(path[len("/api/run/"):]))
                if path.startswith("/runs/"):
                    return self._serve_run_file(path[len("/runs/"):])
            except ValueError as e:
                return self._error(404, str(e))
            return self._error(404, "Not found")

        def _serve_run_file(self, rel: str):
            run_id, _, sub = rel.partition("/")
            base = app.run_dir(run_id).resolve()
            target = (base / sub).resolve()
            if base not in target.parents or not target.is_file():
                return self._error(404, "Not found")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix in (".md", ".csv"):
                ctype = ("text/markdown" if target.suffix == ".md" else "text/csv") + "; charset=utf-8"
            headers = {}
            if target.suffix == ".html":  # the report: no scripts may run inside it
                ctype = "text/html; charset=utf-8"
                headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
            if "download=1" in self.path:
                headers["Content-Disposition"] = f'attachment; filename="{run_id}-{target.name}"'
            return self._send(200, target.read_bytes(), ctype, headers)

        # -------------------------------------------------------------- POST
        def do_POST(self):
            # A custom header can't be sent cross-site without a CORS preflight, which this server never allows,
            # so another website open in the browser can't start runs (and spend AI credit) behind your back.
            if not self._host_ok() or self.headers.get("X-Pinecrest") != "1":
                return self._error(HTTPStatus.FORBIDDEN, "Forbidden")
            path = urlparse(self.path).path
            try:
                if path == "/api/upload":
                    p = app.save_upload(unquote(self.headers.get("X-Filename") or ""), self._body())
                    return self._json(app.preview(p))
                if path == "/api/run":
                    req = json.loads(self._body() or b"{}")
                    skus = [str(s) for s in req.get("skus", [])][:500]
                    if not skus:
                        return self._error(400, "Tick at least one product")
                    job = app.start(app.resolve_input(str(req.get("file", ""))), skus, bool(req.get("fact_check", True)))
                    return self._json({"job": job["id"]})
            except RuntimeError as e:
                return self._error(409, str(e))
            except (ValueError, json.JSONDecodeError) as e:
                return self._error(400, str(e))
            return self._error(404, "Not found")

    return Handler


def serve(port: int = 8765, out_dir: Path | None = None, env_file: Path | None = None):
    app = App(out_dir or HERE / "output", env_file)
    port_holder = [port]
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, port_holder))
    port_holder[0] = httpd.server_address[1]
    url = f"http://127.0.0.1:{port_holder[0]}/"
    return app, httpd, url


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pinecrest email flows - local web UI")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    try:
        _, httpd, url = serve(args.port)
    except OSError:
        print(f"Port {args.port} is busy. Is the app already open? Try http://127.0.0.1:{args.port}/")
        return 1
    print(f"Pinecrest email flows is running at {url}\nKeep this window open while you use it. Close it to stop.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
