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


def test_seed_starts_with_no_model_and_never_overwrites(tmp_path):
    from app import config

    config.seed(tmp_path)
    assert "LLM_PROVIDER=none" in (tmp_path / "settings.env").read_text()
    assert not (tmp_path / "profile.json").exists()  # no fake profile for new users
    (tmp_path / "settings.env").write_text("LLM_PROVIDER=openai")
    config.seed(tmp_path)
    assert (tmp_path / "settings.env").read_text() == "LLM_PROVIDER=openai"


@pytest.fixture
def setup_client(tmp_path, monkeypatch):
    for k in ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    return TestClient(create_app(Store(str(tmp_path / "e.db")), llm_mod.LLM(), lambda: PROFILE))


def test_model_form_round_trip_hides_key_and_keeps_it_when_blank(setup_client, tmp_path):
    r = setup_client.put("/api/settings/model", json={"kind": "claude", "api_key": "sk-ant-secret"})
    assert r.status_code == 200
    assert r.json()["model"] == {"kind": "claude", "model": "", "base_url": "", "has_key": True, "fallbacks": ""}
    assert "sk-ant-secret" not in r.text  # the key never comes back to the page
    assert setup_client.get("/api/state").json()["model"]["provider"] == "anthropic"

    setup_client.put("/api/settings/model", json={"kind": "claude", "model": "claude-sonnet-5-5"})  # blank key
    assert "ANTHROPIC_API_KEY=sk-ant-secret" in (tmp_path / "settings.env").read_text()

    r = setup_client.put("/api/settings/model", json={"kind": "ollama", "model": "llama3.1"})
    assert r.json()["model"]["kind"] == "ollama"
    assert setup_client.get("/api/state").json()["model"] == {"provider": "openai", "model": "llama3.1"}
    assert "LLM_API_KEY" not in os.environ and "ANTHROPIC_API_KEY" not in os.environ  # old keys cleared


@pytest.mark.parametrize("body", [
    {"kind": "gpt"},
    {"kind": "openai", "model": "gpt-5"},  # no key
    {"kind": "ollama"},  # no model
    {"kind": "custom", "model": "m", "api_key": "k"},  # no URL
])
def test_model_form_rejects_incomplete_choices(setup_client, tmp_path, body):
    assert setup_client.put("/api/settings/model", json=body).status_code == 400
    assert not (tmp_path / "settings.env").exists()


def test_resume_upload_rejects_non_pdf(setup_client):
    import base64

    r = setup_client.post("/api/resume", json={"data": base64.b64encode(b"hello").decode()})
    assert r.status_code == 400 and "PDF" in r.json()["detail"]
    assert setup_client.post("/api/resume", json={"data": "%%%"}).status_code == 400


def test_analyze_resume_fills_profile_but_keeps_what_resume_lacks(tmp_path, monkeypatch):
    from app import setup

    monkeypatch.setattr(setup, "read_resume", lambda p: "Jane Doe, Physics, Yale, robotics")
    llm = FakeLLM(json.dumps({"name": "Jane Doe", "school": "Yale", "majors": ["Physics"], "gpa": None,
                              "keywords": ["robot"], "citizenship": "made up"}))
    out = setup.analyze_resume(llm, tmp_path / "resume.pdf", {"citizenship": "US citizen", "gpa": 3.9})
    assert out["name"] == "Jane Doe" and out["keywords"] == ["robot"]
    assert out["citizenship"] == "US citizen"  # never taken from the model
    assert out["gpa"] == 3.9  # null from the model doesn't erase it
    assert out["resume_path"] == "resume.pdf"


def test_resume_upload_saves_and_analyzes(tmp_path, monkeypatch):
    import base64

    from app import setup

    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    monkeypatch.setattr(setup, "read_resume", lambda p: "resume text")
    llm = FakeLLM(json.dumps({"name": "Jane", "keywords": ["ml"]}))
    client = TestClient(create_app(Store(str(tmp_path / "g.db")), llm, lambda: PROFILE))
    r = client.post("/api/resume", json={"data": base64.b64encode(b"%PDF-1.7 fake").decode()})
    assert r.status_code == 200 and r.json()["analyzed"] is True
    assert r.json()["profile"]["name"] == "Jane"
    assert (tmp_path / "resume.pdf").read_bytes() == b"%PDF-1.7 fake"


