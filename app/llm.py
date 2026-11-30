"""Swappable model adapter.

Pick a provider with env vars:
  LLM_PROVIDER = anthropic (default) | openai | none
  LLM_MODEL    = model id (default depends on provider)
  LLM_BASE_URL = for "openai": any OpenAI-compatible endpoint
                 (OpenAI, Ollama http://localhost:11434/v1, Gemini, OpenRouter, LM Studio...)
  LLM_API_KEY  = key for "openai" provider (Anthropic uses ANTHROPIC_API_KEY)

"none" disables model calls; agents fall back to non-AI behaviour.
"""
import json
import os
import re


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
        return AnthropicLLM(model)
    if provider == "openai":
        return OpenAICompatLLM(model, os.getenv("LLM_BASE_URL") or None, os.getenv("LLM_API_KEY") or None)
    if provider == "none":
        return LLM()
    raise ValueError(f"Unknown LLM_PROVIDER: {provider}")


# Per-agent models, written "provider:model", e.g. "groq:llama-3.3-70b-versatile". Blank = the default model.
# Groq, Gemini and OpenRouter all have free tiers and speak the OpenAI API.
PROVIDERS = {
    "ollama": ("http://localhost:11434/v1", None),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "openai": (None, "OPENAI_API_KEY"),
}


def for_spec(spec: str | None, default: LLM) -> LLM:
    if not spec or not spec.strip():
        return default
    provider, _, model = spec.strip().partition(":")
    provider = provider.lower()
    if not model:
        raise ValueError(f"Model must look like provider:model, got {spec!r}")
    if provider == "claude":
        return AnthropicLLM(model)
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider {provider!r}. Use claude, {', '.join(PROVIDERS)}")
    base_url, key_name = PROVIDERS[provider]
    key = os.getenv(key_name) if key_name else None
    if key_name and not key:
        raise ValueError(f"{provider} needs an API key. Add it in Settings.")
    return OpenAICompatLLM(model, base_url, key)


def parse_json(text: str):
    """Pull the first JSON array/object out of a model reply (tolerates code fences and prose)."""
    m = re.search(r"(\[.*\]|\{.*\})", text, re.S)
    if not m:
        raise LLMError("No JSON in model reply")
    try:
        return json.loads(m.group(1), strict=False)  # allow raw newlines inside strings
    except json.JSONDecodeError as e:
        raise LLMError(f"Bad JSON in model reply: {e}") from e
