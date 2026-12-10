"""Provider-agnostic LLM client with automatic failover (see DECISIONS D2).

- Every provider speaks the OpenAI chat-completions protocol, so one code path serves
  Gemini, Cerebras and Groq. A production move to another vendor or a self-hosted
  model is a config change.
- On a rate limit (429), server error (5xx), timeout or connection error, the next
  provider in LLM_PROVIDER_ORDER is tried. A rate-limited provider is benched for a
  cool-down so the next turn doesn't waste time hitting it again.
- Client errors (400s other than 429) are NOT failed over: they mean our request is
  wrong, and retrying elsewhere would only hide a bug.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

import openai
from dotenv import load_dotenv
from openai import OpenAI

from . import config

load_dotenv(config.ROOT / ".env")

REQUEST_TIMEOUT_S = 10      # a phone call cannot wait longer; fail over instead
RATE_LIMIT_COOLDOWN_S = 60
MAX_RATE_LIMIT_RETRIES = 2      # when every provider is rate-limited: wait and retry
RATE_LIMIT_RETRY_WAIT_S = 3     # 3 s, then 6 s
SERVER_ERROR_COOLDOWN_S = 20
ACCOUNT_ERROR_COOLDOWN_S = 3600   # 401/402/403: key, billing or access problem on that provider


@dataclass
class Provider:
    name: str
    model: str
    client: OpenAI
    benched_until: float = 0.0


@dataclass
class LLMReply:
    message: dict          # assistant message, ready to append to history
    provider: str
    model: str
    latency_s: float
    prompt_tokens: int
    completion_tokens: int
    failovers: list[str]   # providers skipped or failed on this request, with reason


def _providers_from_env(names: list[str] | None = None) -> list[Provider]:
    """Providers in LLM_PROVIDER_ORDER, or exactly `names` (the eval can use providers the live chain doesn't)."""
    order = [n.upper() for n in names] if names else \
        [p.strip().upper() for p in os.getenv("LLM_PROVIDER_ORDER", "gemini,cerebras,groq").split(",") if p.strip()]
    out = []
    for name in order:
        key = os.getenv(f"{name}_API_KEY", "").strip()
        model = os.getenv(f"{name}_MODEL", "").split("#")[0].strip()
        url = os.getenv(f"{name}_BASE_URL", "").strip()
        if key and model and url:
            out.append(Provider(name.lower(), model, OpenAI(api_key=key, base_url=url, timeout=REQUEST_TIMEOUT_S, max_retries=0)))
    return out


def _clean_for(provider: str, messages: list[dict]) -> list[dict]:
    """Gemini needs its `extra_content` (thought signatures) echoed back; other
    providers may reject unknown fields, so strip them there."""
    if provider.startswith("gemini"):   # gemini, gemini2, ... (extra projects)
        return messages
    cleaned = []
    for m in messages:
        m = {k: v for k, v in m.items() if k != "extra_content"}
        if m.get("tool_calls"):
            m["tool_calls"] = [{k: v for k, v in tc.items() if k != "extra_content"} for tc in m["tool_calls"]]
        cleaned.append(m)
    return cleaned


class LLM:
    def __init__(self, providers: list[Provider] | None = None, only: list[str] | None = None):
        """`only` restricts and orders providers by name, e.g. only=["gemini", "groq"]."""
        if providers is None:
            providers = _providers_from_env(only)
        self.providers = providers
        if not self.providers:
            raise RuntimeError("No LLM provider configured: fill keys and models in .env")

    def chat(self, messages: list[dict], tools: list[dict] | None = None, temperature: float = 0.3,
             tool_choice: str = "auto") -> LLMReply:
        """tool_choice="required" forces a tool call (used for the identity phase).
        If EVERY provider failed transiently (rate limit, overload 5xx, timeout), wait briefly
        and retry rather than failing the call: a 3-6 s pause beats a dropped call."""
        failovers: list[str] = []
        for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
            try:
                return self._chat_once(messages, tools, temperature, tool_choice, failovers)
            except AllRateLimited:
                if attempt == MAX_RATE_LIMIT_RETRIES:
                    break
                time.sleep(RATE_LIMIT_RETRY_WAIT_S * (attempt + 1))
        raise RuntimeError("All LLM providers failed: " + "; ".join(failovers))

    def _chat_once(self, messages, tools, temperature, tool_choice, failovers: list[str]) -> LLMReply:
        start_len = len(failovers)
        now = time.time()
        # Benched providers go to the back of the queue instead of being dropped:
        # if everyone is benched, we still try rather than fail the call.
        queue = sorted(self.providers, key=lambda p: p.benched_until > now)
        for p in queue:
            t0 = time.time()
            try:
                kwargs = dict(model=p.model, messages=_clean_for(p.name, messages), temperature=temperature)
                if tools:
                    kwargs.update(tools=tools, tool_choice=tool_choice)
                r = p.client.chat.completions.create(**kwargs)
            except openai.RateLimitError:
                p.benched_until = time.time() + RATE_LIMIT_COOLDOWN_S
                failovers.append(f"{p.name}: rate limited")
                continue
            except (openai.APITimeoutError, openai.APIConnectionError) as e:
                p.benched_until = time.time() + SERVER_ERROR_COOLDOWN_S
                failovers.append(f"{p.name}: {type(e).__name__}")
                continue
            except openai.APIStatusError as e:
                if e.status_code >= 500:
                    p.benched_until = time.time() + SERVER_ERROR_COOLDOWN_S
                    failovers.append(f"{p.name}: HTTP {e.status_code}")
                    continue
                # Exception to "don't fail over on 4xx": some providers (Groq) validate the
                # MODEL's tool call server-side and return 400 when the model got it wrong.
                # That is a model error, not ours, so another provider may succeed.
                if e.status_code in (401, 402, 403):
                    # Account-level problem on THIS provider (observed 10 Dec 02:50: Cerebras began returning
                    # 402 "Payment required" and the call crashed). Our request is fine; another provider can
                    # serve it. Bench the provider for an hour instead of retrying it every turn.
                    p.benched_until = time.time() + ACCOUNT_ERROR_COOLDOWN_S
                    failovers.append(f"{p.name}: HTTP {e.status_code} (account)")
                    continue
                if e.status_code == 413:   # request too large for this provider's limits: another may accept it
                    failovers.append(f"{p.name}: request too large")
                    continue
                if e.status_code == 400 and "tool" in str(e).lower() and ("validation" in str(e).lower() or "tool_use_failed" in str(e)):
                    failovers.append(f"{p.name}: model produced invalid tool call")
                    continue
                raise
            msg = r.choices[0].message.model_dump(exclude_none=True)
            msg.pop("refusal", None)
            msg.pop("audio", None)
            msg.setdefault("content", "")
            u = r.usage
            return LLMReply(msg, p.name, p.model, round(time.time() - t0, 2),
                            getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0,
                            list(failovers))
        # Transient failures only (rate limits, overload 5xx, timeouts): wait and retry. Observed 10 Dec 20:40:
        # Gemini returned 503 "high demand" twice in a row and the call fell to the outage line.
        if all(re.search(r"rate limited|HTTP 5\d\d|Timeout|Connection", f) for f in failovers[start_len:]):
            raise AllRateLimited()
        raise RuntimeError("All LLM providers failed: " + "; ".join(failovers))


class AllRateLimited(Exception):
    pass
