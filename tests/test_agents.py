import json
import os

import pytest
from fastapi.testclient import TestClient as _TestClient

from app import llm as llm_mod
from app.agents import applier, reu_scanner
from app.main import create_app
from app.store import Store

def TestClient(app):
    return _TestClient(app, headers={"X-Orbit": "1"})


PROFILE = {"name": "Test", "year": "Freshman", "keywords": ["robot", "machine learning"]}


class FakeLLM(llm_mod.LLM):
    name, model = "fake", "fake-1"

    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def complete(self, system, prompt):
        self.calls.append(prompt)
        return self.reply(prompt) if callable(self.reply) else self.reply


def award(i, title, abstract=""):
    return {"id": str(i), "title": title, "awardeeName": f"Univ {i}", "awardeeCity": "NEW HAVEN",
            "awardeeStateCode": "CT", "abstractText": abstract}


def pages(*page_lists):
    calls = []

    def fetch(offset, exp_after):
        calls.append(offset)
        idx = (offset - 1) // reu_scanner.PAGE
        return page_lists[idx] if idx < len(page_lists) else []

    fetch.calls = calls
    return fetch


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "t.db"))


# --- REU scanner ---------------------------------------------------------

def test_fetch_filters_non_reu_dedupes_and_pages():
    full = [award(i, f"REU Site: Topic {i}") for i in range(reu_scanner.PAGE)]
    last = [award(0, "REU Site: Topic 0"), award(99, "Collaborative Research: not an REU"), award(100, "Collaborative Research: REU SITE: Robots")]
    fetch = pages(full, last)
    sites = reu_scanner.fetch_reu_sites(fetch)
    assert fetch.calls == [1, 1 + reu_scanner.PAGE]  # stops after a short page
    ids = [s["id"] for s in sites]
    assert len(ids) == len(set(ids)) == reu_scanner.PAGE + 1
    assert "nsf-99" not in ids and "nsf-100" in ids
    assert sites[-1]["title"] == "Robots"


def test_opportunity_uses_site_url_from_abstract_else_award_page():
    with_url = reu_scanner.to_opportunity(award(1, "REU Site: X", "Apply at https://reu.example.edu/apply."))
    without = reu_scanner.to_opportunity(award(2, "REU Site: Y"))
    assert with_url["url"] == "https://reu.example.edu/apply"
    assert without["url"].endswith("AWD_ID=2")
    assert with_url["title"] == "X"


def test_run_uses_model_scores_and_reasons(store):
    fetch = pages([award(1, "REU Site: Robot learning"), award(2, "REU Site: Soil chemistry")])
    llm = FakeLLM(json.dumps([{"id": "nsf-1", "score": 91, "reason": "robotics + RL"},
                              {"id": "nsf-2", "score": 12, "reason": "off-topic"}]))
    reu_scanner.run(store, llm, PROFILE, fetch=fetch)
    opps = store.opportunities("reu")
    assert [(o["id"], o["score"], o["reason"]) for o in opps] == [("nsf-1", 91, "robotics + RL"), ("nsf-2", 12, "off-topic")]
    assert store.runs()[0]["status"] == "done"


def test_run_falls_back_to_keywords_when_model_reply_is_garbage(store):
    fetch = pages([award(1, "REU Site: Robot learning"), award(2, "REU Site: Soil chemistry")])
    reu_scanner.run(store, FakeLLM("sorry, no"), PROFILE, fetch=fetch)
    top = store.opportunities("reu")[0]
    assert top["id"] == "nsf-1" and top["score"] > 0
    assert store.runs()[0]["status"] == "done"
    assert any("Model ranking failed" in l["msg"] for l in store.logs())


def test_run_records_failure(store):
    def boom(offset, exp_after):
        raise OSError("network down")

    with pytest.raises(OSError):
        reu_scanner.run(store, FakeLLM("[]"), PROFILE, fetch=boom)
    assert store.runs()[0]["status"] == "failed"


