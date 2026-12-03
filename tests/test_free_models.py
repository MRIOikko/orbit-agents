"""Free model sign-in (Gemini/Groq/OpenRouter presets) and automatic fallback on rate limits."""
import os

import pytest
from fastapi.testclient import TestClient as _TestClient

from app import llm as llm_mod
from app import setup
from app.main import create_app
from app.store import Store

ENV = ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY", "ANTHROPIC_API_KEY", "LLM_FALLBACKS",
       "GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    llm_mod._resting.clear()


class HTTPErr(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.status_code = code


class Fake(llm_mod.LLM):
    def __init__(self, name, replies):
        self.name, self.model, self.replies, self.calls = name, "m", list(replies), 0

    def complete(self, system, prompt):
        self.calls += 1
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, Exception):
            raise r
        return r


# --- free presets -------------------------------------------------------------------------------

def test_gemini_preset_shares_its_key_with_per_agent_models(tmp_path):
    p = tmp_path / "settings.env"
    setup.write_model_settings(p, "gemini", api_key="AIza-secret")
    text = p.read_text()
    assert "LLM_PROVIDER=gemini" in text and "GEMINI_API_KEY=AIza-secret" in text
    assert "LLM_MODEL=gemini-flash-latest" in text  # sensible default when no model picked
    assert setup.model_settings(p) == {"kind": "gemini", "model": "gemini-flash-latest", "base_url": "", "has_key": True, "fallbacks": ""}
    assert setup.provider_keys_set(p)["GEMINI_API_KEY"]  # the per-agent card sees the same key

    setup.write_model_settings(p, "gemini", model="gemini-2.5-pro")  # blank key keeps the saved one
    assert "GEMINI_API_KEY=AIza-secret" in p.read_text()


def test_free_preset_needs_a_key_and_rejects_newlines(tmp_path):
    p = tmp_path / "settings.env"
    with pytest.raises(ValueError):
        setup.write_model_settings(p, "groq")
    setup.write_model_settings(p, "groq", api_key="gk\n")  # a trailing newline from pasting is fine
    assert p.read_text().count("GROQ_API_KEY=gk\n") == 1
    p.unlink()
    with pytest.raises(ValueError):  # a newline would let a key smuggle extra settings into settings.env
        setup.write_model_settings(p, "groq", api_key="gk\nLLM_PROVIDER=anthropic")
    assert not p.exists()


