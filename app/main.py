"""Orbit Agents: local dashboard + API. Run: uvicorn app.main:create_app --factory"""
import base64
import binascii
import hashlib
import json
import os
import sys
import urllib.error
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from app import config, phone, setup
from app import llm as llm_mod
from app.agents import applier, custom, finders, reu_scanner
from app.profile import load_profile
from app.store import BudgetError, Store



class NewOpportunity(BaseModel):
    kind: str  # internship | scholarship | reu
    title: str
    org: str = ""
    url: str = ""
    deadline: str = ""
    description: str = ""  # paste the posting + essay prompts here


class NewAgent(BaseModel):
    parent_id: str
    name: str
    role: str = ""
    instructions: str = ""
    model: str = ""  # "provider:model", blank = default
    budget: int = 10  # model calls, taken from the parent's budget


class Task(BaseModel):
    task: str


class ProviderKeys(BaseModel):
    keys: dict[str, str]


class FreeModels(BaseModel):
    kind: str  # gemini | groq | openrouter
    api_key: str = ""  # blank uses the saved key


class ModelChoice(BaseModel):
    kind: str  # gemini | groq | openrouter | claude | openai | ollama | custom | none
    model: str = ""
    base_url: str = ""
    api_key: str = ""  # blank keeps the saved key
    fallbacks: str = ""  # blank = other saved free keys, "off", or "provider:model, ..."


class Resume(BaseModel):
    data: str  # base64 PDF


class PhoneToggle(BaseModel):
    on: bool
    new_code: bool = False  # unpairs every phone


NOT_PAIRED = """<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<body style="background:#070d0b;color:#cfe8dc;font-family:monospace;padding:24px">
<h3>Not paired</h3><p>Open Orbit on your PC, go to Settings &rarr; Phone access, and enter the address and code shown there.</p>"""


class Decision(BaseModel):
    status: str  # approved | rejected
    content: dict | None = None  # your edited draft


def run_quietly(*args):
    """Background agent task. Failures are already recorded on the run and in the log."""
    try:
        custom.run(*args)
    except Exception:
        pass