# --- appliers + review ---------------------------------------------------

DRAFT = {"statement": "I build robots.", "short_answers": [], "checklist": ["transcript"], "missing_info": ["GPA"]}


def test_draft_goes_to_review_as_pending(store):
    store.upsert_opportunity({"id": "internship-1", "kind": "internship", "title": "ML Intern", "org": "Acme",
                              "url": "https://acme.example/jobs", "description": "Why Acme?"})
    llm = FakeLLM(json.dumps(DRAFT))
    did = applier.draft(store, llm, PROFILE, "internship-1")
    d = store.draft(did)
    assert d["status"] == "pending" and d["agent"] == "internship-applier"
    assert d["content"] == DRAFT
    assert "Why Acme?" in llm.calls[0]


def test_api_review_flow_and_no_auto_submit(tmp_path):
    s = Store(str(tmp_path / "a.db"))
    client = TestClient(create_app(s, FakeLLM(json.dumps(DRAFT)), profile_loader=lambda: PROFILE))
    oid = client.post("/api/opportunities", json={"kind": "scholarship", "title": "STEM Award", "org": "Fund"}).json()["id"]
    assert client.post(f"/api/opportunities/{oid}/draft").status_code == 200
    pending = client.get("/api/drafts", params={"status": "pending"}).json()
    assert len(pending) == 1 and client.get("/api/state").json()["counts"]["review"] == 1

    edited = {**DRAFT, "statement": "Edited by me."}
    r = client.post(f"/api/drafts/{pending[0]['id']}/decision", json={"status": "approved", "content": edited})
    assert r.json()["status"] == "approved" and r.json()["content"]["statement"] == "Edited by me."
    assert client.post(f"/api/drafts/{pending[0]['id']}/decision", json={"status": "submitted"}).status_code == 400


def test_api_rejects_unknown_kind_and_missing_model(tmp_path):
    client = TestClient(create_app(Store(str(tmp_path / "b.db")), llm_mod.LLM(), profile_loader=lambda: PROFILE))
    assert client.post("/api/opportunities", json={"kind": "job", "title": "x"}).status_code == 400
    oid = client.post("/api/opportunities", json={"kind": "internship", "title": "x"}).json()["id"]
    assert client.post(f"/api/opportunities/{oid}/draft").status_code == 400


# --- model adapter -------------------------------------------------------

