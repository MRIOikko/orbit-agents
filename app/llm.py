"""Swappable model adapter.

Pick a provider with env vars:
  LLM_PROVIDER = anthropic (default) | openai | gemini | groq | openrouter | none
  LLM_MODEL    = model id (default depends on provider)
  LLM_BASE_URL = for "openai": any OpenAI-compatible endpoint
                 (OpenAI, Ollama http://localhost:11434/v1, Gemini, OpenRouter, LM Studio...)
  LLM_API_KEY  = key for "openai" provider (Anthropic uses ANTHROPIC_API_KEY)

gemini/groq/openrouter are free-tier presets: they read GEMINI_API_KEY / GROQ_API_KEY / OPENROUTER_API_KEY.
"none" disables model calls; agents fall back to non-AI behaviour.
"""
import json
import os
import re
import time


class LLMError(RuntimeError):
    pass


class LLM:
    name = "none"
    model = ""

    def complete(self, system: str, prompt: str) -> str:
        raise LLMError("No model configured (LLM_PROVIDER=none)")

    @property
    def enabled(self) -> bool:
        return self.name != "none"


class AnthropicLLM(LLM):
    name = "anthropic"

    def __init__(self, model: str | None = None):
        self.model = model or "claude-opus-5-5"
        self.client = None  # created on first call so the app starts without a key

    def complete(self, system: str, prompt: str) -> str:
        import anthropic

        self.client = self.client or anthropic.Anthropic()
        resp = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        if resp.stop_reason == "refusal":
            raise LLMError("Model declined the request")
        return "".join(b.text for b in resp.content if b.type == "text")


class OpenAICompatLLM(LLM):
    name = "openai"

    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None):
        self.model = model or "gpt-5"
        self.base_url, self.api_key = base_url, api_key or os.getenv("OPENAI_API_KEY") or "not-needed"
        self.client = None

    def complete(self, system: str, prompt: str) -> str:
        from openai import OpenAI

        self.client = self.client or OpenAI(base_url=self.base_url, api_key=self.api_key)
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            response_format={"type": "json_object"},  # every agent wants JSON; stops small models drifting
        )
        return resp.choices[0].message.content or ""


def from_env() -> LLM:
    provider = os.getenv("LLM_PROVIDER", "anthropic").lower()
    model = os.getenv("LLM_MODEL") or None
    if provider == "anthropic":
        primary = AnthropicLLM(model)
    elif provider == "openai":
        primary = OpenAICompatLLM(model, os.getenv("LLM_BASE_URL") or None, os.getenv("LLM_API_KEY") or None)
    elif provider in FREE_DEFAULTS:
        try:
            primary = _build(provider, model or FREE_DEFAULTS[provider])
        except ValueError:  # key missing (hand-edited settings.env): start without a model, don't crash
            return LLM()
    elif provider == "none":
        return LLM()
    else:
        raise ValueError(f"Unknown LLM_PROVIDER: {provider}")
    backups = []
    for spec in fallback_specs(provider):
        try:
            backups.append(for_spec(spec, LLM()))
        except ValueError:
            pass  # e.g. a key that was removed later; skip that backup rather than refuse to start
    return FallbackLLM([primary, *backups]) if backups else primary


def fallback_specs(primary_provider: str) -> list[str]:
    """LLM_FALLBACKS: "off", a comma list of provider:model, or unset = every other free service you saved a key for.
    The unset default only applies when the main model is itself a free cloud service: if you chose Ollama
    (local, private) or a paid model, your data is never sent to a different company unless you list it."""
    raw = os.getenv("LLM_FALLBACKS", "").strip()
    if raw.lower() == "off":
        return []
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    if primary_provider not in FREE_DEFAULTS:
        return []
    return [f"{p}:{m}" for p, m in FREE_DEFAULTS.items() if p != primary_provider and os.getenv(PROVIDERS[p][1])]


# A model that hit its rate limit sits out this long; free tiers usually reset per minute or per day.
REST_SECONDS = 600
_resting: dict[tuple, float] = {}  # shared by every chain, so per-agent chains learn from each other


def _retryable(e: Exception) -> bool:
    code = getattr(e, "status_code", None)
    return code == 429 or (isinstance(code, int) and code >= 500) or any(
        w in type(e).__name__.lower() for w in ("connect", "timeout"))