def create_app(store: Store | None = None, llm: llm_mod.LLM | None = None, profile_loader=load_profile, on_shutdown=None, start_phone=None) -> FastAPI:
    app = FastAPI(title="Orbit Agents")
    app.state.store = store or Store(os.getenv("ORBIT_DB", "orbit.db"))
    app.state.llm = llm or llm_mod.from_env()
    s = app.state.store

    @app.middleware("http")
    async def same_app_only(request: Request, call_next):
        if request.scope.get("orbit_phone"):  # came in over Wi-Fi through the phone server
            denied = phone_gate(request)
            if denied:
                return denied
        # Changes need a custom header, which other websites can't send without a CORS preflight we never allow.
        if request.method not in ("GET", "HEAD") and request.headers.get("x-orbit") != "1":
            return JSONResponse({"detail": "Missing X-Orbit header"}, status_code=403)
        return await call_next(request)

    def phone_gate(request: Request):
        """None lets the request through; otherwise the response that refuses it."""
        home, path = config.home(), request.url.path
        if path == "/pair":
            code = request.query_params.get("code")
            if not phone.matches(home, code):
                return HTMLResponse(NOT_PAIRED, status_code=403)
            r = RedirectResponse("/", status_code=303)
            r.set_cookie(phone.COOKIE, phone.normalize(code), max_age=365 * 86400, httponly=True, samesite="strict")
            return r
        if not phone.matches(home, request.cookies.get(phone.COOKIE)):
            return JSONResponse({"detail": "Not paired"}, 401) if path.startswith("/api/") else HTMLResponse(NOT_PAIRED, 401)
        if path.startswith(phone.PC_ONLY):
            return JSONResponse({"detail": "Only available on the PC"}, 403)
        return None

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
            "agents": [{**a, "status": "working" if a["id"] in busy else "idle"} for a in s.agents()],
            "setup": {"model": model().enabled, "profile": (config.home() / "profile.json").exists()},
            "counts": {
                "running": len(busy),
                "review": len(s.drafts("pending")),
                "opportunities": len(s.opportunities()),
            },
        }

    @app.get("/api/runs")
    def runs(agent: str | None = None):
        return s.runs(agent=agent)

    @app.get("/api/opportunities")
    def opportunities(kind: str | None = None):
        return s.opportunities(kind)

    @app.get("/api/drafts")
    def drafts(status: str | None = None):
        return s.drafts(status)

    @app.get("/api/log")
    def log(agent: str | None = None):
        return s.logs(agent=agent)

    @app.post("/api/agents")
    def spawn_agent(a: NewAgent):
        if a.model:
            try:
                llm_mod.for_spec(a.model, model())
            except ValueError as e:
                raise HTTPException(400, str(e))
        try:
            child = s.spawn(a.parent_id, a.name, a.role, a.instructions, a.model, a.budget)
        except KeyError:
            raise HTTPException(404, "No such parent agent")
        except BudgetError as e:
            raise HTTPException(400, str(e))
        s.log(a.parent_id, f"Spawned subagent {child['name']}")
        return child

    @app.delete("/api/agents/{aid}")
    def delete_agent(aid: str):
        try:
            s.delete_agent(aid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"deleted": aid}

    @app.post("/api/agents/{aid}/run")
    def run_agent(aid: str, bg: BackgroundTasks, t: Task | None = None):
        a = s.agent(aid)
        if not a:
            raise HTTPException(404, "No such agent")
        scanners = {"reu-scanner": reu_scanner.run, "internship-finder": finders.run_internships,
                    "scholarship-finder": finders.run_scholarships}
        if aid in scanners:
            bg.add_task(scanners[aid], s, model(), profile())
            return {"started": True}
        if a["kind"] != "custom":
            raise HTTPException(400, "This agent works from the Outputs tab.")
        if not t or not t.task.strip():
            raise HTTPException(400, "Give the agent a task.")
        bg.add_task(run_quietly, s, model(), aid, t.task)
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
        llm_mod._resting.clear()  # a new key or model deserves a fresh try
        app.state.llm = llm_mod.from_env()

    @app.get("/api/settings")
    def get_settings():
        h = config.home()
        return {"model": setup.model_settings(h / "settings.env"), "profile": read_profile(),
                "home": str(h), "resume_found": (h / "resume.pdf").exists(), "active": f"{model().name}:{model().model}",
                "keys": setup.provider_keys_set(h / "settings.env")}

    @app.put("/api/settings/model")
    def put_model(choice: ModelChoice):
        try:
            setup.write_model_settings(config.home() / "settings.env", choice.kind, choice.model, choice.base_url, choice.api_key,
                                       choice.fallbacks)
        except ValueError as e:
            raise HTTPException(400, str(e))
        reload_model()
        s.log("station", f"Model set to {model().name}:{model().model}")
        return get_settings()

    @app.put("/api/settings/profile")
    def put_profile(profile: dict):
        write_profile({**profile, "resume_path": "resume.pdf"})
        return get_settings()

    @app.put("/api/settings/keys")
    def put_keys(body: ProviderKeys):
        try:
            setup.write_provider_keys(config.home() / "settings.env", body.keys)
        except ValueError as e:
            raise HTTPException(400, str(e))
        reload_model()
        return get_settings()

    @app.post("/api/free-models")
    def list_free_models(body: FreeModels):
        if body.kind not in setup.FREE:
            raise HTTPException(400, f"Unknown free service: {body.kind}")
        key = body.api_key.strip() or os.getenv(setup.key_name(body.kind), "")
        if not key:
            raise HTTPException(400, "Paste your key first.")
        try:
            return setup.free_models(body.kind, key)
        except urllib.error.HTTPError as e:
            raise HTTPException(400, "That key was rejected." if e.code in (400, 401, 403) else f"The service said {e.code}.")
        except OSError:
            raise HTTPException(400, "Couldn't reach the service. Check your internet connection.")

    @app.post("/api/settings/test")
    def test_model():
        """Send a tiny prompt to the saved model so you know it works before running agents."""
        m = model()
        if not m.enabled:
            raise HTTPException(400, "No model chosen yet.")
        try:
            reply = m.complete('Reply with only this JSON: {"ok": true}', "ping")
        except Exception as e:  # noqa: BLE001 - any provider error should become a readable message
            raise HTTPException(400, f"{m.name}:{m.model} failed: {llm_mod.explain(e)}")
        return {"ok": True, "model": getattr(m, "last", "") or f"{m.name}:{m.model}", "reply": reply[:200]}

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

    def phone_status():
        code = phone.get_code(config.home())
        return {"on": bool(code), "code": phone.pretty(code) if code else "", "address": f"{phone.lan_ip()}:{phone.PORT}"}

    @app.get("/api/phone")
    def get_phone():
        return phone_status()

    @app.put("/api/phone")
    def set_phone(t: PhoneToggle):
        home = config.home()
        if not t.on:
            phone.disable(home)
            s.log("station", "Phone access turned off")
            return phone_status()
        if not start_phone:
            raise HTTPException(400, "Phone access is only available when started from the launcher")
        if t.new_code or not phone.get_code(home):
            phone.new_code(home)
        if not start_phone():
            phone.disable(home)
            raise HTTPException(500, f"Couldn't listen on port {phone.PORT}. Is another program using it? Details are in orbit.log.")
        s.log("station", "Phone access turned on" + (" with a new code" if t.new_code else ""))
        return phone_status()

    @app.post("/api/shutdown")
    def shutdown():
        if not on_shutdown:
            raise HTTPException(400, "Shutdown is only available when started from the launcher")
        s.log("station", "Shut down by you")
        on_shutdown()
        return {"stopping": True}

    return app

