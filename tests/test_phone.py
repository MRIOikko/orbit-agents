"""Phone access: the Wi-Fi server must refuse everything until the phone proves it has the pairing code."""
import pytest
from fastapi.testclient import TestClient

from app import llm as llm_mod
from app import phone
from app.main import create_app
from app.store import Store

H = {"X-Orbit": "1"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    started = []
    app = create_app(Store(str(tmp_path / "p.db")), llm_mod.LLM(), lambda: {}, start_phone=lambda: started.append(1) or True)
    pc = TestClient(app, headers=H)
    # follow_redirects off so we can see the cookie being set
    ph = TestClient(phone.mark(app), headers=H, follow_redirects=False)
    return pc, ph, started, tmp_path


def turn_on(pc):
    r = pc.put("/api/phone", json={"on": True})
    assert r.status_code == 200
    return r.json()["code"]


def test_off_by_default_and_phone_server_refuses_everything(env):
    pc, ph, started, _ = env
    assert pc.get("/api/phone").json()["on"] is False
    assert ph.get("/api/state").status_code == 401
    assert ph.get("/").status_code == 401
    assert ph.get("/pair", params={"code": ""}).status_code == 403
    assert started == []


def test_pairing_sets_cookie_and_unlocks_the_station(env):
    pc, ph, started, _ = env
    code = turn_on(pc)
    assert started == [1] and len(code) == 11  # XXXXX-XXXXX
    assert ph.get("/pair", params={"code": "WRONGWRONG"}).status_code == 403
    r = ph.get("/pair", params={"code": code.lower()})  # typed in lower case with the dash: still fine
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert "httponly" in r.headers["set-cookie"].lower()
    assert ph.get("/api/state").status_code == 200


def test_phone_cannot_manage_pairing_or_stop_the_pc(env):
    pc, ph, _, _ = env
    ph.get("/pair", params={"code": turn_on(pc)})
    assert ph.get("/api/phone").status_code == 403
    assert ph.put("/api/phone", json={"on": False}).status_code == 403
    assert ph.post("/api/shutdown").status_code == 403


def test_turning_off_or_new_code_locks_out_paired_phones(env):
    pc, ph, _, _ = env
    ph.get("/pair", params={"code": turn_on(pc)})
    pc.put("/api/phone", json={"on": True, "new_code": True})
    assert ph.get("/api/state").status_code == 401
    ph.get("/pair", params={"code": pc.get("/api/phone").json()["code"]})
    assert ph.get("/api/state").status_code == 200
    pc.put("/api/phone", json={"on": False})
    assert ph.get("/api/state").status_code == 401


def test_pc_requests_never_need_the_code(env):
    pc, _, _, _ = env
    turn_on(pc)
    assert pc.get("/api/state").status_code == 200


def test_failed_listen_turns_access_back_off(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    pc = TestClient(create_app(Store(str(tmp_path / "q.db")), llm_mod.LLM(), lambda: {}, start_phone=lambda: False), headers=H)
    assert pc.put("/api/phone", json={"on": True}).status_code == 500
    assert phone.get_code(tmp_path) is None


def test_without_launcher_phone_access_cannot_be_turned_on(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIT_HOME", str(tmp_path))
    pc = TestClient(create_app(Store(str(tmp_path / "r.db")), llm_mod.LLM(), lambda: {}), headers=H)
    assert pc.put("/api/phone", json={"on": True}).status_code == 400
