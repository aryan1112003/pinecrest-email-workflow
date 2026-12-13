"""Exercise the real provider code paths with fake API clients (no network, no key)."""
import json

import pytest
from types import SimpleNamespace

from pinecrest_email import providers
from tests.fakes import FakeProvider

FLOW = FakeProvider._flow(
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


# ---------------------------------------------------------------- backup keys

class _Err(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status_code = status


def _provider_with_keys(monkeypatch, outcomes, n_backups=1):
    """outcomes: per key, either an exception to raise or a JSON string to return."""
    from pinecrest_email import providers
    calls = []

    class FakeClient:
        def __init__(self, api_key, **_):
            self.key = api_key
            self.chat = self
            self.completions = self

        def create(self, **kw):
            calls.append(self.key)
            out = outcomes[self.key]
            if isinstance(out, Exception):
                raise out
            msg = type("M", (), {"content": out})()
            return type("R", (), {"choices": [type("C", (), {"message": msg, "finish_reason": "stop"})()]})()

    import openai
    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    p = providers.OpenAICompatibleProvider(
        None, key="k1", base_url="https://x.example/v1", name="gemini",
        backup_keys=[f"k{i}" for i in range(2, 2 + n_backups)])
    return p, calls


def test_backup_key_is_used_when_main_key_has_no_quota(monkeypatch, capsys):
    p, calls = _provider_with_keys(monkeypatch, {"k1": _Err(429, "quota exceeded"), "k2": '{"emails": []}'})
    assert p.complete_json("s", "u", {"type": "object", "properties": {"emails": {}}}, "t") == {"emails": []}
    assert calls == ["k1", "k2"] and "switching to backup key 2" in capsys.readouterr().out


def test_backup_key_is_used_when_main_key_is_rejected(monkeypatch):
    p, calls = _provider_with_keys(monkeypatch, {"k1": _Err(403, "forbidden"), "k2": '{"a": 1}'})
    assert p.complete_json("s", "u", {"type": "object", "properties": {"a": {}}}, "t") == {"a": 1}
    assert calls == ["k1", "k2"]


def test_all_keys_failing_reports_each_one(monkeypatch):
    from pinecrest_email.providers import ProviderError
    p, calls = _provider_with_keys(monkeypatch, {"k1": _Err(429, "quota"), "k2": _Err(403, "free tier not available")})
    with pytest.raises(ProviderError) as ei:
        p.complete_json("s", "u", {"type": "object", "properties": {}}, "t")
    assert ei.value.fatal and "All 2 gemini keys failed" in str(ei.value) and "key 1" in str(ei.value)
    assert calls == ["k1", "k2"]


def test_server_error_does_not_burn_the_backup_key(monkeypatch):
    p, calls = _provider_with_keys(monkeypatch, {"k1": _Err(500, "internal"), "k2": '{"a": 1}'})
    with pytest.raises(_Err):
        p.complete_json("s", "u", {"type": "object", "properties": {}}, "t")
    assert calls == ["k1"]


def test_gemini_provider_reads_keys_and_defaults(monkeypatch):
    from pinecrest_email.providers import get_provider
    monkeypatch.setenv("GEMINI_API_KEY", "main")
    monkeypatch.setenv("GEMINI_API_KEY_BACKUP", "b1, b2")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("FALLBACK_PROVIDERS", raising=False)
    p = get_provider("gemini")
    assert p.name == "gemini" and p._keys == ["main", "b1", "b2"] and p.model == "gemini-3.5-flash"
    assert p.extra_body == {"reasoning_effort": "none"} and "generativelanguage" in str(p.client.base_url)


# ---------------------------------------------------------------- provider fallback chain (real AIs only)

class _Scripted:
    def __init__(self, name, outcome):
        self.name, self.model, self.outcome, self.calls = name, f"{name}-model", outcome, 0

    def complete_json(self, *a, **k):
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def test_fallback_moves_to_next_provider_on_account_problem():
    from pinecrest_email.providers import FallbackProvider, ProviderError
    a = _Scripted("gemini", ProviderError("no credit", fatal=True))
    b = _Scripted("mistral", {"emails": [1]})
    fp = FallbackProvider([a, b], log=lambda *_: None)
    assert fp.complete_json("s", "u", {}, "t") == {"emails": [1]}
    assert fp.name == "mistral" and fp.used == ["mistral/mistral-model"]
    fp.complete_json("s", "u", {}, "t")
    assert a.calls == 1, "should stay on the working provider instead of retrying the broken one"


def test_fallback_on_quota_used_up_on_every_key():
    from pinecrest_email.providers import FallbackProvider, ProviderError
    a = _Scripted("gemini", ProviderError("quota reached on all 2 keys", switchable=True))
    b = _Scripted("sarvam", {"ok": 1})
    assert FallbackProvider([a, b], log=lambda *_: None).complete_json("s", "u", {}, "t") == {"ok": 1}


def test_fallback_does_not_switch_on_temporary_or_content_errors():
    from pinecrest_email.providers import FallbackProvider, ProviderError
    for err in (ProviderError("model returned no structured output"), TimeoutError("slow"), ValueError("bad json")):
        b = _Scripted("mistral", {"ok": 1})
        with pytest.raises(type(err)):
            FallbackProvider([_Scripted("gemini", err), b], log=lambda *_: None).complete_json("s", "u", {}, "t")
        assert b.calls == 0


def test_every_provider_failing_raises_never_canned_text():
    """When all real AIs fail there must be an error, not template/hard-coded copy."""
    from pinecrest_email.providers import FallbackProvider, ProviderError
    chain = [_Scripted(n, ProviderError(f"{n} down", fatal=True)) for n in ("gemini", "mistral", "sarvam")]
    with pytest.raises(ProviderError) as ei:
        FallbackProvider(chain, log=lambda *_: None).complete_json("s", "u", {}, "t")
    assert ei.value.fatal and all(n in str(ei.value) for n in ("gemini down", "mistral down", "sarvam down"))


def test_get_provider_builds_chain_and_skips_providers_without_keys(monkeypatch):
    from pinecrest_email.providers import FallbackProvider, get_provider
    for k, v in {"PROVIDER": "gemini", "GEMINI_API_KEY": "g", "MISTRAL_API_KEY": "m",
                 "FALLBACK_PROVIDERS": "mistral, sarvam, gemini"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    notes = []
    p = get_provider(log=notes.append)
    assert isinstance(p, FallbackProvider) and [x.name for x in p.providers] == ["gemini", "mistral"]
    assert any("sarvam not used" in n for n in notes)
    assert "generativelanguage" in str(p.providers[0].client.base_url) and "mistral" in str(p.providers[1].client.base_url)


def test_no_fallbacks_configured_returns_the_plain_provider(monkeypatch):
    from pinecrest_email.providers import FallbackProvider, get_provider
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.delenv("FALLBACK_PROVIDERS", raising=False)
    assert not isinstance(get_provider("gemini"), FallbackProvider)


def test_shipped_code_has_no_canned_copy_path():
    """Guard: the workflow package must not contain a mock/template writer to fall back to."""
    import pathlib
    src = " ".join(p.read_text(encoding="utf-8") for p in pathlib.Path("pinecrest_email").glob("*.py")).lower()
    assert "class mockprovider" not in src and "mock" not in src


def test_named_provider_without_key_is_refused_not_given_a_dummy_key(monkeypatch):
    from pinecrest_email.providers import ProviderError, get_provider
    monkeypatch.delenv("FALLBACK_PROVIDERS", raising=False)
    for name, var in (("sarvam", "SARVAM_API_KEY"), ("mistral", "MISTRAL_API_KEY"), ("gemini", "GEMINI_API_KEY")):
        monkeypatch.delenv(var, raising=False)
        with pytest.raises(ProviderError, match=var):
            get_provider(name)
