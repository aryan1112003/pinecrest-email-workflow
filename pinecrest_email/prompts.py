"""Prompts and output schemas for the writer and the fact-checker."""
from __future__ import annotations

import json

from .loader import Product

# ---------------------------------------------------------------- writer

FLOW_SCHEMA = {
    "type": "object",
    "properties": {
        "emails": {
            "type": "array",
            "minItems": 3,
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "step": {"type": "integer"},
                    "send_delay": {"type": "string", "description": "when to send, e.g. 2 hours after browse"},
                    "subject_lines": {"type": "array", "minItems": 3, "maxItems": 3,
                                      "items": {"type": "string", "description": "a different real subject line, under 60 characters"}},
                    "preview_text": {"type": "string", "description": "real preview text, 35-140 characters"},
                    "body": {"type": "string", "description": "the full plain-text email body, 60-180 words, paragraphs separated by blank lines"},
                    "cta_text": {"type": "string", "description": "button text, 2-5 words"},
                    "cta_url": {"type": "string", "description": "the product URL, copied exactly"},
                    "claims": {
                        "type": "array",
                        "description": "Every factual statement about the product made in this email, with the exact words from the product data that support it.",
                        "items": {
                            "type": "object",
                            "properties": {"claim": {"type": "string", "description": "a product fact stated in this email"},
                                           "evidence": {"type": "string", "description": "the exact words from the product description that back it"}},
                            "required": ["claim", "evidence"],
                        },
                    },
                },
                "required": ["step", "send_delay", "subject_lines", "preview_text", "body", "cta_text", "cta_url", "claims"],
            },
        }
    },
    "required": ["emails"],
}

WRITER_SYSTEM = """You are the senior lifecycle email copywriter for {store_name}, an online camping gear shop.
You write browse-abandonment emails: the shopper looked at a product page but did not add it to cart.

BRAND VOICE: {brand_voice}

HARD RULES (an automatic QA check will reject the email if you break any of them):
1. FACTS: Only state product facts that appear in the PRODUCT DATA or the STORE FACTS below. You may explain what a listed
   fact means for the camper (e.g. "3.1 oz" -> "barely noticeable in your pack"), but never add new specs, materials,
   features, certifications, comparisons, awards, reviews, ratings, stock levels or use-cases that need facts you weren't given
   (e.g. don't call a 3-season tent "waterproof" or say a stove "works in any weather"). No superlatives or rankings
   ("best", "lightest", "#1") and no comparisons with other products or brands.
2. NUMBERS: Write every number and unit exactly as it appears in the product data (e.g. "3.1 oz", "1L", "20F").
   Do not convert units, round, add up, or invent new numbers. Don't put numbers in the copy other than the ones given,
   except the product's own price.
3. PRICE: If you mention price, use exactly ${price}. Never mention any other dollar amount, discount, sale, coupon,
   free shipping, warranty, returns policy or deadline unless it is listed in STORE FACTS.
4. LINKS: cta_url must be exactly {url} (copy it character for character). Do NOT write any URL in the body,
   subject or preview text; the button carries the link.
5. MERGE TAGS: You may use only {merge_tags}. No other placeholders like [Name] or {{{{product}}}}.
6. FORMAT: Each email has exactly 3 different subject line options (max {subject_max} characters each, no emojis),
   preview text of {preview_min}-{preview_max} characters that adds to the subject rather than repeating it,
   a plain-text body of at most {body_max} words, and short CTA button text.
7. CLAIMS LIST: For each email, list every factual statement about the product you made, with the exact words from the
   product data that back it up. If you can't quote evidence for a statement, remove the statement from the copy.

STORE FACTS (store-wide policies you may mention): {store_facts}
"""

WRITER_USER = """Write a 3-email browse-abandonment flow for this product.

PRODUCT DATA:
{product_json}

THE FLOW:
{steps}

Return the flow using the required JSON structure.{feedback}"""

FEEDBACK_BLOCK = """

IMPORTANT - YOUR PREVIOUS DRAFT FAILED QA. Fix every problem below and keep everything else that was good.

PROBLEMS:
{problems}

PREVIOUS DRAFT:
{draft}
"""


