"""Where your files live and how settings.env is read.

ORBIT_HOME (set by the desktop app to Documents/Orbit Agents) holds profile.json, resume.pdf,
settings.env and orbit.db. Without it, the current folder is used.
"""
import os
import shutil
import sys
from pathlib import Path

BUNDLE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent))  # templates shipped with the app
PROVIDER_KEYS = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY")  # for per-agent models
SETTINGS_KEYS = ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY", "ANTHROPIC_API_KEY", "LLM_FALLBACKS") + PROVIDER_KEYS


def home() -> Path:
    return Path(os.getenv("ORBIT_HOME") or os.getcwd())


def seed(h: Path):
    """First run: start with no model chosen; the Settings tab walks you through the rest."""
    h.mkdir(parents=True, exist_ok=True)
    if not (h / "settings.env").exists() and (BUNDLE / "settings.env.example").exists():
        shutil.copy(BUNDLE / "settings.env.example", h / "settings.env")


def parse_settings(text: str) -> dict:
    """KEY=VALUE lines; blank lines and # comments ignored."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip('"')
    return out


def load_settings(path: Path, override: bool = False):
    """Apply settings.env to the environment. override=True replaces values (used after you edit them in the app)."""
    values = parse_settings(path.read_text(encoding="utf-8")) if path.exists() else {}
    if override:
        for key in SETTINGS_KEYS:
            if key not in values:
                os.environ.pop(key, None)
    for key, value in values.items():
        if override:
            os.environ[key] = value
        else:
            os.environ.setdefault(key, value)