def test_changes_require_app_header_and_bad_profile_file_is_tolerated(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    app = create_app(Store(str(tmp_path / "f.db")), llm_mod.LLM(), lambda: PROFILE, on_shutdown=lambda: None)
    assert _TestClient(app).post("/api/shutdown").status_code == 403  # e.g. a cross-site form post
    client = TestClient(app)
    (tmp_path / "profile.json").write_text("[]")  # hand-broken profile doesn't break Settings
    assert client.get("/api/settings").json()["profile"] == {}


# --- agent tree ----------------------------------------------------------

from app.agents import custom  # noqa: E402
from app.store import MAX_DEPTH, BudgetError  # noqa: E402


def test_builtins_form_the_first_nodes(store):
    tree = {a["id"]: a["parent_id"] for a in store.agents()}
    assert tree["command"] is None
    assert {k for k, v in tree.items() if v == "command"} == {"reu-scanner", "internship-finder", "scholarship-finder",
                                                              "reu-applier", "internship-applier", "scholarship-applier"}


def test_spawn_takes_budget_from_parent_and_delete_returns_it(store):
    before = store.agent("command")["used"]
    child = store.spawn("command", "Stocks", "watch prices", "", "", 20)
    assert child["depth"] == 1 and child["kind"] == "custom"
    assert store.agent("command")["used"] == before + 20
    store.delete_agent(child["id"])
    assert store.agent("command")["used"] == before
    with pytest.raises(ValueError):
        store.delete_agent("reu-scanner")  # built-ins stay


def test_spawn_enforces_depth_budget_and_child_limits(store):
    a = store.spawn("command", "L1", "", "", "", 40)
    b = store.spawn(a["id"], "L2", "", "", "", 20)
    c = store.spawn(b["id"], "L3", "", "", "", 5)
    assert c["depth"] == MAX_DEPTH
    with pytest.raises(BudgetError):
        store.spawn(c["id"], "L4", "", "", "", 1)  # too deep
    with pytest.raises(BudgetError):
        store.spawn(b["id"], "Greedy", "", "", "", 999)  # more than the parent has
    for i in range(5):
        store.spawn(a["id"], f"k{i}", "", "", "", 1)
    with pytest.raises(BudgetError):
        store.spawn(a["id"], "one too many", "", "", "", 1)


def test_charge_stops_at_budget(store):
    a = store.spawn("command", "Tiny", "", "", "", 2)
    store.charge(a["id"])
    store.charge(a["id"])
    with pytest.raises(BudgetError):
        store.charge(a["id"])


def test_custom_agent_splits_into_subagents_and_combines(store):
    def reply(prompt):
        if "SUBAGENT RESULTS" in prompt:
            return json.dumps({"result": "combined: " + ("A-done" in prompt and "B-done" in prompt and "yes" or "no")})
        if prompt == "big task":
            return json.dumps({"result": "plan", "subtasks": [{"name": "A", "task": "part a"}, {"name": "B", "task": "part b"}]})
        return json.dumps({"result": {"part a": "A-done", "part b": "B-done"}[prompt], "subtasks": []})

    boss = store.spawn("command", "Boss", "", "", "", 30)
    assert custom.run(store, FakeLLM(reply), boss["id"], "big task") == "combined: yes"
    kids = store.children(boss["id"])
    assert sorted(k["name"] for k in kids) == ["A", "B"]
    assert store.agent(boss["id"])["used"] <= 30  # never overspends
    # the tree's total spend stays within the root's budget
    spent = sum(a["used"] for a in store.agents() if a["kind"] == "custom" and a["id"] != boss["id"])
    assert spent <= sum(k["budget"] for k in kids)


def test_custom_agent_cannot_split_at_max_depth(store):
    a = store.spawn("command", "L1", "", "", "", 40)
    b = store.spawn(a["id"], "L2", "", "", "", 20)
    c = store.spawn(b["id"], "L3", "", "", "", 10)
    llm = FakeLLM(json.dumps({"result": "did it", "subtasks": [{"name": "X", "task": "t"}]}))
    assert custom.run(store, llm, c["id"], "anything") == "did it"
    assert store.children(c["id"]) == [] and len(llm.calls) == 1  # answered itself, no split attempt


def test_custom_agent_out_of_budget_fails_cleanly(store):
    a = store.spawn("command", "Broke", "", "", "", 1)
    store.charge(a["id"])
    with pytest.raises(BudgetError):
        custom.run(store, FakeLLM("{}"), a["id"], "task")
    assert store.runs(agent=a["id"])[0]["status"] == "failed"


def test_agent_api_spawn_run_and_errors(tmp_path):
    s = Store(str(tmp_path / "h.db"))
    client = TestClient(create_app(s, FakeLLM(json.dumps({"result": "ok", "subtasks": []})), lambda: PROFILE))
    child = client.post("/api/agents", json={"parent_id": "command", "name": "Scraper", "budget": 5}).json()
    assert client.post(f"/api/agents/{child['id']}/run", json={"task": "find stuff"}).status_code == 200
    assert s.runs(agent=child["id"])[0]["summary"] == "ok"
    assert client.post("/api/agents", json={"parent_id": "nope", "name": "x"}).status_code == 404
    assert client.post("/api/agents", json={"parent_id": "command", "name": "x", "model": "groq:llama"}).status_code == 400  # no key
    assert client.post("/api/agents/reu-applier/run", json={"task": "x"}).status_code == 400
    assert client.delete("/api/agents/command").status_code == 400
    assert any(a["id"] == child["id"] for a in client.get("/api/state").json()["agents"])


def test_for_spec_routes_free_providers(monkeypatch):
    default = llm_mod.LLM()
    assert llm_mod.for_spec("", default) is default
    m = llm_mod.for_spec("ollama:qwen2.5:14b", default)
    assert (m.model, m.base_url) == ("qwen2.5:14b", "http://localhost:11434/v1")
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    g = llm_mod.for_spec("groq:llama-3.3-70b-versatile", default)
    assert g.base_url.startswith("https://api.groq.com") and g.api_key == "gk"
    with pytest.raises(ValueError):
        llm_mod.for_spec("bogus:model", default)


def test_provider_keys_survive_model_changes(tmp_path):
    from app import setup

    p = tmp_path / "settings.env"
    setup.write_model_settings(p, "ollama", "llama3.1")
    setup.write_provider_keys(p, {"GROQ_API_KEY": "gk"})
    setup.write_model_settings(p, "none")
    setup.write_provider_keys(p, {"GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "ok"})  # blank keeps nothing new
    assert setup.provider_keys_set(p) == {"GROQ_API_KEY": True, "GEMINI_API_KEY": False, "OPENROUTER_API_KEY": True, "OPENAI_API_KEY": False}
    assert "LLM_PROVIDER=none" in p.read_text()


def test_scan_button_still_reaches_the_scanner(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(reu_scanner, "run", lambda *a: calls.append(a))
    client = TestClient(create_app(Store(str(tmp_path / "i.db")), FakeLLM("{}"), lambda: PROFILE))
    assert client.post("/api/agents/reu-scanner/run").status_code == 200
    assert len(calls) == 1


def test_delete_removes_subtree_and_refunds_only_once(store):
    before = store.agent("command")["used"]
    child = store.spawn("command", "Biz", "", "", "", 20)
    grandchild = store.spawn(child["id"], "Shop", "", "", "", 5)
    store.delete_agent(child["id"])
    with pytest.raises(ValueError):
        store.delete_agent(child["id"])  # a second click must not refund again
    assert store.agent("command")["used"] == before
    assert store.agent(grandchild["id"]) is None


def test_split_keeps_subagent_work_when_combine_budget_is_taken(store):
    boss = store.spawn("command", "Boss", "", "", "", 10)

    def reply(prompt):
        if prompt == "big task":
            return json.dumps({"result": "plan", "subtasks": [{"name": "A", "task": "part a"}]})
        b = store.agent(boss["id"])  # something else takes the call reserved for combining
        store.spawn(boss["id"], "Thief", "", "", "", b["budget"] - b["used"])
        return json.dumps({"result": "A-done", "subtasks": []})

    result = custom.run(store, FakeLLM(reply), boss["id"], "big task")
    assert "A-done" in result and "Out of budget" in result


def test_provider_keys_reject_extra_lines(tmp_path):
    from app import setup

    p = tmp_path / "settings.env"
    with pytest.raises(ValueError):
        setup.write_provider_keys(p, {"GROQ_API_KEY": "x\nLLM_BASE_URL=http://evil"})
    assert not p.exists()


# --- Internship and scholarship finders -----------------------------------
from datetime import date, datetime  # noqa: E402

from app.agents import finders  # noqa: E402

NOW = datetime(2026, 11, 30).timestamp()


def listing(i, title="Software Engineering Intern", **kw):
    base = {"id": f"x{i}", "title": title, "company_name": f"Co{i}", "active": True, "is_visible": True,
            "locations": ["New York, NY"], "terms": ["Summer 2027"], "degrees": ["Bachelor's"],
            "category": "Software", "sponsorship": "Other", "url": f"https://jobs.example/{i}", "date_posted": NOW}
    return {**base, **kw}


def test_internship_filters_keep_only_open_us_bachelor_roles():
    listings = [
        listing(1),
        listing(2, active=False),
        listing(3, locations=["London, UK"]),
        listing(4, degrees=["PhD"]),
        listing(5, terms=["Summer 2025"]),
        listing(6, locations=["Remote in USA"]),
        listing(7, sponsorship="U.S. Citizenship is Required"),
        listing(8, terms=["N/A"], date_posted=datetime(2026, 1, 1).timestamp()),  # undated and old
        listing(9, locations=["NYC"]),
        listing(10, "Research Scientist Intern - PhD"),
        listing(11, url="javascript:alert(1)"),
        listing(12, sponsorship="Does Not Offer Sponsorship"),
        {"id": "x13", "title": None, "active": True, "locations": None, "terms": None, "date_posted": None},
        {"title": "No id", "active": True},
    ]
    ids = lambda p: {o["id"] for o in finders.find_internships(listings, p, date(2026, 11, 30))}
    assert ids({"citizenship": "US citizen"}) == {"simplify-x1", "simplify-x6", "simplify-x7", "simplify-x9", "simplify-x11", "simplify-x12"}
    intl = ids({"citizenship": "International student"})
    assert "simplify-x7" not in intl and "simplify-x12" not in intl
    resident = ids({"citizenship": "US permanent resident"})
    assert "simplify-x12" in resident and "simplify-x7" not in resident  # no sponsorship needed, but not a citizen
    found = finders.find_internships(listings, {}, date(2026, 11, 30))
    assert next(o for o in found if o["id"] == "simplify-x11")["url"] == ""  # no javascript: links


def test_internships_for_underclassmen_rank_first_by_keywords():
    found = finders.find_internships(
        [listing(1, "Machine Learning Intern"), listing(2, "Google STEP Intern (Freshman/Sophomore)")],
        {"keywords": ["machine learning", "robot", "python", "c++", "statistics", "linear algebra", "deep learning",
                      "bioinformatics", "data", "proof"]}, date(2026, 11, 30))  # a typical 10-keyword profile
    assert found[0]["id"] == "simplify-x2" and "underclassmen" in found[0]["reason"]


def test_internship_run_ranks_saves_and_drops_closed_listings(store):
    store.upsert_opportunity({"id": "simplify-old", "kind": "internship", "title": "Closed", "source": "simplify"})
    store.upsert_opportunity({"id": "simplify-drafted", "kind": "internship", "title": "Drafted", "source": "simplify"})
    store.add_draft("internship-applier", "simplify-drafted", {"statement": "x"})
    store.upsert_opportunity({"id": "manual-1", "kind": "internship", "title": "Pasted by you", "source": "manual"})
    llm = FakeLLM(json.dumps({"items": [{"id": "simplify-x1", "score": 91, "reason": "Fits your ML interest"}]}))
    finders.run_internships(store, llm, {"citizenship": "US citizen"}, fetch=lambda: [listing(1), listing(2)], min_feed=0)
    saved = {o["id"]: o for o in store.opportunities("internship")}
    assert saved["simplify-x1"]["score"] == 91 and saved["simplify-x1"]["reason"] == "Fits your ML interest"
    assert "simplify-x2" in saved and "simplify-old" not in saved
    assert {"simplify-drafted", "manual-1"} <= set(saved)  # your drafts and pasted postings stay
    finders.run_internships(store, llm, {}, fetch=lambda: [])  # a broken download prunes nothing
    assert "simplify-x2" in {o["id"] for o in store.opportunities("internship")}


def test_internship_run_keeps_keyword_scores_when_model_fails(store):
    class Broken(FakeLLM):
        def complete(self, system, prompt):
            raise RuntimeError("no key")
    finders.run_internships(store, Broken("{}"), {}, fetch=lambda: [listing(1)])
    assert store.opportunity("simplify-x1")["reason"].startswith("Keyword match only")
    assert store.runs(agent="internship-finder")[0]["status"] == "done"


def test_scholarship_list_is_well_formed_and_school_awards_only_show_at_that_school():
    entries = finders.load_scholarships()
    assert len(entries) >= 15 and len({e["id"] for e in entries}) == len(entries)
    for e in entries:
        assert e["url"].startswith("https://") and e["name"] and e["who"] and e["sponsor"]
    at_scsu = {o["id"] for o in finders.find_scholarships(entries, {"school": "Southern Connecticut State University"})}
    elsewhere = {o["id"] for o in finders.find_scholarships(entries, {"school": "Ohio State University"})}
    assert "sch-scsu-foundation" in at_scsu and "sch-scsu-foundation" not in elsewhere
    assert "sch-goldwater" in at_scsu and "sch-goldwater" in elsewhere


def test_switching_school_removes_the_old_schools_awards(store):
    finders.run_scholarships(store, llm_mod.LLM(), {"school": "Southern Connecticut State University"})
    assert store.opportunity("sch-scsu-foundation")
    finders.run_scholarships(store, llm_mod.LLM(), {"school": "Ohio State University"})
    assert store.opportunity("sch-scsu-foundation") is None and store.opportunity("sch-goldwater")


def test_scholarship_run_uses_model_ranking(store):
    entries = [{"id": "a", "name": "A Award", "sponsor": "S", "url": "https://a.example", "who": "math majors", "what": "money"},
               {"id": "b", "name": "B Award", "sponsor": "S", "url": "https://b.example", "who": "nursing", "what": "money"}]
    llm = FakeLLM(json.dumps({"items": [{"id": "sch-b", "score": 5, "reason": "Not your major"},
                                        {"id": "sch-a", "score": 80, "reason": "You're a math major"}]}))
    finders.run_scholarships(store, llm, {"majors": ["Mathematics"]}, entries=entries)
    ranked = store.opportunities("scholarship")
    assert [o["id"] for o in ranked] == ["sch-a", "sch-b"] and ranked[0]["reason"] == "You're a math major"


@pytest.mark.parametrize("aid,fn", [("internship-finder", "run_internships"), ("scholarship-finder", "run_scholarships")])
def test_find_buttons_reach_the_finders(tmp_path, monkeypatch, aid, fn):
    calls = []
    monkeypatch.setattr(finders, fn, lambda *a: calls.append(a))
    client = TestClient(create_app(Store(str(tmp_path / "f.db")), FakeLLM("{}"), lambda: PROFILE))
    assert client.post(f"/api/agents/{aid}/run").status_code == 200
    assert len(calls) == 1
