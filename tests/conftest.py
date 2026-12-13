"""Shared fixtures. Live tests run only when .env has a working provider key; otherwise they are skipped
(skips are listed in the summary, so nobody mistakes "not run" for "passed")."""
import copy
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from pinecrest_email.loader import Product

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

STOVE = Product("PC-102", "Ember Mini Camp Stove", Decimal("49.00"),
                "Canister stove, 3.1 oz, boils 1L in 3.5 min, piezo igniter",
                "https://pinecrest.example/ember-stove")


def clean_flow(product: Product = STOVE) -> dict:
    """A hand-written flow that passes every QA check: the baseline every mutation test starts from."""
    url = product.url
    bodies = [
        f"Hi {{{{ first_name }}}},\n\nYou were looking at the {product.name}. It weighs 3.1 oz and boils 1L in "
        f"3.5 min, so camp coffee comes quickly. It is ${product.price_str} and ready when you are.",
        f"Hi {{{{ first_name }}}},\n\nThe {product.name} is a canister stove with a piezo igniter. At 3.1 oz it "
        f"barely registers in your pack, and boiling 1L in 3.5 min means dinner starts sooner.",
        f"Hi {{{{ first_name }}}},\n\nStill deciding on the {product.name}? Reply to this email with any question "
        f"and someone from our team will help you choose.\n\nUnsubscribe: {{{{ unsubscribe_url }}}}",
    ]
    subjects = [
        [f"Still thinking about the {product.name}?", "Your camp kitchen, lighter", "Boil 1L in 3.5 min"],
        ["What 3.1 oz means on the trail", f"A closer look at the {product.name}", "Faster coffee at camp"],
        ["Any questions about the stove?", "We are happy to help", f"Last look: {product.name}"],
    ]
    return {"emails": [{
        "step": i + 1,
        "send_delay": d,
        "subject_lines": subjects[i],
        "preview_text": "A 3.1 oz canister stove with a piezo igniter. Take another look.",
        "body": bodies[i],
        "cta_text": "Take another look",
        "cta_url": url,
        "claims": [{"claim": "weighs 3.1 oz", "evidence": "3.1 oz"}],
    } for i, d in enumerate(["2 hours after browse", "1 day after browse", "3 days after browse"])]}


@pytest.fixture
def config():
    return copy.deepcopy(CONFIG)


@pytest.fixture
def flow():
    return clean_flow()


def _live_provider_or_skip():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    from pinecrest_email.providers import ProviderError, get_provider
    try:
        return get_provider()
    except ProviderError as e:
        pytest.skip(f"live provider not configured: {e}")


@pytest.fixture(scope="session")
def live_provider():
    return _live_provider_or_skip()


def pytest_collection_modifyitems(config, items):
    # Live tests run last so a slow/flaky network never hides an offline failure.
    items.sort(key=lambda it: it.get_closest_marker("live") is not None)
