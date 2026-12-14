"""Pinecrest Outdoor - browse-abandonment email flow generator.

Examples
  python run.py                                   # all products in data/products.csv
  python run.py --input data/new_products_example.csv
  python run.py --sku PC-102                      # one product
  python run.py --sku PC-102 --inject-errors      # plant defects in the real draft: watch QA catch, AI repair
"""
from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from pinecrest_email.generator import generate_for_product  # noqa: E402
from pinecrest_email.loader import load_products  # noqa: E402
from pinecrest_email.providers import ProviderError, get_provider  # noqa: E402
from pinecrest_email.report import write_outputs  # noqa: E402


def new_run_dir(base: Path, run_id: str) -> Path:
    """Claim a fresh folder for this run. mkdir is atomic, so two runs started in the same second
    (two teammates, or a scheduler) each get their own folder instead of writing into one."""
    base.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        out_dir = base / (run_id if n == 1 else f"{run_id}_{n}")
        try:
            out_dir.mkdir()
            return out_dir
        except FileExistsError:
            n += 1


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")
    except ImportError:
        pass

    ap = argparse.ArgumentParser(description="Generate 3-email browse-abandonment flows with automatic QA.")
    ap.add_argument("--input", "-i", default=str(HERE / "data" / "products.csv"), help="Product CSV")
    ap.add_argument("--sku", action="append", help="Only these SKUs (repeatable)")
    ap.add_argument("--provider", help="anthropic | gemini | mistral | sarvam | openai (default: PROVIDER in .env)")
    ap.add_argument("--model", help="Override the model name")
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--out", default=str(HERE / "output"), help="Folder for results")
    ap.add_argument("--max-fixes", type=int, default=2, help="Auto-fix attempts when QA fails (default 2)")
    ap.add_argument("--no-fact-check", action="store_true", help="Skip the AI fact-checker (deterministic QA only)")
    ap.add_argument("--inject-errors", action="store_true",
                    help="Demo: plant a wrong price, wrong link, fake spec and fake claims in the first real draft")
    ap.add_argument("--open", action="store_true", help="Open the HTML report when done")
    args = ap.parse_args(argv)

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    try:
        products = load_products(args.input, config.get("allowed_link_domains"))
    except (OSError, ValueError) as e:
        print(f"Could not read the product file: {e}")
        return 2
    if args.sku:
        wanted = {s.upper() for s in args.sku}
        products = [p for p in products if p.sku.upper() in wanted]
    if not products:
        print("No products to process.")
        return 2

    try:
        provider = get_provider(args.provider, args.model)
    except ProviderError as e:
        print(f"Setup problem: {e}")
        return 2

    run_id = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    ai_label = provider.describe() if hasattr(provider, "describe") else f"{provider.name} / {provider.model}"
    print(f"Pinecrest email flows | {len(products)} product(s) | AI: {ai_label}")
    results = []
    for n_done, p in enumerate(products):
        r = generate_for_product(p, provider, config,
                                 use_fact_check=not args.no_fact_check, max_fixes=args.max_fixes,
                                 inject_errors=args.inject_errors)
        results.append(r)
        if r.get("fatal"):  # bad key / no credit: every other product would fail the same way
            rest = products[n_done + 1:]
            print(f"\nStopped: {r['error']}")
            if rest:
                print(f"Not run: {', '.join(x.sku for x in rest)}")
            results += [{"sku": x.sku, "product": x.as_prompt_dict(), "status": "ERROR", "flow": None,
                         "issues": [], "attempts": [], "error": f"Not run: {r['error']}"} for x in rest]
            break

    run_info = {
        "run_id": run_id, "input": str(args.input),
        "provider": " -> ".join(getattr(provider, "used", [])) or provider.name, "model": provider.model,
        "provider_chain": ai_label,
        "fact_check": not args.no_fact_check, "max_fixes": args.max_fixes, "inject_errors": args.inject_errors,
        "counts": {s: sum(r["status"] == s for r in results) for s in ("PASS", "REVIEW", "FAIL", "SKIPPED", "ERROR")},
    }
    out_dir = new_run_dir(Path(args.out), run_id)
    report = write_outputs(results, run_info, out_dir)

    c = run_info["counts"]
    print(f"\nDone: {c['PASS']} PASS, {c['REVIEW']} REVIEW, {c['FAIL']} FAIL, {c['SKIPPED']} SKIPPED, {c['ERROR']} ERROR")
    print(f"Report: {report}")
    if args.open:
        webbrowser.open(report.as_uri())
    return 1 if (c["FAIL"] or c["ERROR"]) else 0


if __name__ == "__main__":
    sys.exit(main())