def test_from_env_builds_free_preset(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    m = llm_mod.from_env()
    assert m.base_url.startswith("https://api.groq.com") and m.api_key == "gk" and m.model == "llama-3.3-70b-versatile"


def test_explain_turns_status_codes_into_advice():
    assert "rate limit" in llm_mod.explain(HTTPErr(429))
    assert "rejected" in llm_mod.explain(HTTPErr(401))
    assert "Find models" in llm_mod.explain(HTTPErr(404))
    bad_google_key = HTTPErr(400)
    bad_google_key.body = [{"error": {"code": 400, "message": "Please pass a valid API key"}}]
    assert "rejected" in llm_mod.explain(bad_google_key)


# --- fallback -----------------------------------------------------------------------------------

def test_fallback_moves_on_after_rate_limit_and_rests_that_model():
    now = [0.0]
    a, b = Fake("a", [HTTPErr(429)]), Fake("b", ["ok"])
    chain = llm_mod.FallbackLLM([a, b], clock=lambda: now[0])
    assert chain.complete("s", "p") == "ok" and chain.last == "b:m"
    assert chain.complete("s", "p") == "ok" and a.calls == 1  # a is resting, not retried
    now[0] = llm_mod.REST_SECONDS + 1
    chain.complete("s", "p")
    assert a.calls == 2  # rest over, a gets another try


def test_fallback_does_not_hide_real_errors():
    bad = Fake("a", [HTTPErr(401)])
    b = Fake("b", ["ok"])
    with pytest.raises(HTTPErr):  # a wrong key is your problem to fix, not something to paper over
        llm_mod.FallbackLLM([bad, b]).complete("s", "p")
    assert b.calls == 0


def test_fallback_reports_every_failure_when_all_are_limited():
    chain = llm_mod.FallbackLLM([Fake("a", [HTTPErr(429)]), Fake("b", [HTTPErr(503)])])
    with pytest.raises(llm_mod.LLMError, match="a:m.*b:m"):
        chain.complete("s", "p")


def test_fallback_tries_resting_models_when_nothing_else_is_left():
    a = Fake("a", [HTTPErr(429), "ok"])
    chain = llm_mod.FallbackLLM([a, Fake("b", [HTTPErr(429)])])
    with pytest.raises(llm_mod.LLMError):
        chain.complete("s", "p")
    assert chain.complete("s", "p") == "ok"  # everything resting: better to try than to refuse


def test_auto_fallbacks_use_other_saved_free_keys(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    m = llm_mod.from_env()
    assert isinstance(m, llm_mod.FallbackLLM)
    assert [x.base_url.split("/")[2] for x in m.chain] == ["generativelanguage.googleapis.com", "api.groq.com"]
    assert (m.name, m.model) == ("gemini", "gemini-flash-latest")  # reports the primary

    monkeypatch.setenv("LLM_FALLBACKS", "off")
    assert not isinstance(llm_mod.from_env(), llm_mod.FallbackLLM)
    monkeypatch.setenv("LLM_FALLBACKS", "ollama:llama3.1")
    assert [x.model for x in llm_mod.from_env().chain] == ["gemini-flash-latest", "llama3.1"]


def test_local_or_paid_main_model_never_auto_falls_back_to_another_company(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")  # Ollama: private, on your PC
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    assert not isinstance(llm_mod.from_env(), llm_mod.FallbackLLM)
    monkeypatch.setenv("LLM_FALLBACKS", "groq:llama-3.3-70b-versatile")  # unless you list it yourself
    assert isinstance(llm_mod.from_env(), llm_mod.FallbackLLM)


def test_free_preset_without_key_starts_with_no_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")  # hand-edited settings.env, key missing
    assert not llm_mod.from_env().enabled


def test_saving_settings_gives_resting_models_a_fresh_try(client):
    c, _ = client
    llm_mod._resting[("x", "y", None)] = 1e18
    c.put("/api/settings/model", json={"kind": "none"})
    assert not llm_mod._resting


def test_per_agent_model_falls_back_to_the_default_model(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    default = Fake("default", ["ok"])
    m = llm_mod.for_spec("groq:llama-3.3-70b-versatile", default)
    assert m.chain[-1] is default


def test_saving_bad_fallbacks_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        setup.write_model_settings(tmp_path / "s.env", "ollama", "llama3.1", fallbacks="nonsense")
    with pytest.raises(ValueError):
        setup.write_model_settings(tmp_path / "s.env", "ollama", "llama3.1", fallbacks="bogus:model")
    setup.write_model_settings(tmp_path / "s.env", "ollama", "llama3.1", fallbacks=" ollama:qwen2.5 , groq:llama ")
    assert "LLM_FALLBACKS=ollama:qwen2.5,groq:llama" in (tmp_path / "s.env").read_text()


# --- API ----------------------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    app = create_app(Store(str(tmp_path / "t.db")), llm_mod.LLM(), lambda: {})
    return _TestClient(app, headers={"X-Orbit": "1"}), app


def test_test_button_reports_which_model_answered(client):
    c, app = client
    assert c.post("/api/settings/test").status_code == 400  # no model yet
    app.state.llm = llm_mod.FallbackLLM([Fake("a", [HTTPErr(429)]), Fake("b", ['{"ok": true}'])])
    r = c.post("/api/settings/test").json()
    assert r["ok"] and r["model"] == "b:m"
    app.state.llm = Fake("a", [HTTPErr(401)])
    assert "rejected" in c.post("/api/settings/test").json()["detail"]


def test_free_models_lists_only_free_openrouter_models(client, monkeypatch):
    c, _ = client
    seen = {}

    def fake(kind, key):
        seen["args"] = (kind, key)
        return ["x"]
    monkeypatch.setattr(setup, "free_models", fake)
    assert c.post("/api/free-models", json={"kind": "openrouter"}).status_code == 400  # no key anywhere
    monkeypatch.setenv("OPENROUTER_API_KEY", "ok")
    assert c.post("/api/free-models", json={"kind": "openrouter"}).json() == ["x"]
    assert seen["args"] == ("openrouter", "ok")
    assert c.post("/api/free-models", json={"kind": "claude", "api_key": "k"}).status_code == 400


def test_free_models_filters_openrouter(monkeypatch):
    import io, json as j

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass
    body = {"data": [{"id": "a/b:free"}, {"id": "a/paid"}]}
    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda req, timeout: Resp(j.dumps(body).encode()))
    assert setup.free_models("openrouter", "k") == ["a/b:free"]
    body["data"] = [{"id": "models/gemini-flash-latest"}]
    assert setup.free_models("gemini", "k") == ["gemini-flash-latest"]