def writer_messages(product: Product, config: dict, feedback: list[str] | None = None,
                    previous_flow: dict | None = None) -> tuple[str, str]:
    lim = config.get("limits", {})
    facts = config.get("store_facts") or []
    tags = ", ".join("{{ " + t + " }}" for t in config.get("allowed_merge_tags", [])) or "none"
    system = WRITER_SYSTEM.format(
        store_name=config.get("store_name", "the store"),
        brand_voice=config.get("brand_voice", ""),
        price=product.price_str,
        url=product.url,
        merge_tags=tags,
        subject_max=lim.get("subject_max_chars", 60),
        preview_min=lim.get("preview_min_chars", 35),
        preview_max=lim.get("preview_max_chars", 140),
        body_max=lim.get("body_max_words", 180),
        store_facts="\n".join(f"- {f}" for f in facts) if facts else "NONE. Do not mention any store policies.",
    )
    steps = "\n".join(
        f"Email {s['step']} - send {s['send_delay']}: {s['goal']}" for s in config.get("emails", [])
    )
    fb = FEEDBACK_BLOCK.format(
        problems="\n".join(f"- {p}" for p in feedback),
        draft=json.dumps(previous_flow or {}, indent=1, ensure_ascii=False),
    ) if feedback else ""
    user = WRITER_USER.format(
        product_json=json.dumps(product.as_prompt_dict(), indent=2), steps=steps, feedback=fb
    )
    return system, user


# ---------------------------------------------------------------- fact-checker

FACTCHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "email": {"type": "integer", "description": "1, 2 or 3"},
                    "quote": {"type": "string", "description": "The exact words from the email"},
                    "verdict": {"type": "string", "enum": ["supported", "opinion", "stretch", "unsupported", "contradicts"]},
                    "reason": {"type": "string"},
                },
                "required": ["email", "quote", "verdict", "reason"],
            },
        }
    },
    "required": ["findings"],
}

FACTCHECK_SYSTEM = """You are a strict compliance fact-checker for marketing emails. You have NOT seen how the emails were
written. Your only job: find product claims that are not supported by the product data.

For each email, go through every statement about the product (what it is, what it does, what it's made of, how it
performs, who it's for, how it compares, any policy or offer). Classify each one:
- "supported": directly stated in the product data, OR a plain-language benefit that follows directly from a listed fact.
  These are SUPPORTED, do not flag them: "3.1 oz" -> "barely noticeable in your pack" / "light"; "boils 1L in 3.5 min"
  -> "hot coffee fast"; "rated to 20F" -> "for chilly nights" / "keeps you warm"; "compresses to 9 x 15 in" -> "packs small";
  "flick-lock" -> "quick to adjust"; "carbon fiber" -> "light and stiff"; "wind guards" -> "helps on breezy days";
  "two doors" -> "no crawling over your tent-mate". Mentioning the product name or asking a question is not a claim.
  NOT supported: "Freestanding" -> "pitches without stakes" (freestanding tents still use stakes in wind).
- "stretch": a benefit or use-case drawn from a listed fact that goes a bit further than the fact itself
  (e.g. "rated to 20F" -> "perfect for winter camping"). A human will judge these.
- "contradicts": changes something in the product data: a different number, unit, size, name, material or URL
  (e.g. "9 x 10 in" when the data says "9 x 15 in", "Driftwood 200F" instead of "Driftwood 20F").
- "opinion": subjective, non-verifiable sentiment that makes no factual promise ("a great pick for weekend trips",
  "you'll love it").
- "unsupported": adds a fact, number, feature, material, performance, durability, weather, comparison, social-proof,
  stock, price, discount, shipping, warranty or policy claim that the product data and store facts do not state.

Use "unsupported" only for statements that add a NEW fact (a number, feature, material, performance level, weather
or season rating, comparison, offer or policy) that a reasonable shopper would treat as a promise.
Ignore URLs and button text (they are checked separately). Do not flag the same quote twice. Report every unsupported claim; you may skip
supported ones to keep the list short."""

FACTCHECK_USER = """PRODUCT DATA:
{product_json}

STORE FACTS: {store_facts}

EMAILS:
{emails}"""


def factcheck_messages(product: Product, flow: dict, config: dict) -> tuple[str, str]:
    facts = config.get("store_facts") or []
    parts = []
    for i, e in enumerate(flow.get("emails", []), start=1):
        parts.append(
            f"--- EMAIL {i} ---\n"
            f"Subject options: {' | '.join(e.get('subject_lines', []))}\n"
            f"Preview: {e.get('preview_text', '')}\n"
            f"Body:\n{e.get('body', '')}\n"
            f"Button: {e.get('cta_text', '')}"
        )
    user = FACTCHECK_USER.format(
        product_json=json.dumps(product.as_prompt_dict(), indent=2),
        store_facts="; ".join(facts) if facts else "none",
        emails="\n\n".join(parts),
    )
    return FACTCHECK_SYSTEM, user
