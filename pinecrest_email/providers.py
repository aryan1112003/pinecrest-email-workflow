"""AI providers. Each one turns (system prompt, user prompt, JSON schema) into a Python dict.

  anthropic -> Claude via the Anthropic API (forced tool-use, so the JSON always matches the schema)
  openai    -> any OpenAI-compatible endpoint: OpenAI, Groq, or local Ollama (http://localhost:11434/v1)
  sarvam    -> Sarvam AI's OpenAI-compatible endpoint (sarvam-105b)
"""
from __future__ import annotations

import json
import os
import re


class ProviderError(RuntimeError):
    """fatal=True means every later call will fail the same way (bad key, no credit), so the run should stop."""

    def __init__(self, message: str, fatal: bool = False, switchable: bool | None = None):
        super().__init__(message)
        self.fatal = fatal
        # switchable: a fallback provider should take over (account problem, or quota used up on every key)
        self.switchable = fatal if switchable is None else switchable


def account_error(name: str, exc: Exception) -> ProviderError | None:
    """Turn an account-level API failure into a clear, fatal ProviderError; None if it is not one."""
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status == 429 and "insufficient_quota" not in text:
        return None  # quota/rate limit (e.g. Gemini's free daily quota): handled as "quota used up", not "no billing"
    # Checked before 401/403: some providers send "no billing" as a 403 (e.g. Gemini's "free tier is not available").
    if status == 402 or any(t in text for t in ("credit balance", "insufficient_quota", "insufficient credits",
                                                "free tier is not available", "subscription", "billing")):
        where = BILLING_PAGES.get(name.lower(), "the provider's billing page")
        return ProviderError(f"{name} accepted the key, but the account has no API credit or paid plan. "
                             f"Add one at {where}, or use another provider.", fatal=True)
    if status in (401, 403) or (status == 400 and any(t in text for t in (
            "valid api key", "api key not valid", "invalid api key", "incorrect api key", "api_key_invalid"))):
        return ProviderError(f"{name} rejected the API key (HTTP {status}). Check the key in .env.", fatal=True)
    return None


BILLING_PAGES = {
    "anthropic": "console.anthropic.com > Plans & Billing",
    "gemini": "aistudio.google.com > Billing",
    "mistral": "console.mistral.ai > Billing",
    "sarvam": "dashboard.sarvam.ai",
    "openai": "platform.openai.com > Billing",
}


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
        try:
            resp = self.client.messages.create(
                model=self.model,
                max_tokens=8000,
                system=system,
                messages=[{"role": "user", "content": user}],
                tools=[{"name": tool_name, "description": "Submit the result.", "input_schema": schema}],
                tool_choice={"type": "tool", "name": tool_name},
            )
        except Exception as e:
            raise (account_error("Anthropic", e) or e) from e
        for block in resp.content:
            if block.type == "tool_use":
                return block.input
        raise ProviderError(f"Model returned no structured output (stop_reason={resp.stop_reason})")


class OpenAICompatibleProvider:
    name = "openai"

    def __init__(self, model: str | None = None, *, key: str | None = None, base_url: str | None = None,
                 default_model: str = "gpt-4o-mini", key_var: str = "OPENAI_API_KEY", name: str = "openai",
                 backup_keys: list[str] | None = None, extra_body: dict | None = None):
        try:
            from openai import OpenAI
        except ImportError as e:  # pragma: no cover
            raise ProviderError("Run: pip install -r requirements.txt") from e
        self.name = name
        base_url = base_url or os.getenv("OPENAI_BASE_URL") or None
        if name == "openai":  # generic endpoint: OPENAI_API_KEY, or any placeholder for a local Ollama server
            key = key or os.getenv("OPENAI_API_KEY") or ("ollama" if base_url else None)
        if not key:
            raise ProviderError(f"{key_var} is not set. Add it to the .env file (see .env.example).")
        self.model = model or default_model
        self._OpenAI, self._base_url = OpenAI, base_url
        # Backup keys are tried in order when a key is refused, out of credit or out of quota.
        self._keys = [key] + [k for k in (backup_keys or []) if k and k != key]
        self._key_index = 0
        self._key_failures: list[str] = []
        self.extra_body = extra_body or {}
        self.client = OpenAI(api_key=key, base_url=base_url, max_retries=2, timeout=180)
        self._json_mode = True
        self.max_tokens = int(os.getenv("MAX_OUTPUT_TOKENS") or 8000)
        self._temperature = 0.0

    def _create(self, messages: list[dict]):
        kw = {"model": self.model, "messages": messages, "max_tokens": self.max_tokens,
              "temperature": self._temperature}
        if self._json_mode:
            kw["response_format"] = {"type": "json_object"}
        if getattr(self, "extra_body", None):
            kw["extra_body"] = self.extra_body
        try:
            return self.client.chat.completions.create(**kw)
        except Exception as e:
            status = getattr(e, "status_code", None)
            fatal = account_error(self.name, e)
            if (fatal or status == 429) and getattr(self, "_keys", None) and self._next_key(f"key {self._key_index + 1}: "
                                                            f"{fatal or f'HTTP {status} (quota or rate limit)'}"):
                return self._create(messages)
            if status == 429 and not fatal:  # every key is rate-limited or out of quota
                raise ProviderError(f"{self.name}: free quota or rate limit used up (resets later, or add billing)"
                                    + (f" on all {len(self._keys)} keys" if len(getattr(self, "_keys", [])) > 1 else ""),
                                    switchable=True) from e
            if fatal:
                if len(getattr(self, "_keys", [])) > 1:
                    fatal = ProviderError(f"All {len(self._keys)} {self.name} keys failed: "
                                          + " | ".join(self._key_failures), fatal=True)
                raise fatal from e
            if status in (400, 422) and (self._json_mode or self.max_tokens):
                # Server doesn't accept JSON mode or this max_tokens: fall back to plain settings once.
                self._json_mode, self.max_tokens = False, None
                return self._create(messages)
            raise

    def _next_key(self, reason: str) -> bool:
        """Switch to the next backup key. False when there is none left."""
        self._key_failures.append(reason)
        if self._key_index + 1 >= len(self._keys):
            return False
        self._key_index += 1
        print(f"  [{self.name}] {reason.split(': ', 1)[0]} failed; switching to backup key {self._key_index + 1}")
        self.client = self._OpenAI(api_key=self._keys[self._key_index], base_url=self._base_url,
                                   max_retries=2, timeout=180)
        return True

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


