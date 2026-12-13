"""Automatic QA for a generated email flow.

Every rule here is deterministic (no AI), so it gives the same answer every time.
The AI fact-checker lives in generator.py and adds its findings to the same report.

Severity:
  error   -> must be fixed before sending (product status FAIL)
  warning -> a human should look at it (product status REVIEW)
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from .loader import Product

ERROR = "error"
WARNING = "warning"


@dataclass
class Issue:
    severity: str          # error | warning
    check: str             # links | price | specs | risky_claim | placeholder | structure | length | fact_check
    message: str
    email: int | None = None   # 1-3, or None for the whole flow
    field: str | None = None   # subject_lines | preview_text | body | cta_url ...

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- helpers

TEXT_FIELDS = ("subject_lines", "preview_text", "body", "cta_text")


def _texts(email: dict) -> list[tuple[str, str]]:
    """(field_name, text) pairs for every piece of customer-facing copy in one email."""
    out = []
    for f in TEXT_FIELDS:
        v = email.get(f)
        if isinstance(v, list):
            out.extend((f, str(x)) for x in v)
        elif v:
            out.append((f, str(v)))
    return out


def _host(p) -> str:
    try:
        host = (p.hostname or "").lower()
        port = p.port
    except ValueError:  # malformed port etc.
        return "<invalid>"
    return f"{host}:{port}" if port else host


def _norm_url(u: str) -> str:
    """host[:port] + path. Userinfo ("site@evil.com") and query/fragment are dropped; path case is kept."""
    p = urlparse(u.strip())
    return f"{_host(p)}{p.path.rstrip('/')}"


URL_RE = re.compile(r"(?:https?|javascript|data|ftp|mailto):[^\s)\]>\"'<]+", re.I)
# Links written without a scheme ("www.rei.com", "pinecrest.example/basecamp-stove").
BARE_URL_RE = re.compile(
    r"(?<![\w@/.:-])(?:www\.)?(?:[a-z0-9-]+\.)+(?:com|net|org|io|co|us|shop|store|example)\b(?:/[^\s)\]>\"'<]*)?",
    re.I)


def find_links(text: str) -> list[str]:
    links = URL_RE.findall(text)
    rest = URL_RE.sub(" ", text)
    links += ["bare:" + m.group(0) for m in BARE_URL_RE.finditer(rest)]
    return [u.rstrip(".,;:!?") for u in links]

# --------------------------------------------------------------------------- prices

_AMT = r"(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
MONEY_RES = [
    re.compile(r"(?:US)?\$\s?" + _AMT, re.I),                              # $49, US$49.00, $ 49
    re.compile(r"\bUSD\s?" + _AMT, re.I),                                   # USD 49
    re.compile(r"\b" + _AMT + r"\s?(?:USD|dollars|bucks)\b", re.I),         # 49 USD, 49 bucks
    re.compile(r"\b" + _AMT + r"\s?\$", re.I),                              # 49$
]
OTHER_CURRENCY_RE = re.compile(r"[€£¥₹]\s?\d|\b\d+(?:[.,]\d+)?\s?(?:€|£|EUR|GBP|INR|euros?|pounds sterling)\b", re.I)


def find_prices(text: str) -> list[Decimal]:
    found, spans = [], []
    for rx in MONEY_RES:
        for m in rx.finditer(text):
            if any(m.start(1) < e and s < m.end(1) for s, e in spans):
                continue  # same amount already matched by another pattern
            spans.append((m.start(1), m.end(1)))
            try:
                found.append(Decimal(m.group(1).replace(",", "")))
            except InvalidOperation:
                pass
    return found


# --------------------------------------------------------------------------- specs (number + unit)

UNIT_PATTERNS = [
    ("oz", r"oz\.?|ounces?"),
    ("lb", r"lbs?\.?|pounds?"),
    # bare "in" is only an inch before punctuation/end or a size word ("12 in pan", "9 x 15 in"),
    # so "45 in Europe" or "1L in 3.5 min" are not read as inches
    ("in", r"inch(?:es)?|in\.?(?=\s*(?:$|[,;:!?)\]]|\.(?:\s|$)|\s(?:pan|pans|pot|pots|skillet|wide|long|tall|high|deep|"
           r"diameter|across|x|by)\b))|\""),
    ("ft", r"ft\.?|feet|foot"),
    ("mm", r"mm"),
    ("cm", r"cm"),
    ("g", r"g|grams?"),
    ("kg", r"kg|kilograms?"),
    ("l", r"l|liters?|litres?"),
    ("ml", r"ml"),
    ("min", r"min\.?|mins|minutes?"),
    ("sec", r"sec\.?|seconds?"),
    ("hr", r"hrs?\.?|hours?"),
    ("f", r"°\s?f|f|degrees?(?:\s?f(?:ahrenheit)?)?|-degree"),
    ("btu", r"btus?"),
    ("lumen", r"lumens?"),
    ("pct", r"%|percent"),
    ("person", r"persons?|people|man"),
    ("season", r"seasons?"),
    ("burner", r"burners?"),
    ("door", r"doors?"),
    ("mode", r"modes?"),
]
NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "single": 1, "dual": 2,
}
_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|" + "|".join(NUMBER_WORDS) + r")"
_UNITS = "|".join(f"(?P<{name}>{rx})" for name, rx in UNIT_PATTERNS)
# number, optional space/hyphen, unit, then a word boundary (or end / non-letter)
SPEC_RE = re.compile(_NUM + r"\s?-?\s?(?:" + _UNITS + r")(?![a-z])", re.I)
DIMENSION_RE = re.compile(r"(\d+(?:\.\d+)?)\s?[x×]\s?(\d+(?:\.\d+)?)\s?(?:in|inch(?:es)?|\"|cm|mm)\b", re.I)


def _to_num(tok: str) -> Decimal:
    tok = tok.lower()
    if tok in NUMBER_WORDS:
        return Decimal(NUMBER_WORDS[tok])
    return Decimal(tok.replace(",", ""))


# Product data often puts a word between a count and its noun ("3 light modes", "two 10,000 BTU burners").
# On the product-data side only, allow up to two words in between for countable things.
COUNT_UNITS = {"person", "season", "burner", "door", "mode"}
# In-between tokens are plain words or numbers ("light", "10,000", "BTU"); a comma after a token ends the phrase,
# so "4.8 lb, two doors" is not read as "4.8 doors".
_BETWEEN = r"(?:[a-z][a-z0-9-]*|\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
LOOSE_SPEC_RE = re.compile(_NUM + r"\s+(?:" + _BETWEEN + r"\s+){1,2}(?:" + _UNITS + r")(?![a-z])", re.I)


def find_allowed_specs(text: str) -> set[tuple[Decimal, str]]:
    """Specs the product data supports: exact matches plus loosely worded counts."""
    specs = find_specs(text)
    for m in LOOSE_SPEC_RE.finditer(text):
        unit = next(k for k, v in m.groupdict().items() if v is not None)
        if unit in COUNT_UNITS:
            specs.add((_to_num(m.group(1)), unit))
    return specs


def _is_negative(text: str, start: int) -> bool:
    """'-20F' / '−20F' / 'minus 20F' are negative; '3-season' or 'Two-Burner' are not."""
    before = text[:start]
    if re.search(r"minus\s*$", before, re.I):
        return True
    return bool(before) and before[-1] in "-−–" and (len(before) == 1 or not before[-2].isalnum())


def find_specs(text: str) -> set[tuple[Decimal, str]]:
    specs = set()
    for m in SPEC_RE.finditer(text):
        unit = next(k for k, v in m.groupdict().items() if v is not None)
        n = _to_num(m.group(1))
        specs.add((-n if _is_negative(text, m.start(1)) else n, unit))
    for m in DIMENSION_RE.finditer(text):  # "9 x 15 in" -> both 9 in and 15 in
        unit = "cm" if "cm" in m.group(0).lower() else "mm" if "mm" in m.group(0).lower() else "in"
        specs.add((_to_num(m.group(1)), unit))
        specs.add((_to_num(m.group(2)), unit))
    return specs


def _fmt_spec(spec: tuple[Decimal, str]) -> str:
    n, u = spec
    return f"{n:f} {u}"


# --------------------------------------------------------------------------- placeholders

BRACKET_RE = re.compile(r"\[[A-Za-z][^\]\n]{0,40}\]")
MERGE_TAG_RE = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")
LEFTOVER_RE = re.compile(r"\{\{|\}\}|\{%|%\}|\bTODO\b|\bTBD\b|lorem ipsum|\bXXX\b", re.I)
ANGLE_RE = re.compile(r"<\s*[A-Za-z][^<>\n]{0,40}>")  # "<customer name>" (bodies are plain text, so no HTML)


# --------------------------------------------------------------------------- the checks

MIN_BODY_WORDS = 20
PLACEHOLDER_RE = re.compile(r"^\W*$|^\s*<[^>]*>\s*$|^(?:\.\.\.|…|n/?a|tbd|none|null|string|text)$", re.I)


def _is_placeholder(text: str) -> bool:
    """True for copy the model left unfilled: '...', '<subject line>', 'N/A', 'string'."""
    return bool(PLACEHOLDER_RE.match(str(text).strip()))


def check_structure(flow: dict, config: dict) -> list[Issue]:
    issues = []
    emails = flow.get("emails")
    expected = len(config.get("emails", [])) or 3
    if not isinstance(emails, list) or len(emails) != expected:
        n = len(emails) if isinstance(emails, list) else 0
        return [Issue(ERROR, "structure", f"Flow has {n} emails, expected {expected}")]
    for i, e in enumerate(emails, start=1):
        subs = e.get("subject_lines") or []
        if len(subs) != 3:
            issues.append(Issue(ERROR, "structure", f"Has {len(subs)} subject line options, expected 3", i, "subject_lines"))
        elif len({s.strip().lower() for s in subs}) < 3:
            issues.append(Issue(WARNING, "structure", "Subject line options are not all different", i, "subject_lines"))
        if any(not str(s).strip() for s in subs):
            issues.append(Issue(ERROR, "structure", "A subject line is empty", i, "subject_lines"))
        elif any(_is_placeholder(s) for s in subs):
            issues.append(Issue(ERROR, "structure", "A subject line is placeholder text, not real copy", i, "subject_lines"))
        for f in ("preview_text", "body", "cta_text"):
            v = str(e.get(f) or "").strip()
            label = f.replace("_", " ").capitalize()
            if not v:
                if f != "cta_text":  # missing button text is handled as a warning in check_links
                    issues.append(Issue(ERROR, "structure", f"{label} is missing", i, f))
            elif _is_placeholder(v):
                issues.append(Issue(ERROR, "structure", f"{label} is placeholder text (\"{v[:40]}\"), not real copy", i, f))
        words = len(str(e.get("body") or "").split())
        if 0 < words < MIN_BODY_WORDS and not _is_placeholder(str(e.get("body"))):
            issues.append(Issue(ERROR, "structure", f"Body is only {words} words; too short to be a real email", i, "body"))
    return issues


EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]")


def check_lengths(flow: dict, config: dict) -> list[Issue]:
    lim = config.get("limits", {})
    smax = lim.get("subject_max_chars", 60)
    pmin, pmax = lim.get("preview_min_chars", 35), lim.get("preview_max_chars", 140)
    bmax = lim.get("body_max_words", 180)
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        for s in e.get("subject_lines") or []:
            if EMOJI_RE.search(s):
                issues.append(Issue(WARNING, "format", f"Subject contains an emoji (brand rule: none): \"{s}\"",
                                    i, "subject_lines"))
            if len(s) > smax:
                issues.append(Issue(WARNING, "length", f"Subject is {len(s)} chars (max {smax}): \"{s}\"", i, "subject_lines"))
        p = str(e.get("preview_text") or "")
        if p and not pmin <= len(p) <= pmax:
            issues.append(Issue(WARNING, "length", f"Preview text is {len(p)} chars (aim for {pmin}-{pmax})", i, "preview_text"))
        words = len(str(e.get("body") or "").split())
        if words > bmax:
            issues.append(Issue(WARNING, "length", f"Body is {words} words (max {bmax})", i, "body"))
    return issues


def check_links(flow: dict, product: Product, config: dict) -> list[Issue]:
    allowed = config.get("allowed_link_domains", [])
    product_scheme = urlparse(product.url).scheme.lower()
    product_key = _norm_url(product.url)
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        cta = str(e.get("cta_url") or "").strip()
        found = [(cta, "cta_url")] if cta else []
        for f, text in _texts(e):
            found += [(u, f) for u in find_links(text)]
        if not cta:
            issues.append(Issue(ERROR, "links", "Missing CTA link (no button URL)", i, "cta_url"))
        if not found:
            issues.append(Issue(ERROR, "links", "Email has no link to the product at all", i, "body"))
        seen = set()
        for u, f in found:
            if (u, f) in seen:
                continue
            seen.add((u, f))
            bare = u.startswith("bare:")
            shown = u[5:] if bare else u
            parsed = urlparse(("https://" + shown) if bare else shown)
            host = _host(parsed).split(":")[0]
            if parsed.scheme.lower() not in ("http", "https"):
                issues.append(Issue(ERROR, "links", f"Not a web link: {shown}", i, f))
            elif allowed and not any(host == d or host.endswith("." + d) for d in allowed):
                issues.append(Issue(ERROR, "links", f"Link goes outside the store: {shown}", i, f))
            elif not bare and parsed.scheme.lower() != product_scheme:
                issues.append(Issue(ERROR, "links", f"Link uses {parsed.scheme}:// but the product page is "
                                                    f"{product_scheme}:// : {shown}", i, f))
            elif _norm_url(parsed.geturl()) != product_key:
                issues.append(Issue(ERROR, "links", f"Link {shown} does not match the product page {product.url}", i, f))
            elif f in ("subject_lines", "preview_text"):
                issues.append(Issue(WARNING, "links", f"Link written in the {f.replace('_', ' ')}; it belongs in the button",
                                    i, f))
        if cta and not str(e.get("cta_text") or "").strip():
            issues.append(Issue(WARNING, "links", "CTA has a URL but no button text", i, "cta_text"))
    return issues


def check_prices(flow: dict, product: Product) -> list[Issue]:
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        for f, text in _texts(e):
            if OTHER_CURRENCY_RE.search(text):
                issues.append(Issue(ERROR, "price", f"Mentions a non-USD price ({OTHER_CURRENCY_RE.search(text).group(0)!r});"
                                                    f" the product price is ${product.price_str}", i, f))
            for amount in find_prices(text):
                if product.price is None or amount != product.price:
                    issues.append(Issue(
                        ERROR, "price",
                        f"Mentions ${amount} but the product price is ${product.price_str}",
                        i, f))
    return issues


def check_specs(flow: dict, product: Product) -> list[Issue]:
    allowed = find_allowed_specs(f"{product.name}. {product.description}")
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        seen = set()
        for f, text in _texts(e):
            for spec in find_specs(text):
                if spec not in allowed and (spec, f) not in seen:
                    seen.add((spec, f))
                    issues.append(Issue(
                        ERROR, "specs",
                        f"Spec \"{_fmt_spec(spec)}\" is not in the product data "
                        f"(allowed: {', '.join(sorted(_fmt_spec(s) for s in allowed)) or 'none'})",
                        i, f))
    return issues


# Email sign-offs are not claims: "Best," / "All the best," / "Best regards," / "Best wishes".
SIGN_OFF_RE = re.compile(r"(?im)^[ \t]*(?:all the best|best(?:\s+(?:regards|wishes))?|warm(?:est)? regards)[ \t]*[,.!]?[ \t]*$"
                         r"|\b(?:best regards|best wishes|all the best)\b")


def check_risky_phrases(flow: dict, product: Product, config: dict) -> list[Issue]:
    source = f"{product.name} {product.description} {' '.join(config.get('store_facts', []))}".lower()
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        for f, text in _texts(e):
            low = re.sub(r"\s+", " ", SIGN_OFF_RE.sub(" ", text).lower())
            for phrase in config.get("risky_phrases", []):
                p = phrase.lower()
                pattern = (r"(?<![a-z])" if p[0].isalnum() else "") + re.escape(p) + (r"(?![a-z])" if p[-1].isalnum() else "")
                if re.search(pattern, low) and p not in source:
                    issues.append(Issue(
                        WARNING, "risky_claim",
                        f"Uses \"{phrase}\", which is not backed by the product data or store facts",
                        i, f))
    return issues


def check_placeholders(flow: dict, config: dict) -> list[Issue]:
    allowed = set(config.get("allowed_merge_tags", []))
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        for f, text in _texts(e):
            for m in ANGLE_RE.finditer(text):
                issues.append(Issue(ERROR, "placeholder", f"Unfilled placeholder {m.group(0)}", i, f))
            for m in BRACKET_RE.finditer(text):
                issues.append(Issue(ERROR, "placeholder", f"Unfilled placeholder {m.group(0)}", i, f))
            tags = MERGE_TAG_RE.findall(text)
            for t in tags:
                if t not in allowed:
                    issues.append(Issue(ERROR, "placeholder", f"Unknown merge tag {{{{ {t} }}}}", i, f))
            leftover = LEFTOVER_RE.findall(MERGE_TAG_RE.sub("", text))
            if leftover:
                issues.append(Issue(ERROR, "placeholder", f"Leftover template text: {', '.join(set(leftover))}", i, f))
    return issues


def check_product_mentioned(flow: dict, product: Product) -> list[Issue]:
    key = product.name.split()[0].lower() if product.name else ""
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        all_text = " ".join(t for _, t in _texts(e)).lower()
        if key and key not in all_text:
            issues.append(Issue(WARNING, "structure", f"Product name ('{product.name}') never appears", i))
    return issues


def check_claim_evidence(flow: dict, product: Product, config: dict) -> list[Issue]:
    """The writer must quote evidence for each claim; that quote has to really be in the product data."""
    def squash(s: str) -> str:
        s = re.sub(r"[^a-z0-9.]+", " ", s.lower())
        s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)  # drop sentence dots, keep decimals like 3.1
        return re.sub(r"\s+", " ", s).strip()

    source = squash(" ".join([product.name, product.description, product.price_str, product.url,
                              *config.get("store_facts", [])]))
    issues = []
    for i, e in enumerate(flow.get("emails") or [], start=1):
        for c in e.get("claims") or []:
            ev = squash(str(c.get("evidence", "")))
            if ev and ev not in source:
                issues.append(Issue(
                    WARNING, "fact_check",
                    f"Claim \"{c.get('claim')}\" cites evidence \"{c.get('evidence')}\" that is not in the product data",
                    i))
    return issues


def run_checks(flow: dict, product: Product, config: dict) -> list[Issue]:
    issues = check_structure(flow, config)
    if any(x.check == "structure" and x.email is None for x in issues):
        return issues  # flow is malformed; other checks would be noise
    issues += check_links(flow, product, config)
    issues += check_prices(flow, product)
    issues += check_specs(flow, product)
    issues += check_risky_phrases(flow, product, config)
    issues += check_placeholders(flow, config)
    issues += check_lengths(flow, config)
    issues += check_product_mentioned(flow, product)
    issues += check_claim_evidence(flow, product, config)
    return issues


def status_for(issues: list[Issue]) -> str:
    if any(x.severity == ERROR for x in issues):
        return "FAIL"
    if issues:
        return "REVIEW"
    return "PASS"
