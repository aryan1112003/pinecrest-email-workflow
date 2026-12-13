"""Generate -> QA -> auto-fix loop for one product."""
from __future__ import annotations

import re
import time

from . import defects, prompts, qa
from .loader import Product
from .providers import ProviderError


def _text(v) -> str:
    if isinstance(v, list):
        return " ".join(_text(x) for x in v)
    return "" if v is None else str(v)


def _normalize(flow, config: dict) -> dict:
    """Coerce whatever the model returned into the expected shape, so QA judges the copy, not the JSON.

    Nothing is invented here: a missing field stays empty and the QA structure check fails it.
    """
    steps = config.get("emails", [])
    emails = flow.get("emails") if isinstance(flow, dict) and isinstance(flow.get("emails"), list) else []
    out = []
    for i, e in enumerate(emails):
        e = e if isinstance(e, dict) else {}
        subs = e.get("subject_lines")
        subs = [subs] if isinstance(subs, str) else subs if isinstance(subs, list) else []
        claims = []
        for c in e.get("claims") if isinstance(e.get("claims"), list) else []:
            if isinstance(c, dict):
                claims.append({"claim": _text(c.get("claim")), "evidence": _text(c.get("evidence"))})
            elif isinstance(c, str):
                claims.append({"claim": c, "evidence": ""})
        out.append({
            "step": i + 1,  # position decides the step, whatever the model wrote
            "send_delay": _text(e.get("send_delay")) or (steps[i]["send_delay"] if i < len(steps) else ""),
            "subject_lines": [_text(x) for x in subs],
            "preview_text": _text(e.get("preview_text")),
            "body": _text(e.get("body")),
            "cta_text": _text(e.get("cta_text")),
            "cta_url": _text(e.get("cta_url")),
            "claims": claims,
        })
    return {"emails": out}


def fact_check(provider, product: Product, flow: dict, config: dict) -> list[qa.Issue]:
    system, user = prompts.factcheck_messages(product, flow, config)
    result = provider.complete_json(system, user, prompts.FACTCHECK_SCHEMA, "submit_fact_check")
    issues = []
    seen = set()
    severity = {"contradicts": qa.ERROR, "unsupported": qa.ERROR, "stretch": qa.WARNING}
    labels = {"contradicts": "contradicts the product data", "unsupported": "unsupported claim",
              "stretch": "claim goes beyond the data, check it"}
    findings = result.get("findings") if isinstance(result, dict) else None
    for f in findings if isinstance(findings, list) else []:
        if not isinstance(f, dict):
            continue
        verdict = f.get("verdict")
        quote = str(f.get("quote", "")).strip()
        if verdict not in severity or not quote:
            continue
        if re.match(r"^(https?://\S+|button:.*)$", quote, re.I):
            continue  # links are judged by the deterministic link check
        email = _email_number(f.get("email"), quote, flow)
        key = (email, quote.lower())
        if key in seen:
            continue
        seen.add(key)
        issues.append(qa.Issue(
            severity[verdict], "fact_check",
            f"AI fact-checker: {labels[verdict]}: \"{quote}\" - {f.get('reason', '')}",
            email,
        ))
    return issues


def _email_number(raw, quote: str, flow: dict) -> int | None:
    """Which email a finding is about. Models send 2, 2.0, "2" or "Email 2"; if none of that works,
    find the quoted words in the emails, so the reviewer is still pointed at the right one."""
    n_emails = len(flow.get("emails") or [])
    n = None
    if isinstance(raw, bool):
        n = None
    elif isinstance(raw, (int, float)) and float(raw).is_integer():
        n = int(raw)
    elif isinstance(raw, str):
        m = re.search(r"\d+", raw)
        n = int(m.group(0)) if m else None
    if n is not None and 1 <= n <= n_emails:
        return n

    def squash(s):
        return re.sub(r"\s+", " ", re.sub(r"[^\w$.%\s]", " ", str(s).lower())).strip()
    q = squash(quote)
    hits = [i for i, e in enumerate(flow.get("emails") or [], start=1)
            if q and q in squash(" ".join([*e.get("subject_lines", []), e.get("preview_text", ""),
                                           e.get("body", ""), e.get("cta_text", "")]))]
    return hits[0] if len(hits) == 1 else None