class FallbackProvider:
    """Tries real AI providers in order. It moves to the next one only when the current one can't be used at all
    (key refused, no credit, quota used up). It never falls back to canned or template text: if every provider
    fails, the error is raised and the product is marked ERROR."""

    def __init__(self, providers: list, log=print):
        self.providers = providers
        self.index = 0
        self.used: list[str] = []
        self.failures: list[str] = []
        self.log = log

    @property
    def current(self):
        return self.providers[self.index]

    @property
    def name(self) -> str:
        return self.current.name

    @property
    def model(self) -> str:
        return self.current.model

    def describe(self) -> str:
        chain = " -> ".join(f"{p.name}/{p.model}" for p in self.providers)
        return f"{chain} (fallback order)" if len(self.providers) > 1 else chain

    def complete_json(self, system: str, user: str, schema: dict, tool_name: str) -> dict:
        while True:
            try:
                out = self.current.complete_json(system, user, schema, tool_name)
                label = f"{self.name}/{self.model}"
                if label not in self.used:
                    self.used.append(label)
                return out
            except ProviderError as e:
                if not getattr(e, "switchable", e.fatal):
                    raise
                self.failures.append(f"{self.name}: {e}")
                if self.index + 1 >= len(self.providers):
                    if len(self.providers) > 1:
                        raise ProviderError("Every AI provider failed: " + " | ".join(self.failures),
                                            fatal=True) from e
                    raise
                self.index += 1
                self.log(f"  [fallback] {self.failures[-1]}")
                self.log(f"  [fallback] switching to {self.name}/{self.model}")


def _one_provider(name: str, model: str | None = None):
    if name == "mistral":  # Mistral's OpenAI-compatible endpoint
        return OpenAICompatibleProvider(
            model, key=os.getenv("MISTRAL_API_KEY") or "", name="mistral", key_var="MISTRAL_API_KEY",
            base_url=os.getenv("MISTRAL_BASE_URL") or "https://api.mistral.ai/v1",
            default_model=os.getenv("MISTRAL_MODEL") or "mistral-medium-latest",
        )
    return _single_provider(name, model)


def get_provider(name: str | None = None, model: str | None = None, log=print):
    """The main provider, plus any FALLBACK_PROVIDERS from .env that have a key set."""
    primary = _one_provider((name or os.getenv("PROVIDER") or "anthropic").lower().strip(), model)
    chain = [primary]
    for fb in (os.getenv("FALLBACK_PROVIDERS") or "").split(","):
        fb = fb.strip().lower()
        if not fb or fb == primary.name:
            continue
        try:
            chain.append(_one_provider(fb))
        except ProviderError as e:  # e.g. no key set: skip it, but say so
            log(f"  [fallback] {fb} not used: {e}")
    return FallbackProvider(chain, log=log) if len(chain) > 1 else primary


def _single_provider(name: str, model: str | None = None):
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
    if name == "gemini":  # Google Gemini's OpenAI-compatible endpoint
        effort = os.getenv("GEMINI_REASONING_EFFORT", "none").strip()
        return OpenAICompatibleProvider(
            model, key=os.getenv("GEMINI_API_KEY") or "", name="gemini", key_var="GEMINI_API_KEY",
            base_url=os.getenv("GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com/v1beta/openai/",
            default_model=os.getenv("GEMINI_MODEL") or "gemini-3.5-flash",
            backup_keys=[k.strip() for k in (os.getenv("GEMINI_API_KEY_BACKUP") or "").split(",")],
            extra_body={"reasoning_effort": effort} if effort else None,
        )
    raise ProviderError(f"Unknown provider '{name}'. Use anthropic, gemini, mistral, sarvam or openai.")