def test_provider_selection(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    m = llm_mod.from_env()
    assert (m.name, m.model, m.base_url) == ("openai", "llama3.1", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("LLM_MODEL")
    assert llm_mod.from_env().model == "claude-opus-5-5"
    monkeypatch.setenv("LLM_PROVIDER", "none")
    assert not llm_mod.from_env().enabled


def test_parse_json_tolerates_raw_newlines_in_strings():
    assert llm_mod.parse_json('{"statement": "line one\nline two"}') == {"statement": "line one\nline two"}


def test_rank_accepts_object_wrapped_reply(store):
    llm = FakeLLM(json.dumps({"sites": [{"id": "nsf-1", "score": 77, "reason": "fit"}]}))
    reu_scanner.run(store, llm, PROFILE, fetch=pages([award(1, "REU Site: Robot learning")]))
    assert store.opportunities("reu")[0]["score"] == 77


def test_openai_compat_requests_json_mode():
    m = llm_mod.OpenAICompatLLM("llama3.1", "http://localhost:11434/v1")
    seen = {}

    class Completions:
        def create(self, **kw):
            seen.update(kw)
            msg = type("M", (), {"content": "{}"})
            return type("R", (), {"choices": [type("C", (), {"message": msg})]})

    m.client = type("Cl", (), {"chat": type("Ch", (), {"completions": Completions()})})
    m.complete("s", "p")
    assert seen["response_format"] == {"type": "json_object"}


def test_parse_json_handles_fences():
    assert llm_mod.parse_json('Here:\n```json\n[{"id": "a"}]\n```') == [{"id": "a"}]
    with pytest.raises(llm_mod.LLMError):
        llm_mod.parse_json("no json here")


def test_run_keeps_keyword_results_when_model_errors(store):
    class Broken(FakeLLM):
        def complete(self, system, prompt):
            raise TypeError("Could not resolve authentication method")

    reu_scanner.run(store, Broken(""), PROFILE, fetch=pages([award(1, "REU Site: Robot learning")]))
    assert store.runs()[0]["status"] == "done"
    assert store.opportunities("reu")[0]["score"] > 0


# --- launcher ------------------------------------------------------------

def test_shutdown_calls_launcher_hook_and_is_off_without_it(tmp_path):
    stopped = []
    client = TestClient(create_app(Store(str(tmp_path / "c.db")), FakeLLM("{}"), lambda: PROFILE, on_shutdown=lambda: stopped.append(1)))
    assert client.post("/api/shutdown").status_code == 200 and stopped == [1]
    plain = TestClient(create_app(Store(str(tmp_path / "d.db")), FakeLLM("{}"), lambda: PROFILE))
    assert plain.post("/api/shutdown").status_code == 400


def test_load_settings_skips_comments_and_keeps_existing_env(tmp_path, monkeypatch):
    from app import config

    f = tmp_path / "settings.env"
    f.write_text('# LLM_PROVIDER=anthropic\nLLM_PROVIDER=openai\nLLM_MODEL="llama3.1"\nLLM_BASE_URL=http://x/v1\n')
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "http://mine/v1")
    config.load_settings(f)
    assert (os.environ["LLM_PROVIDER"], os.environ["LLM_MODEL"], os.environ["LLM_BASE_URL"]) == ("openai", "llama3.1", "http://mine/v1")


def test_seed_copies_templates_once(tmp_path):
    from app import config

    config.seed(tmp_path)
    assert (tmp_path / "profile.json").exists() and (tmp_path / "settings.env").exists()
    (tmp_path / "profile.json").write_text("{\"name\": \"me\"}")
    config.seed(tmp_path)
    assert (tmp_path / "profile.json").read_text() == "{\"name\": \"me\"}"


def test_saving_settings_switches_model_and_rejects_bad_input(tmp_path, monkeypatch):
    for k in ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    client = TestClient(create_app(Store(str(tmp_path / "e.db")), llm_mod.LLM(), lambda: PROFILE))
    body = {"settings": "LLM_PROVIDER=openai\nLLM_MODEL=qwen2.5:14b\n", "profile": '{"name": "me"}'}
    r = client.put("/api/settings", json=body)
    assert r.status_code == 200 and r.json()["profile"] == '{"name": "me"}'
    assert client.get("/api/state").json()["model"] == {"provider": "openai", "model": "qwen2.5:14b"}
    assert (tmp_path / "settings.env").read_text() == body["settings"]

    assert client.put("/api/settings", json={**body, "profile": "{broken"}).status_code == 400
    assert client.put("/api/settings", json={**body, "settings": "LLM_PROVIDER=gpt"}).status_code == 400
    assert (tmp_path / "settings.env").read_text() == body["settings"]  # bad saves change nothing

    client.put("/api/settings", json={**body, "settings": "LLM_PROVIDER=none"})
    assert "LLM_MODEL" not in os.environ  # removed keys don't linger


def test_changes_require_app_header_and_profile_must_be_object(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    app = create_app(Store(str(tmp_path / "f.db")), llm_mod.LLM(), lambda: PROFILE, on_shutdown=lambda: None)
    assert _TestClient(app).post("/api/shutdown").status_code == 403  # e.g. a cross-site form post
    client = TestClient(app)
    assert client.put("/api/settings", json={"settings": "", "profile": "[]"}).status_code == 400
    (tmp_path / "profile.json").write_text("[]")
    assert client.get("/api/settings").json()["resume"] == "resume.pdf"
