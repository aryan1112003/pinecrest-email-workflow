"""Read the product CSV and validate each row before any AI is called."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

# Accept a few spellings of each column so a teammate's spreadsheet export still works.
COLUMN_ALIASES = {
    "sku": ["sku", "id", "product id"],
    "name": ["name", "product name", "title"],
    "price": ["price (usd)", "price", "price usd"],
    "description": ["description", "desc", "product description"],
    "url": ["url", "link", "product url"],
}


@dataclass
class Product:
    sku: str
    name: str
    price: Decimal | None
    description: str
    url: str
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def price_str(self) -> str:
        return f"{self.price:.2f}" if self.price is not None else ""

    def as_prompt_dict(self) -> dict:
        return {
            "sku": self.sku,
            "name": self.name,
            "price_usd": self.price_str,
            "description": self.description,
            "url": self.url,
        }


def _map_columns(header: list[str]) -> dict[str, str]:
    normalized = {h.strip().lower(): h for h in header}
    mapping = {}
    for key, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in normalized:
                mapping[key] = normalized[alias]
                break
    missing = [k for k in COLUMN_ALIASES if k not in mapping]
    if missing:
        raise ValueError(
            f"CSV is missing column(s): {', '.join(missing)}. "
            f"Expected headers like: SKU, Name, Price (USD), Description, URL. Found: {header}"
        )
    return mapping


def parse_price(raw: str) -> Decimal | None:
    cleaned = (raw or "").replace("$", "").replace("USD", "").replace(",", "").strip()
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value > 0 else None


def validate_url(url: str, allowed_domains: list[str]) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return f"URL '{url}' is not a valid web address"
    host = parsed.netloc.lower()
    if allowed_domains and not any(host == d or host.endswith("." + d) for d in allowed_domains):
        return f"URL '{url}' is not on an allowed domain ({', '.join(allowed_domains)})"
    return None


def load_products(path: str | Path, allowed_domains: list[str] | None = None) -> list[Product]:
    allowed_domains = allowed_domains or []
    # utf-8-sig strips the BOM Excel adds when saving "CSV UTF-8".
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError(f"{path} is empty")
        cols = _map_columns(reader.fieldnames)
        products = []
        for i, row in enumerate(reader, start=2):  # row 1 is the header
            get = lambda k: (row.get(cols[k]) or "").strip()  # noqa: E731
            if not any(get(k) for k in COLUMN_ALIASES):
                continue  # blank line
            p = Product(
                sku=get("sku") or f"ROW-{i}",
                name=get("name"),
                price=parse_price(get("price")),
                description=get("description"),
                url=get("url"),
            )
            if not p.name:
                p.errors.append("Name is empty")
            if p.price is None:
                p.errors.append(f"Price '{get('price')}' is missing or not a positive number")
            if not p.description:
                p.errors.append("Description is empty (needed to check claims)")
            if not p.url:
                p.errors.append("URL is empty")
            else:
                err = validate_url(p.url, allowed_domains)
                if err:
                    p.errors.append(err)
            products.append(p)
    return products
