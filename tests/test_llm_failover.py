"""Provider failover without network: fake OpenAI clients."""
import httpx
import openai

from marico_agent.llm import LLM, Provider


class _Msg:
    def model_dump(self, exclude_none=True):
        return {"role": "assistant", "content": "ok"}


class _Resp:
    choices = [type("C", (), {"message": _Msg()})()]
    usage = type("U", (), {"prompt_tokens": 1, "completion_tokens": 1})()


def _client(status=None):
    def create(**kw):
        if status:
            req = httpx.Request("POST", "https://x/chat/completions")
            raise openai.APIStatusError("Payment required", response=httpx.Response(status, request=req), body=None)
        return _Resp()
    return type("Cl", (), {"chat": type("Ch", (), {"completions": type("Co", (), {"create": staticmethod(create)})()})()})()


def test_payment_required_fails_over_and_benches_provider():
    """Observed 10 Dec 02:50: Cerebras returned 402 and the call crashed."""
    bad, good = Provider("cerebras", "m", _client(402)), Provider("gemini", "m", _client())
    reply = LLM(providers=[bad, good]).chat([{"role": "user", "content": "hi"}])
    assert reply.provider == "gemini" and "402" in reply.failovers[0]
    assert bad.benched_until > 0


def test_overload_503_is_retried_not_dropped(monkeypatch):
    """Observed 10 Dec 20:40: Gemini 503 'high demand' twice, and the call fell to the outage line."""
    import marico_agent.llm as llm_mod
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def create(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            req = httpx.Request("POST", "https://x/chat/completions")
            raise openai.APIStatusError("high demand", response=httpx.Response(503, request=req), body=None)
        return _Resp()
    cl = type("Cl", (), {"chat": type("Ch", (), {"completions": type("Co", (), {"create": staticmethod(create)})()})()})()
    reply = LLM(providers=[Provider("gemini", "m", cl)]).chat([{"role": "user", "content": "hi"}])
    assert reply.provider == "gemini" and calls["n"] == 2


def test_account_error_is_not_retried(monkeypatch):
    import marico_agent.llm as llm_mod
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("no retry wait")))
    try:
        LLM(providers=[Provider("mistral", "m", _client(402))]).chat([{"role": "user", "content": "hi"}])
        assert False, "should raise"
    except RuntimeError as e:
        assert "402" in str(e)
