"""Orbit Agents: local dashboard + API. Run: uvicorn app.main:create_app --factory"""
import base64
import binascii
import hashlib
import json
import os
import sys
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app import config, setup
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


class ModelChoice(BaseModel):
    kind: str  # claude | openai | ollama | custom | none
    model: str = ""
    base_url: str = ""
    api_key: str = ""  # blank keeps the saved key


class Resume(BaseModel):
    data: str  # base64 PDF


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
            "setup": {"model": model().enabled, "profile": (config.home() / "profile.json").exists()},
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

    def read_profile() -> dict:
        path = config.home() / "profile.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except json.JSONDecodeError:
            data = {}
        return data if isinstance(data, dict) else {}

    def write_profile(data: dict):
        (config.home() / "profile.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    def reload_model():
        config.load_settings(config.home() / "settings.env", override=True)
        app.state.llm = llm_mod.from_env()

    @app.get("/api/settings")
    def get_settings():
        h = config.home()
        return {"model": setup.model_settings(h / "settings.env"), "profile": read_profile(),
                "home": str(h), "resume_found": (h / "resume.pdf").exists(), "active": f"{model().name}:{model().model}"}

    @app.put("/api/settings/model")
    def put_model(choice: ModelChoice):
        try:
            setup.write_model_settings(config.home() / "settings.env", choice.kind, choice.model, choice.base_url, choice.api_key)
        except ValueError as e:
            raise HTTPException(400, str(e))
        reload_model()
        s.log("station", f"Model set to {model().name}:{model().model}")
        return get_settings()

    @app.put("/api/settings/profile")
    def put_profile(profile: dict):
        write_profile({**profile, "resume_path": "resume.pdf"})
        return get_settings()

    @app.get("/api/ollama-models")
    def list_ollama(base_url: str = setup.OLLAMA_URL):
        try:
            return setup.ollama_models(base_url)
        except OSError:
            raise HTTPException(400, "Ollama isn't running. Start it, then try again.")

    @app.post("/api/resume")
    def upload_resume(body: Resume):
        try:
            data = base64.b64decode(body.data, validate=True)
        except binascii.Error:
            raise HTTPException(400, "Upload failed: the file didn't arrive intact.")
        try:
            path = setup.save_resume(config.home(), data)
        except ValueError as e:
            raise HTTPException(400, str(e))
        profile = {**read_profile(), "resume_path": "resume.pdf"}
        analyzed, note = False, "Resume saved."
        if model().enabled:
            try:
                profile = setup.analyze_resume(model(), path, profile)
                analyzed, note = True, "Resume saved and analyzed. Check your profile below."
            except Exception as e:  # keep the upload even if analysis fails
                note = f"Resume saved, but the model couldn't analyze it: {e}"
        else:
            note = "Resume saved. Choose a model to have it analyzed."
        write_profile(profile)
        s.log("station", note)
        return {**get_settings(), "analyzed": analyzed, "note": note}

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

