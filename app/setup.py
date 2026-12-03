"""In-app setup: choosing a model, and turning an uploaded resume into a profile."""
import json
import urllib.request
from pathlib import Path

from app import config
from app.llm import FREE_DEFAULTS, LLM, PROVIDERS, check_spec, parse_json
from app.profile import read_resume

OLLAMA_URL = "http://localhost:11434/v1"
FREE = tuple(FREE_DEFAULTS)  # gemini, groq, openrouter: free tiers, one key each
KINDS = FREE + ("claude", "openai", "ollama", "custom", "none")


def key_name(kind: str) -> str:
    """Where a kind's key lives. Free kinds share their key with per-agent models (e.g. GEMINI_API_KEY)."""
    if kind in FREE:
        return PROVIDERS[kind][1]
    return "ANTHROPIC_API_KEY" if kind == "claude" else "LLM_API_KEY"


def model_settings(path: Path) -> dict:
    """settings.env -> what the Settings form shows. API keys are never sent back, only whether one is set."""
    v = config.parse_settings(path.read_text(encoding="utf-8")) if path.exists() else {}
    provider, base = v.get("LLM_PROVIDER", "anthropic").lower(), v.get("LLM_BASE_URL", "")
    if provider == "none":
        kind = "none"
    elif provider in FREE:
        kind = provider
    elif provider == "anthropic":
        kind = "claude"
    elif not base:
        kind = "openai"
    else:
        kind = "ollama" if ":11434" in base else "custom"
    key = v.get(key_name(kind)) if kind != "none" else ""
    return {"kind": kind, "model": v.get("LLM_MODEL", ""), "base_url": base, "has_key": bool(key),
            "fallbacks": v.get("LLM_FALLBACKS", "")}


def write_model_settings(path: Path, kind: str, model: str = "", base_url: str = "", api_key: str = "", fallbacks: str = ""):
    """Form -> settings.env. A blank api_key keeps the saved one. fallbacks: "", "off" or "provider:model, ..."."""
    if kind not in KINDS:
        raise ValueError(f"Unknown model type: {kind}")
    old = config.parse_settings(path.read_text(encoding="utf-8")) if path.exists() else {}
    api_key = api_key.strip()
    if any(c in api_key for c in "\r\n\0") or len(api_key) > 500:
        raise ValueError("That doesn't look like an API key.")
    api_key = api_key or (old.get(key_name(kind), "") if kind != "none" else "")
    if kind in FREE + ("claude", "openai") and not api_key:
        raise ValueError("This model needs an API key.")
    if kind in ("ollama", "custom", "openai") and not model.strip():
        raise ValueError("Pick a model name.")
    if kind == "custom" and not base_url.strip():
        raise ValueError("Enter the service's OpenAI-compatible URL.")
    fallbacks = fallbacks.strip()
    if fallbacks.lower() != "off":
        fallbacks = ",".join(x.strip() for x in fallbacks.split(",") if x.strip())
        for spec in filter(None, fallbacks.split(",")):
            check_spec(spec)  # raises ValueError with a readable message
    lines = {
        "claude": {"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": api_key, "LLM_MODEL": model},
        "openai": {"LLM_PROVIDER": "openai", "LLM_API_KEY": api_key, "LLM_MODEL": model},
        "ollama": {"LLM_PROVIDER": "openai", "LLM_BASE_URL": base_url.strip() or OLLAMA_URL, "LLM_MODEL": model},
        "custom": {"LLM_PROVIDER": "openai", "LLM_BASE_URL": base_url, "LLM_API_KEY": api_key, "LLM_MODEL": model},
        "none": {"LLM_PROVIDER": "none"},
        **{f: {"LLM_PROVIDER": f, key_name(f): api_key, "LLM_MODEL": model or FREE_DEFAULTS[f]} for f in FREE},
    }[kind]
    if kind != "none":
        lines["LLM_FALLBACKS"] = fallbacks
    lines.update({k: old[k] for k in config.PROVIDER_KEYS if old.get(k) and k not in lines})  # keep per-agent keys
    body = "\n".join(f"{k}={v.strip()}" for k, v in lines.items() if v and v.strip())
    path.write_text("# Written by Orbit Agents. Change it in the app's Settings tab.\n" + body + "\n", encoding="utf-8")


