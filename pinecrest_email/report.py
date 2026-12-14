"""Write the run outputs: report.html (for people), flow.md (copy-paste), flow.json / qa.json (for tools), summary.csv."""
from __future__ import annotations

import csv
import html
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from .qa import ERROR

STATUS_HELP = {
    "PASS": "No problems found. Skim it, then load it into the email tool.",
    "REVIEW": "Only warnings. Read the yellow notes and decide. Usually fine with a small edit.",
    "FAIL": "Errors were still there after the auto-fix. Don't send it. Fix the red items or run again.",
    "SKIPPED": "The product row in the spreadsheet is incomplete. Fix the row and run again.",
    "ERROR": "The AI service failed (key, network or quota). Check .env and run again.",
}
COLORS = {"PASS": "#1a7f37", "REVIEW": "#9a6700", "FAIL": "#cf222e", "SKIPPED": "#6e7781", "ERROR": "#cf222e"}


WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_dirname(sku: str) -> str:
    """A folder name that can't escape the run folder or hit a reserved Windows name."""
    name = re.sub(r"[^A-Za-z0-9._-]", "_", str(sku)).strip(". ") or "item"
    return f"_{name}" if name.upper().split(".")[0] in WINDOWS_RESERVED else name


def _safe_href(url: str) -> str | None:
    """Only well-formed http(s) links are made clickable; javascript:, data: and garbled links
    (e.g. a price pasted in as a port, "pinecrest.example:24.0") are shown as plain text."""
    if not re.match(r"^https?://", url or "", re.I):
        return None
    try:
        parts = urlparse(url)
        parts.port  # raises ValueError for a non-numeric or out-of-range port
    except ValueError:
        return None
    return url if parts.hostname and not re.search(r"\s", url) else None


def ai_label(run_info: dict) -> str:
    """'gemini/gemini-3.5-flash' already names the model; only add it when the provider label lacks one."""
    provider, model = str(run_info.get("provider", "")), str(run_info.get("model", ""))
    return provider if "/" in provider or not model else f"{provider} / {model}"


def _csv_cell(v) -> object:
    """Stop spreadsheet formula injection: text starting with = + - @ is prefixed with a quote."""
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def _issue_dicts(r: dict) -> list[dict]:
    return [i if isinstance(i, dict) else i.to_dict() for i in r["issues"]]


# ------------------------------------------------------------------ markdown

def flow_markdown(r: dict) -> str:
    p = r["product"]
    lines = [
        f"# Browse-abandonment flow: {p['name']} ({r['sku']})",
        "",
        f"**QA status: {r['status']}**: {STATUS_HELP.get(r['status'], '')}",
        f"Price ${p['price_usd']} | {p['url']}",
        "",
    ]
    issues = _issue_dicts(r)
    if issues:
        lines += ["## QA flags", ""]
        for i in issues:
            where = f"Email {i['email']}" if i.get("email") else "Flow"
            lines.append(f"- **{i['severity'].upper()}** ({i['check']}, {where}): {i['message']}")
        lines.append("")
    for e in (r.get("flow") or {}).get("emails", []):
        lines += [
            f"## Email {e['step']} - send {e.get('send_delay', '')}",
            "",
            "**Subject line options**",
            *[f"{n}. {s}" for n, s in enumerate(e.get("subject_lines", []), start=1)],
            "",
            f"**Preview text:** {e.get('preview_text', '')}",
            "",
            "**Body**",
            "",
            e.get("body", ""),
            "",
            (f"**Button:** [{e.get('cta_text', '')}]({e.get('cta_url')})" if _safe_href(e.get("cta_url", ""))
             else f"**Button:** {e.get('cta_text', '')} (link not usable: `{e.get('cta_url', '')}`)"),
            "",
        ]
    return "\n".join(lines)


# ------------------------------------------------------------------ html

CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;margin:0;background:#f4f1ea;color:#1f2328;line-height:1.5}
header{background:#1e3a2f;color:#fff;padding:24px 32px}
header h1{margin:0 0 4px;font-size:22px} header p{margin:0;opacity:.85;font-size:14px}
main{max-width:1100px;margin:0 auto;padding:24px 32px}
table{border-collapse:collapse;width:100%;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 1px 2px rgba(0,0,0,.06)}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid #eee;font-size:14px} th{background:#faf8f3}
.badge{display:inline-block;padding:2px 10px;border-radius:12px;color:#fff;font-weight:600;font-size:12px}
.legend{font-size:13px;margin:12px 0 28px;color:#57606a} .legend span{margin-right:16px}
section.product{background:#fff;border-radius:10px;padding:20px 24px;margin:28px 0;box-shadow:0 1px 3px rgba(0,0,0,.08)}
section.product h2{margin:0 0 4px;font-size:20px} .meta{color:#57606a;font-size:13px;margin-bottom:12px}
ul.issues{padding-left:0;list-style:none;margin:12px 0}
ul.issues li{padding:6px 10px;border-radius:6px;margin:4px 0;font-size:13px}
li.error{background:#ffebe9;border-left:4px solid #cf222e} li.warning{background:#fff8c5;border-left:4px solid #bf8700}
.emails{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:16px;margin-top:16px}
.email{border:1px solid #e1ddd3;border-radius:8px;padding:14px 16px;background:#fdfcf9}
.email h3{margin:0 0 8px;font-size:15px} .email .when{font-weight:400;color:#57606a;font-size:12px}
.label{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:#6e7781;margin-top:10px}
ol.subjects{margin:4px 0;padding-left:20px;font-weight:600;font-size:14px}
.preview{font-style:italic;color:#444;font-size:14px}
.body{white-space:pre-wrap;font-size:14px;background:#fff;border:1px solid #eee;border-radius:6px;padding:10px;margin-top:4px}
.cta{display:inline-block;margin-top:10px;background:#1e3a2f;color:#fff;text-decoration:none;padding:7px 14px;border-radius:6px;font-size:13px}
.cta.missing{background:#cf222e}
.flagcount{font-size:12px;color:#cf222e;font-weight:600}
details{margin-top:10px;font-size:13px;color:#57606a}
"""


def _badge(status: str) -> str:
    return f'<span class="badge" style="background:{COLORS.get(status, "#6e7781")}">{status}</span>'


def _email_card(e: dict, issues: list[dict]) -> str:
    esc = html.escape
    mine = [i for i in issues if i.get("email") == e.get("step")]
    flag = f' <span class="flagcount">{len(mine)} flag(s)</span>' if mine else ""
    cta = e.get("cta_url") or ""
    label = esc(e.get("cta_text") or "(no button text)")
    if _safe_href(cta):
        cta_html = f'<a class="cta" href="{esc(cta)}">{label}</a><div class="meta">{esc(cta)}</div>'
    elif cta:  # never make javascript:/data: links clickable
        cta_html = f'<span class="cta missing">{label}</span><div class="meta">unsafe link not rendered: {esc(cta)}</div>'
    else:
        cta_html = '<span class="cta missing">NO LINK</span>'
    return f"""
<div class="email">
  <h3>Email {e.get('step')} <span class="when">· send {esc(str(e.get('send_delay', '')))}</span>{flag}</h3>
  <div class="label">Subject line options</div>
  <ol class="subjects">{''.join(f'<li>{esc(s)} <span class="meta">({len(s)})</span></li>' for s in e.get('subject_lines', []))}</ol>
  <div class="label">Preview text</div>
  <div class="preview">{esc(e.get('preview_text', ''))}</div>
  <div class="label">Body</div>
  <div class="body">{esc(e.get('body', ''))}</div>
  {cta_html}
</div>"""


def report_html(results: list[dict], run_info: dict) -> str:
    esc = html.escape
    rows = []
    for r in results:
        iss = _issue_dicts(r)
        n_err = sum(i["severity"] == ERROR for i in iss)
        rows.append(
            f"<tr><td>{esc(r['sku'])}</td><td><a href='#{esc(r['sku'])}'>{esc(r['product']['name'] or '(no name)')}</a></td>"
            f"<td>{_badge(r['status'])}</td><td>{n_err}</td><td>{len(iss) - n_err}</td>"
            f"<td>{len(r['attempts'])}</td><td>{esc(STATUS_HELP.get(r['status'], ''))}</td></tr>"
        )
    sections = []
    for r in results:
        p = r["product"]
        iss = _issue_dicts(r)
        issue_html = "".join(
            f'<li class="{i["severity"]}"><b>{"Email " + str(i["email"]) if i.get("email") else "Flow"}</b>'
            f' · {esc(i["check"])} · {esc(i["message"])}</li>'
            for i in sorted(iss, key=lambda x: (x["severity"] != ERROR, x.get("email") or 0))
        ) or '<li class="pass" style="background:#dafbe1;border-left:4px solid #1a7f37">All automatic checks passed.</li>'
        history = ""
        if len(r["attempts"]) > 1:
            history = "<details><summary>Auto-fix history</summary><ul>" + "".join(
                f"<li>Draft {a['attempt']}: {a['status']} ({len(a['issues'])} flags)"
                + (" <b>(shown above)</b>" if a['attempt'] == r.get('best_attempt') else "")
                + "".join(f"<br>&nbsp;&nbsp;- {esc(x['message'])}" for x in a["issues"] if x["severity"] == ERROR)
                + "</li>" for a in r["attempts"]
            ) + "</ul></details>"
        err = f"<p style='color:#cf222e'><b>Error:</b> {esc(r['error'])}</p>" if r.get("error") else ""
        if r.get("injected"):
            err += ("<details open><summary><b>Demo: defects planted in draft 1</b></summary><ul>" + "".join(
                f"<li>Email {d['email']}: {esc(d['defect'])} &rarr; "
                f"{'caught by ' + esc(d['must_be_caught_by']) + ' check' if d['caught'] else '<b style=color:#cf222e>MISSED</b>'}</li>"
                for d in r["injected"]) + "</ul></details>")
        emails = "".join(_email_card(e, iss) for e in (r.get("flow") or {}).get("emails", []))
        sections.append(f"""
<section class="product" id="{esc(r['sku'])}">
  <h2>{esc(p['name'] or r['sku'])} {_badge(r['status'])}</h2>
  <div class="meta">{esc(r['sku'])} · ${esc(p['price_usd'] or '?')} · <a href="{esc(p['url'])}">{esc(p['url'])}</a><br>{esc(p['description'])}</div>
  {err}
  <ul class="issues">{issue_html}</ul>
  {history}
  <div class="emails">{emails}</div>
</section>""")

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pinecrest browse-abandonment flows - {esc(run_info['run_id'])}</title><style>{CSS}</style></head>
<body>
<header><h1>Pinecrest Outdoor · Browse-abandonment flows</h1>
<p>Run {esc(run_info['run_id'])} · input: {esc(run_info['input'])} · AI: {esc(ai_label(run_info))}
 · fact-check: {'on' if run_info['fact_check'] else 'off'}</p></header>
<main>
<table><tr><th>SKU</th><th>Product</th><th>QA</th><th>Errors</th><th>Warnings</th><th>Drafts</th><th>What to do</th></tr>
{''.join(rows)}</table>
<div class="legend"><span>{_badge('PASS')} ready</span><span>{_badge('REVIEW')} read the yellow notes</span>
<span>{_badge('FAIL')} do not send</span><span>{_badge('SKIPPED')} fix the spreadsheet row</span></div>
{''.join(sections)}
</main></body></html>"""


# ------------------------------------------------------------------ write everything

def write_outputs(results: list[dict], run_info: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    for r in results:
        d = out_dir / safe_dirname(r["sku"])
        d.mkdir(exist_ok=True)
        if r.get("flow"):
            (d / "flow.json").write_text(json.dumps(r["flow"], indent=2, ensure_ascii=False), encoding="utf-8")
            (d / "flow.md").write_text(flow_markdown(r), encoding="utf-8")
        (d / "qa.json").write_text(json.dumps({
            "status": r["status"], "error": r.get("error"),
            "issues": _issue_dicts(r), "attempts": r["attempts"],
        }, indent=2, ensure_ascii=False), encoding="utf-8")

    with open(out_dir / "summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["SKU", "Name", "QA status", "Errors", "Warnings", "Drafts", "Issues"])
        for r in results:
            iss = _issue_dicts(r)
            n_err = sum(i["severity"] == ERROR for i in iss)
            w.writerow([_csv_cell(x) for x in (
                r["sku"], r["product"]["name"], r["status"], n_err, len(iss) - n_err, len(r["attempts"]),
                " | ".join(f"{i['severity']}: {i['message']}" for i in iss) or r.get("error") or "")])

    (out_dir / "run.json").write_text(json.dumps(run_info, indent=2), encoding="utf-8")
    report = out_dir / "report.html"
    report.write_text(report_html(results, run_info), encoding="utf-8")
    return report
