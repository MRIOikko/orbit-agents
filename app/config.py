"""Where your files live and how settings.env is read.

ORBIT_HOME (set by the desktop app to Documents/Orbit Agents) holds profile.json, resume.pdf,
settings.env and orbit.db. Without it, the current folder is used.
"""
import os
import shutil
import sys
from pathlib import Path

BUNDLE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent))  # templates shipped with the app
SETTINGS_KEYS = ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY", "ANTHROPIC_API_KEY")


def home() -> Path:
    return Path(os.getenv("ORBIT_HOME") or os.getcwd())


def seed(h: Path):
    """First run: copy the templates so the app works and you have something to edit."""
    h.mkdir(parents=True, exist_ok=True)
    for src, dst in (("profile.example.json", "profile.json"), ("settings.env.example", "settings.env")):
        if not (h / dst).exists() and (BUNDLE / src).exists():
            shutil.copy(BUNDLE / src, h / dst)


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