class FallbackLLM(LLM):
    """Try each model in order. Rate limits, outages and network errors move on to the next model;
    anything else (bad key, refusal) is raised, because switching models would only hide it."""

    def __init__(self, chain: list[LLM], clock=time.monotonic):
        self.chain, self.clock, self.last = chain, clock, ""

    name = property(lambda self: self.chain[0].name)
    model = property(lambda self: self.chain[0].model)

    @staticmethod
    def _key(m: LLM) -> tuple:
        return (m.name, m.model, getattr(m, "base_url", None))

    def complete(self, system: str, prompt: str) -> str:
        now = self.clock()
        awake = [m for m in self.chain if _resting.get(self._key(m), 0) <= now]
        errors = []
        for m in awake or self.chain:  # everything resting: try anyway rather than refuse
            try:
                reply = m.complete(system, prompt)
            except Exception as e:
                if not _retryable(e):
                    raise
                if getattr(e, "status_code", None) == 429:
                    _resting[self._key(m)] = now + REST_SECONDS
                errors.append(f"{m.name}:{m.model} ({explain(e)})")
                continue
            self.last = f"{m.name}:{m.model}"
            return reply
        raise LLMError("Every model failed: " + "; ".join(errors))


# Per-agent models, written "provider:model", e.g. "groq:llama-3.3-70b-versatile". Blank = the default model.
# Groq, Gemini and OpenRouter all have free tiers and speak the OpenAI API.
PROVIDERS = {
    "ollama": ("http://localhost:11434/v1", None),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "openai": (None, "OPENAI_API_KEY"),
}

# Free-tier presets for the main model, with a sensible starting model for each.
# "gemini-flash-latest" is Google's alias that always points at the newest Flash model.
FREE_DEFAULTS = {
    "gemini": "gemini-flash-latest",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "meta-llama/llama-3.3-70b-instruct:free",
}


def check_spec(spec: str) -> tuple[str, str]:
    """"groq:llama-3.3" -> ("groq", "llama-3.3"), or ValueError if it can't be a model."""
    provider, _, model = spec.strip().partition(":")
    provider = provider.lower()
    if not model:
        raise ValueError(f"Model must look like provider:model, got {spec!r}")
    if provider != "claude" and provider not in PROVIDERS:
        raise ValueError(f"Unknown provider {provider!r}. Use claude, {', '.join(PROVIDERS)}")
    return provider, model


def for_spec(spec: str | None, default: LLM) -> LLM:
    """A per-agent model. If it gets rate limited, the agent borrows the default model."""
    if not spec or not spec.strip():
        return default
    own = _build(*check_spec(spec))
    return FallbackLLM([own, default]) if default.enabled else own


def _build(provider: str, model: str) -> LLM:
    if provider == "claude":
        return AnthropicLLM(model)
    base_url, key_name = PROVIDERS[provider]
    key = os.getenv(key_name) if key_name else None
    if key_name and not key:
        raise ValueError(f"{provider} needs an API key. Add it in Settings.")
    m = OpenAICompatLLM(model, base_url, key)
    m.name = provider  # show "gemini:..." rather than "openai:..." in the app
    return m


def explain(e: Exception) -> str:
    """Turn a provider error into one plain sentence. The openai and anthropic SDKs both put the HTTP code on .status_code."""
    code = getattr(e, "status_code", None)
    detail = f"{e} {getattr(e, 'body', '')}"  # Gemini puts the reason in the body, not the message
    if code == 429:
        return "rate limit reached. Free tiers allow a set number of requests per minute and per day; wait a bit or pick another model."
    if code in (401, 403) or (code == 400 and "api key" in detail.lower()):  # Google answers a bad key with 400
        return "the API key was rejected. Check it in Settings."
    if code == 404:
        return "that model name wasn't found. Press Find models to see what your key can use."
    if "connect" in type(e).__name__.lower():
        return "couldn't reach the service. Check your internet connection (or that Ollama is running)."
    return detail.strip()[:300] or type(e).__name__


def parse_json(text: str):
    """Pull the first JSON array/object out of a model reply (tolerates code fences and prose)."""
    m = re.search(r"(\[.*\]|\{.*\})", text, re.S)
    if not m:
        raise LLMError("No JSON in model reply")
    try:
        return json.loads(m.group(1), strict=False)  # allow raw newlines inside strings
    except json.JSONDecodeError as e:
        raise LLMError(f"Bad JSON in model reply: {e}") from e
