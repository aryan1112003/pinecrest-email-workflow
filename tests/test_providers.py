"""Exercise the real provider code paths with fake API clients (no network, no key)."""
import json
from types import SimpleNamespace

from pinecrest_email import providers
from pinecrest_email.providers import MockProvider

FLOW = MockProvider._flow(
    {"name": "Ember Mini Camp Stove", "price_usd": "49.00", "url": "https://pinecrest.example/ember-stove",
     "description": "Canister stove, 3.1 oz, boils 1L in 3.5 min, piezo igniter"}, broken=False)


def test_anthropic_provider_reads_tool_use_block(monkeypatch):
    calls = {}

    def create(**kw):
        calls.update(kw)
        return SimpleNamespace(stop_reason="tool_use", content=[
            SimpleNamespace(type="text", text="thinking..."),
            SimpleNamespace(type="tool_use", input=FLOW),
        ])

    p = providers.AnthropicProvider.__new__(providers.AnthropicProvider)
    p.model = "claude-sonnet-5-5"
    p.client = SimpleNamespace(messages=SimpleNamespace(create=create))
    out = p.complete_json("sys", "user", {"type": "object"}, "submit_email_flow")
    assert out == FLOW
    assert calls["tool_choice"] == {"type": "tool", "name": "submit_email_flow"}
    assert calls["model"] == "claude-sonnet-5-5"


def test_openai_provider_parses_json_even_with_extra_text():
    text = "Sure! Here it is:\n" + json.dumps(FLOW) + "\nHope that helps."
    resp = SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=text))])
    p = providers.OpenAICompatibleProvider.__new__(providers.OpenAICompatibleProvider)
    p.model, p.name, p._json_mode, p.max_tokens = "llama3.1", "openai", True, 8000
    p.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: resp)))
    assert p.complete_json("sys", "user", {"type": "object"}, "x") == FLOW


def test_missing_key_gives_friendly_error(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    try:
        providers.get_provider("anthropic")
    except providers.ProviderError as e:
        assert ".env" in str(e)
    else:
        raise AssertionError("expected ProviderError")


def test_openai_provider_retries_when_model_echoes_schema():
    replies = iter(['{"type": "object", "properties": {}}', json.dumps(FLOW)])
    sent = []

    def create(**kw):
        sent.append(kw["messages"])
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop",
                                                        message=SimpleNamespace(content=next(replies)))])

    p = providers.OpenAICompatibleProvider.__new__(providers.OpenAICompatibleProvider)
    p.model, p.name, p._json_mode, p.max_tokens = "sarvam-105b", "sarvam", True, 8000
    p.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    assert p.complete_json("sys", "user", {"type": "object", "required": ["emails"]}, "x") == FLOW
    assert len(sent) == 2 and "missing the key" in sent[1][-1]["content"]