def write_provider_keys(path: Path, keys: dict):
    """Save free-tier keys for per-agent models. Blank values keep the saved key."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    old = config.parse_settings(text)
    for k, v in keys.items():
        if k not in config.PROVIDER_KEYS:
            raise ValueError(f"Unknown key {k}")
        if any(c in v for c in "\r\n\0") or len(v) > 500:
            raise ValueError("That doesn't look like an API key.")
        if v.strip():
            old[k] = v.strip()
    kept = [ln for ln in text.splitlines() if ln.strip().startswith("#") or ln.split("=", 1)[0].strip() not in config.PROVIDER_KEYS]
    kept = [ln for ln in kept if ln.strip()]
    kept += [f"{k}={old[k]}" for k in config.PROVIDER_KEYS if old.get(k)]
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")


def provider_keys_set(path: Path) -> dict:
    v = config.parse_settings(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {k: bool(v.get(k)) for k in config.PROVIDER_KEYS}


def ollama_models(base_url: str = OLLAMA_URL) -> list[str]:
    root = base_url.rstrip("/").removesuffix("/v1")
    with urllib.request.urlopen(f"{root}/api/tags", timeout=3) as r:
        return sorted(m["name"] for m in json.load(r).get("models", []))


def free_models(kind: str, api_key: str) -> list[str]:
    """Ask a free provider which models this key can use (OpenAI-style GET /models).
    OpenRouter lists paid models too, so keep only the ones whose id ends in ":free"."""
    base = PROVIDERS[kind][0].rstrip("/")
    req = urllib.request.Request(f"{base}/models", headers={"Authorization": f"Bearer {api_key}",
                                                              "User-Agent": "OrbitAgents"})  # some hosts block Python's default agent
    with urllib.request.urlopen(req, timeout=10) as r:
        ids = [m["id"].removeprefix("models/") for m in json.load(r).get("data", [])]
    if kind == "openrouter":
        ids = [i for i in ids if i.endswith(":free")]
    return sorted(ids)


PROFILE_SYSTEM = (
    "Extract a student profile from this resume for matching them to research programs, internships and "
    "scholarships. Use only what the resume says; use null or [] when it is not stated. Reply with ONLY a JSON object: "
    '{"name": str, "school": str, "year": "Freshman|Sophomore|Junior|Senior|Graduate|null", "graduation": str, '
    '"majors": [str], "gpa": number|null, "interests": [str], '
    '"keywords": [8-15 short lowercase research/skill terms useful for matching, e.g. "machine learning", "robot"]}'
)
PROFILE_FIELDS = ("name", "school", "year", "graduation", "majors", "gpa", "interests", "keywords")


def save_resume(home: Path, data: bytes) -> Path:
    if not data.startswith(b"%PDF"):
        raise ValueError("That file isn't a PDF.")
    path = home / "resume.pdf"
    path.write_bytes(data)
    return path


def analyze_resume(llm: LLM, resume_path: Path, profile: dict) -> dict:
    """Fill the profile from the resume. Fields the resume doesn't cover (like citizenship) are kept."""
    text = read_resume(str(resume_path))
    if not text.strip():
        raise ValueError("Couldn't read any text from that PDF. Is it a scanned image?")
    found = parse_json(llm.complete(PROFILE_SYSTEM, text))
    if not isinstance(found, dict):
        raise ValueError("The model didn't return a profile.")
    merged = dict(profile)
    for k in PROFILE_FIELDS:
        if found.get(k) not in (None, "", []):
            merged[k] = found[k]
    merged["resume_path"] = "resume.pdf"
    return merged
