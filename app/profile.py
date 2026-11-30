"""Your profile: profile.json (facts) + resume (PDF or .txt) used by every agent."""
import json
from pathlib import Path


def load_profile(path: str = "profile.json") -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"{path} not found. Copy profile.example.json to profile.json and fill it in.")
    profile = json.loads(p.read_text(encoding="utf-8"))
    resume = profile.get("resume_path")
    if resume and Path(resume).exists():
        profile["resume_text"] = read_resume(resume)
    return profile


def read_resume(path: str) -> str:
    if path.lower().endswith(".pdf"):
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    return Path(path).read_text(encoding="utf-8")


def profile_text(profile: dict) -> str:
    """Compact profile for prompts (excludes contact details the model doesn't need)."""
    keep = {k: v for k, v in profile.items() if k not in ("resume_path", "resume_text", "email", "phone")}
    text = json.dumps(keep, indent=1)
    if profile.get("resume_text"):
        text += "\n\nRESUME:\n" + profile["resume_text"]
    return text
