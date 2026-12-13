"""AI providers. Each one turns (system prompt, user prompt, JSON schema) into a Python dict.

  anthropic -> Claude via the Anthropic API (forced tool-use, so the JSON always matches the schema)
  openai    -> any OpenAI-compatible endpoint: OpenAI, Groq, or local Ollama (http://localhost:11434/v1)
  mock      -> no AI at all; deterministic copy for testing the pipeline and demoing the QA
"""
from __future__ import annotations

import json
import os
import re


class ProviderError(RuntimeError):
    pass


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str | None = None):
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover
            raise ProviderError("Run: pip install -r requirements.txt") from e
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise ProviderError("ANTHROPIC_API_KEY is not set. Add it to the .env file (see .env.example).")
        self.model = model or os.getenv("ANTHROPIC_MODEL") or "claude-sonnet-5-5"
        self.client = anthropic.Anthropic()

    def complete_json(self, system: str, user: str, schema: dict, tool_name: str) -> dict:
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=8000,
            system=system,
            messages=[{"role": "user", "content": user}],
            tools=[{"name": tool_name, "description": "Submit the result.", "input_schema": schema}],
            tool_choice={"type": "tool", "name": tool_name},
        )
        for block in resp.content:
            if block.type == "tool_use":
                return block.input
        raise ProviderError(f"Model returned no structured output (stop_reason={resp.stop_reason})")


class OpenAICompatibleProvider:
    name = "openai"

    def __init__(self, model: str | None = None, *, key: str | None = None, base_url: str | None = None,
                 default_model: str = "gpt-4o-mini", key_var: str = "OPENAI_API_KEY", name: str = "openai"):
        try:
            from openai import OpenAI
        except ImportError as e:  # pragma: no cover
            raise ProviderError("Run: pip install -r requirements.txt") from e
        self.name = name
        base_url = base_url or os.getenv("OPENAI_BASE_URL") or None
        key = key or os.getenv("OPENAI_API_KEY") or ("ollama" if base_url else None)
        if not key:
            raise ProviderError(f"{key_var} is not set. Add it to the .env file (see .env.example).")
        self.model = model or default_model
        self.client = OpenAI(api_key=key, base_url=base_url, max_retries=2, timeout=180)
        self._json_mode = True
        self.max_tokens = int(os.getenv("MAX_OUTPUT_TOKENS") or 8000)
        self._temperature = 0.0

    def _create(self, messages: list[dict]):
        kw = {"model": self.model, "messages": messages, "max_tokens": self.max_tokens,
              "temperature": self._temperature}
        if self._json_mode:
            kw["response_format"] = {"type": "json_object"}
        try:
            return self.client.chat.completions.create(**kw)
        except Exception as e:
            status = getattr(e, "status_code", None)
            if status in (401, 403):
                raise ProviderError(f"{self.name} rejected the API key (HTTP {status}). Check the key in .env.") from e
            if status in (400, 422) and (self._json_mode or self.max_tokens):
                # Server doesn't accept JSON mode or this max_tokens: fall back to plain settings once.
                self._json_mode, self.max_tokens = False, None
                return self._create(messages)
            raise

    @staticmethod
    def _parse(text: str) -> dict:
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)  # reasoning models
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", text, re.S)
            if not m:
                raise
            return json.loads(m.group(0))

    def complete_json(self, system: str, user: str, schema: dict, tool_name: str) -> dict:
        # Smaller / open models copy a raw JSON Schema back instead of filling it in,
        # so show them a filled-in example of the shape instead.
        sys_prompt = (
            f"{system}\n\nOUTPUT FORMAT: respond with ONLY one JSON object (no prose, no markdown) with exactly "
            f"this shape. Replace every <...> with real content and keep array lengths as shown:\n"
            f"{json.dumps(schema_example(schema), indent=1)}"
        )
        messages = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user}]
        # Low temperature: open models garble URLs and numbers (e.g. "ember-102", "9.9 oz") when it is high.
        # Measured on sarvam-105b: errors per product rose from 0-1 at 0.0 to up to 15 at 0.6.
        self._temperature = float(os.getenv("TEMPERATURE") or 0.0)
        required = schema.get("required", [])
        problem = ""
        for _ in range(3):
            resp = self._create(messages)
            choice = resp.choices[0]
            text = choice.message.content or ""
            try:
                data = self._parse(text)
                missing = [k for k in required if k not in data]
                if not missing:
                    return data
                problem = f"the JSON is missing the key(s) {missing}"
            except json.JSONDecodeError as e:
                problem = f"it was not valid JSON ({e}{'; it was cut off' if choice.finish_reason == 'length' else ''})"
            messages = messages[:2] + [
                {"role": "assistant", "content": text[:4000]},
                {"role": "user", "content": f"That reply can't be used: {problem}. Reply again with ONLY the "
                                            f"complete JSON object in the exact shape from the instructions, filled in."},
            ]
        raise ProviderError(f"{self.name} did not return usable JSON after 3 tries: {problem}")


def schema_example(schema: dict, name: str = "") -> object:
    """Turn a JSON Schema into a filled-in-looking example of its shape."""
    t = schema.get("type")
    if t == "object":
        return {k: schema_example(v, k) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        n = schema.get("minItems") or 1
        item = schema.get("items", {})
        items = [schema_example(item, name) for _ in range(n)]
        for i, it in enumerate(items, start=1):
            if isinstance(it, dict) and "step" in it:
                it["step"] = i
        return items
    if t == "integer":
        return 1
    if "enum" in schema:
        return "<one of: " + " | ".join(schema["enum"]) + ">"
    return f"<{schema.get('description') or name.replace('_', ' ')}>"


class MockProvider:
    """Offline stand-in for the AI. Builds simple, rule-based copy from the product row.

    inject_errors=True plants a wrong price, a wrong link and an invented claim in the FIRST draft,
    so you can watch QA catch them and the auto-fix loop repair them.
    """

    name = "mock"
    model = "mock-template-v1"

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


def get_provider(name: str | None = None, model: str | None = None, inject_errors: bool = False):
    name = (name or os.getenv("PROVIDER") or "anthropic").lower()
    if name == "anthropic":
        return AnthropicProvider(model)
    if name in ("openai", "ollama"):
        return OpenAICompatibleProvider(model, default_model=os.getenv("OPENAI_MODEL") or "gpt-4o-mini")
    if name == "sarvam":  # Sarvam AI's OpenAI-compatible endpoint
        return OpenAICompatibleProvider(
            model, key=os.getenv("SARVAM_API_KEY") or "", name="sarvam", key_var="SARVAM_API_KEY",
            base_url=os.getenv("SARVAM_BASE_URL") or "https://api.sarvam.ai/v1",
            default_model=os.getenv("SARVAM_MODEL") or "sarvam-105b",
        )
    if name == "mock":
        return MockProvider(inject_errors=inject_errors)
    raise ProviderError(f"Unknown provider '{name}'. Use anthropic, openai, sarvam or mock.")
