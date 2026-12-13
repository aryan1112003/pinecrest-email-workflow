"""Plant known defects into a REAL AI draft, to prove the QA catches them (used by --inject-errors).

Each defect maps to the QA check that must catch it. The auto-fix loop then asks the real AI to repair
the draft, so the demo shows detection and repair end to end.
"""
from __future__ import annotations

import copy
from decimal import Decimal

from .loader import Product

# (email number, description, QA check that must catch it)
DEFECTS = [
    (1, "unknown merge tag {{ product_name }}", "placeholder"),
    (2, "wrong price (product price minus $10)", "price"),
    (2, "button link sent to another website", "links"),
    (3, "invented spec 'weighs just 1 oz'", "specs"),
    (3, "invented claims 'fully waterproof' and 'free shipping'", "risky_claim"),
]


def inject_defects(flow: dict, product: Product) -> tuple[dict, list[dict]]:
    flow = copy.deepcopy(flow)
    emails = flow.get("emails") or []
    if len(emails) < 3:
        return flow, []  # draft is already malformed; QA will fail it anyway
    wrong_price = (product.price or Decimal("0")) - Decimal("10")
    e1, e2, e3 = emails[0], emails[1], emails[2]
    e1["body"] = f"{e1.get('body', '')}\n\nStill want the {{{{ product_name }}}}?"
    e2["body"] = f"{e2.get('body', '')}\n\nToday it's just ${wrong_price:.2f}."
    e2["cta_url"] = "https://pinecrest-deals.example.net/" + product.url.rstrip("/").rsplit("/", 1)[-1]
    e3["body"] = f"{e3.get('body', '')}\n\nIt weighs just 1 oz, it's fully waterproof, and you get free shipping."
    planted = [{"email": n, "defect": d, "must_be_caught_by": c} for n, d, c in DEFECTS]
    return flow, planted
