"""Orbit Agents: local dashboard + API. Run: uvicorn app.main:create_app --factory"""
import hashlib
import json
import os
import sys
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app import config
from app import llm as llm_mod
from app.agents import applier, reu_scanner
from app.profile import load_profile
from app.store import Store

AGENTS = [
    {"id": "reu-scanner", "name": "REU Scanner", "room": "Research", "role": "Finds and ranks NSF REU Sites"},
    {"id": "reu-applier", "name": "REU Applier", "room": "REU Bay", "role": "Drafts REU applications"},
    {"id": "internship-applier", "name": "Internship Applier", "room": "Internships", "role": "Drafts internship applications"},
    {"id": "scholarship-applier", "name": "Scholarship Applier", "room": "Scholarships", "role": "Drafts scholarship applications"},
]


class NewOpportunity(BaseModel):
    kind: str  # internship | scholarship | reu
    title: str
    org: str = ""
    url: str = ""
    deadline: str = ""
    description: str = ""  # paste the posting + essay prompts here


class Settings(BaseModel):
    settings: str  # settings.env text
    profile: str  # profile.json text


class Decision(BaseModel):
    status: str  # approved | rejected
    content: dict | None = None  # your edited draft


def create_app(store: Store | None = None, llm: llm_mod.LLM | None = None, profile_loader=load_profile, on_shutdown=None) -> FastAPI:
    app = FastAPI(title="Orbit Agents")
    app.state.store = store or Store(os.getenv("ORBIT_DB", "orbit.db"))
    app.state.llm = llm or llm_mod.from_env()
    s = app.state.store

    @app.middleware("http")
    async def same_app_only(request: Request, call_next):
        # Changes need a custom header, which other websites can't send without a CORS preflight we never allow.
        if request.method not in ("GET", "HEAD") and request.headers.get("x-orbit") != "1":
            return JSONResponse({"detail": "Missing X-Orbit header"}, status_code=403)
        return await call_next(request)

    def model() -> llm_mod.LLM:
        return app.state.llm  # replaced when you save new settings

    def profile():
        try:
            return profile_loader()
        except FileNotFoundError as e:
            raise HTTPException(400, str(e))

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).parent.parent / "static" / "index.html")

    @app.get("/api/state")
    def state():
        runs = s.runs()
        busy = {r["agent"] for r in runs if r["status"] == "running"}
        return {
            "model": {"provider": model().name, "model": model().model},
            "agents": [{**a, "status": "working" if a["id"] in busy else "idle"} for a in AGENTS],
            "counts": {
                "running": len(busy),
                "review": len(s.drafts("pending")),
                "opportunities": len(s.opportunities()),
            },
        }

    @app.get("/api/runs")
    def runs():
        return s.runs()

    @app.get("/api/opportunities")
    def opportunities(kind: str | None = None):
        return s.opportunities(kind)

    @app.get("/api/drafts")
    def drafts(status: str | None = None):
        return s.drafts(status)

    @app.get("/api/log")
    def log():
        return s.logs()

    @app.post("/api/agents/reu-scanner/run")
    def run_scanner(bg: BackgroundTasks):
        p = profile()
        bg.add_task(reu_scanner.run, s, model(), p)
        return {"started": True}

    @app.post("/api/opportunities")
    def add_opportunity(o: NewOpportunity):
        if o.kind not in applier.APPLIERS:
            raise HTTPException(400, f"kind must be one of {list(applier.APPLIERS)}")
        oid = f"{o.kind}-" + hashlib.sha1(f"{o.title}|{o.org}|{o.url}".encode()).hexdigest()[:10]
        s.upsert_opportunity({**o.model_dump(), "id": oid, "score": None, "reason": "Added by you", "source": "manual"})
        s.log(applier.APPLIERS[o.kind], f"New {o.kind} added: {o.title}")
        return {"id": oid}

    @app.post("/api/opportunities/{oid}/draft")
    def draft(oid: str, bg: BackgroundTasks):
        if not s.opportunity(oid):
            raise HTTPException(404, "No such opportunity")
        if not model().enabled:
            raise HTTPException(400, "Drafting needs a model. Set LLM_PROVIDER.")
        bg.add_task(applier.draft, s, model(), profile(), oid)
        return {"started": True}

    @app.post("/api/drafts/{did}/decision")
    def decide(did: int, d: Decision):
        if not s.draft(did):
            raise HTTPException(404, "No such draft")
        try:
            s.decide_draft(did, d.status, d.content)
        except ValueError as e:
            raise HTTPException(400, str(e))
        s.log("review", f"Draft #{did} {d.status} by you")
        return s.draft(did)

    @app.get("/api/settings")
    def get_settings():
        h = config.home()

        def read(name):
            return (h / name).read_text(encoding="utf-8") if (h / name).exists() else ""

        try:
            data = json.loads(read("profile.json") or "{}")
        except json.JSONDecodeError:
            data = {}
        resume = data.get("resume_path") if isinstance(data, dict) else None
        resume = resume if isinstance(resume, str) and resume else "resume.pdf"
        return {"settings": read("settings.env"), "profile": read("profile.json"), "home": str(h),
                "resume": resume, "resume_found": (h / resume).exists()}

    @app.put("/api/settings")
    def put_settings(body: Settings):
        try:
            data = json.loads(body.profile)
        except json.JSONDecodeError as e:
            raise HTTPException(400, f"Profile is not valid JSON: {e}")
        if not isinstance(data, dict):
            raise HTTPException(400, "Profile must be a JSON object: { ... }")
        provider = config.parse_settings(body.settings).get("LLM_PROVIDER", "anthropic").lower()
        if provider not in ("anthropic", "openai", "none"):
            raise HTTPException(400, f"LLM_PROVIDER must be anthropic, openai or none, not {provider}")
        h = config.home()
        (h / "settings.env").write_text(body.settings, encoding="utf-8")
        (h / "profile.json").write_text(body.profile, encoding="utf-8")
        config.load_settings(h / "settings.env", override=True)
        app.state.llm = llm_mod.from_env()
        s.log("station", f"Settings saved, model is now {model().name}:{model().model}")
        return get_settings()

    @app.post("/api/open-folder")
    def open_folder():
        if sys.platform != "win32":
            raise HTTPException(400, f"Open this folder yourself: {config.home()}")
        os.startfile(config.home())  # noqa: Windows-only
        return {"opened": True}

    @app.post("/api/shutdown")
    def shutdown():
        if not on_shutdown:
            raise HTTPException(400, "Shutdown is only available when started from the launcher")
        s.log("station", "Shut down by you")
        on_shutdown()
        return {"stopping": True}

    return app

