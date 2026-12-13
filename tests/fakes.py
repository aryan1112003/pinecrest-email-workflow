"""Test doubles. The shipped workflow only talks to real AI providers."""
import json
import re


class FakeProvider:
    """TEST DOUBLE ONLY (not shipped): a scripted stand-in for the AI so unit tests are fast and repeatable.

    inject_errors=True plants a wrong price, a wrong link and an invented claim in the FIRST draft,
    so you can watch QA catch them and the auto-fix loop repair them.
    """

    name = "fake"
    model = "fake-scripted"

    def __init__(self, inject_errors: bool = False):
        self.inject_errors = inject_errors

    def complete_json(self, system: str, user: str, schema: dict, tool_name: str) -> dict:
        if tool_name == "submit_fact_check":
            return self._fact_check(user)
        product = json.loads(re.search(r"PRODUCT DATA:\n(\{.*?\n\})", user, re.S).group(1))
        is_retry = "FAILED QA" in user
        return self._flow(product, broken=self.inject_errors and not is_retry)

    @staticmethod
    def _flow(p: dict, broken: bool) -> dict:
        name, price, url, desc = p["name"], p["price_usd"], p["url"], p["description"]
        specs = [s.strip() for s in re.split(r",\s+", desc) if s.strip()]  # keeps "10,000" intact
        first = specs[0]
        lead = specs[1] if len(specs) > 1 else specs[0]
        spec_lines = "\n".join(f"- {s}" for s in specs)
        emails = [
            {
                "step": 1,
                "send_delay": "2 hours after browse",
                "subject_lines": [
                    f"Still thinking about the {name}?",
                    f"Your {name} is waiting",
                    "Did something catch your eye?",
                ],
                "preview_text": f"{first}. Take another look when you're ready.",
                "body": (
                    "Hi {{ first_name }},\n\n"
                    f"You were checking out the {name}. Here's a quick reminder of what it brings to camp: "
                    f"{first.lower()}, {lead.lower()}.\n\n"
                    f"It's ${price} and ready when you are."
                ),
                "cta_text": "Take another look",
                "cta_url": url,
                "claims": [{"claim": s, "evidence": s} for s in (first, lead)],
            },
            {
                "step": 2,
                "send_delay": "1 day after browse",
                "subject_lines": [
                    f"What makes the {name} worth packing",
                    f"The {name}, spec by spec",
                    "A closer look before your next trip",
                ],
                "preview_text": f"Here's everything the {name} brings to your next trip.",
                "body": (
                    "Hi {{ first_name }},\n\n"
                    f"Here's the short version of why campers look at the {name}:\n\n"
                    f"{spec_lines}\n\n"
                    f"Everything you need to know is on the product page: {url}"
                ),
                "cta_text": "See full details",
                "cta_url": url,
                "claims": [{"claim": s, "evidence": s} for s in specs],
            },
            {
                "step": 3,
                "send_delay": "3 days after browse",
                "subject_lines": [
                    f"Any questions about the {name}?",
                    "We're happy to help you choose",
                    f"Last look: {name}",
                ],
                "preview_text": "Hit reply and a real camper on our team will answer.",
                "body": (
                    "Hi {{ first_name }},\n\n"
                    f"Still deciding on the {name}? If you have a question about it, just reply to this email "
                    "and someone from our team will get back to you.\n\n"
                    "Happy trails,\nThe Pinecrest Outdoor team"
                ),
                "cta_text": f"View the {name}",
                "cta_url": url,
                "claims": [],
            },
        ]
        if broken:
            e = emails[1]
            e["body"] = e["body"].replace(url, url.rsplit("/", 1)[0] + "/sale")
            e["body"] += f"\n\nIt's fully waterproof and today it's just ${float(price) - 10:.2f}."
            e["cta_url"] = ""
        return {"emails": emails}

    @staticmethod
    def _fact_check(user: str) -> dict:
        findings = []
        for i, block in enumerate(re.split(r"--- EMAIL \d ---", user)[1:], start=1):
            for sentence in re.split(r"(?<=[.!?])\s+|\n+", block):
                if "waterproof" in sentence.lower():
                    findings.append({
                        "email": i, "quote": sentence.strip(), "verdict": "unsupported",
                        "reason": "Product data does not say the product is waterproof.",
                    })
        return {"findings": findings}