def generate_for_product(product: Product, provider, config: dict,
                         use_fact_check: bool = True, max_fixes: int = 2, inject_errors: bool = False,
                         log=print) -> dict:
    result = {
        "sku": product.sku,
        "product": product.as_prompt_dict(),
        "status": None,
        "flow": None,
        "issues": [],
        "attempts": [],
        "error": None,
    }
    if not product.ok:
        result["status"] = "SKIPPED"
        result["issues"] = [qa.Issue(qa.ERROR, "input", m) for m in product.errors]
        log(f"  [{product.sku}] SKIPPED - bad input row: {'; '.join(product.errors)}")
        return result

    def score(issues):
        # A malformed flow (wrong number of emails) stops QA early, so it has few issues but is the worst draft.
        broken = any(i.check == "structure" and i.email is None for i in issues)
        return (broken, sum(i.severity == qa.ERROR for i in issues), len(issues))

    best = None  # (flow, issues): auto-fix always starts from the best draft so far
    try:
        for attempt in range(1, max_fixes + 2):
            t0 = time.time()
            feedback = [
                (f"Email {i.email}: " if i.email else "") + f"[{i.check}] {i.message}" for i in best[1]
            ] if best else None
            system, user = prompts.writer_messages(product, config, feedback, best[0] if best else None)
            flow = _normalize(provider.complete_json(system, user, prompts.FLOW_SCHEMA, "submit_email_flow"), config)
            if inject_errors and attempt == 1:  # demo: plant known defects in the real AI's first draft
                flow, planted = defects.inject_defects(flow, product)
                result["injected"] = planted
                if not planted:
                    log(f"  [{product.sku}] could not plant demo defects: the AI's first draft is malformed "
                        f"(QA fails it anyway)")
                caught = {i.check for i in qa.run_checks(flow, product, config)}
                for d in planted:
                    d["caught"] = d["must_be_caught_by"] in caught
                log(f"  [{product.sku}] planted {len(planted)} defects in draft 1; "
                    f"QA caught {sum(d['caught'] for d in planted)}/{len(planted)}")
            issues = qa.run_checks(flow, product, config)
            if use_fact_check and flow["emails"]:
                try:
                    issues += fact_check(provider, product, flow, config)
                except ProviderError as e:
                    if e.fatal:
                        raise
                    issues.append(qa.Issue(qa.WARNING, "fact_check", f"AI fact-checker could not run ({e}); "
                                                                     f"claims were not AI-verified, read them yourself"))
                except Exception as e:  # an outage must not lose the draft, nor let it PASS unverified
                    issues.append(qa.Issue(qa.WARNING, "fact_check",
                                           f"AI fact-checker could not run ({type(e).__name__}: {e}); "
                                           f"claims were not AI-verified, read them yourself"))
            status = qa.status_for(issues)
            _, n_err, n_all = score(issues)
            log(f"  [{product.sku}] draft {attempt}: {status} "
                f"({n_err} errors, {n_all - n_err} warnings, {time.time() - t0:.1f}s)")
            result["attempts"].append({
                "attempt": attempt, "status": status,
                "issues": [i.to_dict() for i in issues],
            })
            if best is None or score(issues) < score(best[1]):
                best = (flow, issues)
                result["best_attempt"] = attempt
            if status != "FAIL" or attempt > max_fixes:
                break
            log(f"  [{product.sku}] auto-fixing {len(issues)} problem(s) from draft {result['best_attempt']}...")
    except Exception as e:  # keep the batch going if one product hits an API error
        result["error"] = str(e) if isinstance(e, ProviderError) else f"{type(e).__name__}: {e}"
        result["fatal"] = bool(getattr(e, "fatal", False))
        log(f"  [{product.sku}] {'ERROR' if best is None else 'auto-fix stopped'} - {result['error']}")
    if best is not None:
        result.update(flow=best[0], issues=best[1], status=qa.status_for(best[1]))
        if len(result["attempts"]) > 1:
            log(f"  [{product.sku}] kept draft {result['best_attempt']}: {result['status']}")
    else:
        result["status"] = "ERROR"
    return result
