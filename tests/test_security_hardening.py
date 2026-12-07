from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api import assistant as api_assistant
from api.assistant import get_llm_fetcher
from api.db import init_db
from api.main import app
from api.ratelimit import clear_rate_limits
from simulador import get_presets


@pytest.fixture
def sec_client(tmp_path, monkeypatch):
    db_file = tmp_path / "sec_hardening.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.delenv("SIMULADOR_DB_PATH", raising=False)
    monkeypatch.setenv("AUTH_SECRET", "test-security-hardening-secret")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_secret_not_called")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    init_db(db_file)
    clear_rate_limits()
    try:
        with TestClient(app) as client:
            yield client
    finally:
        clear_rate_limits()
        app.dependency_overrides.clear()


def test_post_report_enforces_free_preview_and_ignores_usar_ia(sec_client: TestClient, monkeypatch):
    llm_calls: list[str] = []

    def fail_if_called(prompt: str) -> str:
        llm_calls.append(prompt)
        return "Texto IA no autorizado"

    monkeypatch.setattr("simulador.report._llamar_groq_opcional", fail_if_called)

    preset_input = get_presets()[0]["input"]
    resp = sec_client.post("/api/report", json={"input": preset_input, "usar_ia": True})
    assert resp.status_code == 200
    body = resp.json()
    assert 1 <= len(body["checklist_tramites"]) <= 3
    assert body["origen_narrativa"] == "determinista"
    assert body["narrativa_ia"] is None
    assert llm_calls == []


def test_assistant_usar_ia_requires_authentication(sec_client: TestClient):
    llm_calls = 0

    def counting_llm(*_args, **_kwargs):
        nonlocal llm_calls
        llm_calls += 1
        return {"choices": [{"message": {"content": "Respuesta enriquecida autenticada."}}]}

    app.dependency_overrides[get_llm_fetcher] = lambda: counting_llm

    prompt = "Casa unifamiliar 120 m2 en Navarra con SATE y aerotermia"
    r_anon = sec_client.post("/api/assistant/message", json={"message": prompt, "usar_ia": True})
    assert r_anon.status_code == 200
    assert llm_calls == 0

    r_reg = sec_client.post(
        "/api/auth/register",
        json={"email": "auth-llm@example.com", "password": "Password123!", "nombre": "Ana"},
    )
    assert r_reg.status_code == 201
    token = r_reg.json()["access_token"]

    r_auth = sec_client.post(
        "/api/assistant/message",
        json={"message": prompt, "usar_ia": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_auth.status_code == 200
    assert llm_calls == 1
    assert r_auth.json()["reply"] == "Respuesta enriquecida autenticada."


def test_security_headers_and_csp_on_root_and_report_html(sec_client: TestClient):
    r_root = sec_client.get("/")
    assert r_root.status_code == 200
    assert r_root.headers.get("x-content-type-options") == "nosniff"
    assert r_root.headers.get("x-frame-options") == "SAMEORIGIN"
    assert r_root.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    csp = r_root.headers.get("content-security-policy", "")
    assert "script-src 'self' https://cdn.jsdelivr.net" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    assert 'integrity="sha384-' in r_root.text
    assert 'crossorigin="anonymous"' in r_root.text


def test_session_locks_cache_is_bounded(monkeypatch):
    with api_assistant._SESSION_LOCKS_GUARD:
        original = api_assistant._SESSION_LOCKS.copy()
        api_assistant._SESSION_LOCKS.clear()

    monkeypatch.setattr(api_assistant, "_MAX_SESSION_LOCKS", 5)
    try:
        for i in range(12):
            api_assistant._get_session_lock(f"sess-{i}")
        with api_assistant._SESSION_LOCKS_GUARD:
            assert len(api_assistant._SESSION_LOCKS) == 5
            assert "sess-0" not in api_assistant._SESSION_LOCKS
            assert "sess-11" in api_assistant._SESSION_LOCKS
    finally:
        with api_assistant._SESSION_LOCKS_GUARD:
            api_assistant._SESSION_LOCKS.clear()
            api_assistant._SESSION_LOCKS.update(original)


def test_rate_limit_blocks_excessive_login_attempts(sec_client: TestClient, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENFORCE_TESTCLIENT", "1")
    for idx in range(20):
        resp = sec_client.post(
            "/api/auth/login",
            json={"email": f"nobody-{idx}@example.com", "password": "wrongpassword"},
        )
        assert resp.status_code == 401

    blocked = sec_client.post(
        "/api/auth/login",
        json={"email": "nobody-over@example.com", "password": "wrongpassword"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
