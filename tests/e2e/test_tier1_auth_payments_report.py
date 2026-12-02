from __future__ import annotations

import json

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from simulador import generate_report, optimize_scenarios, run_simulation
from simulador.models import SimulationInput


def _register_user(client: TestClient, email: str, password: str = "Password123!", nombre: str = "Ana Pérez") -> dict:
    resp = client.post("/api/auth/register", json={"email": email, "password": password, "nombre": nombre})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_complete_chat(client: TestClient, headers: dict[str, str] | None = None) -> str:
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": (
                "Vivienda unifamiliar de 120 m2 en zona climática D, letra F, "
                "régimen rural reto demográfico, quiero SATE, ventanas eficientes y aerotermia."
            ),
            "usar_ia": False,
        },
        headers=headers or {},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["preliminary_estimate"] is not None
    return data["session_id"]


# ---------------------------------------------------------------------------
# F6: User Registration, Login & Access Control (6 tests)
# ---------------------------------------------------------------------------


def test_t1_f6_register_creates_user_token_and_httponly_cookie(client):
    resp = client.post(
        "/api/auth/register",
        json={"email": "ana@example.com", "password": "Password123!", "nombre": "Ana Pérez"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert isinstance(data["user"]["id"], str) and data["user"]["id"]
    assert data["user"]["email"] == "ana@example.com"
    assert data["user"]["nombre"] == "Ana Pérez"
    assert isinstance(data["access_token"], str) and len(data["access_token"]) > 10
    assert data["token_type"] == "bearer"
    assert "password" not in data["user"]
    assert "password_hash" not in data["user"]

    set_cookie = resp.headers.get("set-cookie", "")
    assert "simulador_session=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()


def test_t1_f6_login_returns_token_and_cookie(client):
    reg = _register_user(client, "luis@example.com", "ClaveSegura99!")
    client.cookies.clear()

    resp = client.post("/api/auth/login", json={"email": "luis@example.com", "password": "ClaveSegura99!"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["user"]["id"] == reg["user"]["id"]
    assert data["user"]["email"] == "luis@example.com"
    assert isinstance(data["access_token"], str) and data["access_token"]
    assert data["token_type"] == "bearer"
    assert "simulador_session=" in resp.headers.get("set-cookie", "")


def test_t1_f6_me_accepts_bearer_header_and_cookie_independently(client):
    reg = _register_user(client, "dual@example.com", "Password123!", "Dual Auth")
    token = reg["access_token"]

    # Cookie only (no Authorization header)
    r_cookie = client.get("/api/auth/me")
    assert r_cookie.status_code == 200
    assert r_cookie.json()["email"] == "dual@example.com"
    assert r_cookie.json()["nombre"] == "Dual Auth"

    # Bearer only (separate client without cookies)
    with TestClient(client.app) as bearer_client:
        r_bearer = bearer_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r_bearer.status_code == 200
        assert r_bearer.json()["id"] == reg["user"]["id"]
        assert r_bearer.json()["email"] == "dual@example.com"


def test_t1_f6_logout_revokes_token_and_clears_cookie(client):
    reg = _register_user(client, "logout@example.com", "Password123!")
    token = reg["access_token"]

    r_out = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert r_out.status_code == 200
    assert r_out.json()["ok"] is True

    with TestClient(client.app) as fresh_client:
        r_me = fresh_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r_me.status_code == 401


def test_t1_f6_user_persists_across_app_reload_sqlite(make_client):
    c1 = make_client(None)
    reg = _register_user(c1, "persist@example.com", "PersistPass123!")

    c2 = make_client(None)
    r_login = c2.post("/api/auth/login", json={"email": "persist@example.com", "password": "PersistPass123!"})
    assert r_login.status_code == 200
    assert r_login.json()["user"]["id"] == reg["user"]["id"]
    assert r_login.json()["user"]["email"] == "persist@example.com"


def test_t1_f6_case_insensitive_email_login_and_unique_user_ids(client):
    u1 = _register_user(client, "Carlos.Ruiz@Example.com", "Password123!", "Carlos")
    client.cookies.clear()
    u2 = _register_user(client, "maria@example.com", "Password123!", "María")
    client.cookies.clear()
    assert u1["user"]["id"] != u2["user"]["id"]

    r_login = client.post("/api/auth/login", json={"email": "carlos.ruiz@example.com", "password": "Password123!"})
    assert r_login.status_code == 200
    assert r_login.json()["user"]["id"] == u1["user"]["id"]


# ---------------------------------------------------------------------------
# F7: Stripe Payment Integration — Configurable Price (6 tests)
# ---------------------------------------------------------------------------


def test_t1_f7_payment_config_default_1900_cents(client):
    resp = client.get("/api/payments/config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["price_cents"] == 1900
    assert data["price_eur"] == 19.0
    assert data["currency"] == "eur"
    assert isinstance(data["stripe_configured"], bool)
    assert data["stripe_configured"] is True


def test_t1_f7_checkout_creates_stripe_session_with_configured_amount(client, mock_stripe_server):
    reg = _register_user(client, "buyer@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    resp = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["order_id"]
    assert data["stripe_session_id"].startswith("cs_test_")
    assert data["checkout_url"].startswith("http")
    assert data["amount_cents"] == 1900
    assert data["currency"] == "eur"
    assert data["status"] == "pending"

    assert len(mock_stripe_server.created_sessions) == 1
    created = mock_stripe_server.created_sessions[0]
    assert created["amount_total"] == 1900
    assert created["currency"] == "eur"


def test_t1_f7_confirm_paid_checkout_unlocks_report(client, mock_stripe_server):
    reg = _register_user(client, "confirm@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])

    r_conf = client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )
    assert r_conf.status_code == 200
    conf = r_conf.json()
    assert conf["unlocked"] is True
    assert conf["assistant_session_id"] == sid
    assert conf["order_id"] == chk["order_id"]
    assert conf["status"] == "paid"

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.status_code == 200
    assert r_status.json() == {
        "session_id": sid,
        "unlocked": True,
        "amount_cents": 1900,
        "currency": "eur",
    }


def test_t1_f7_webhook_checkout_session_completed_with_valid_hmac_unlocks(client, sign_webhook):
    reg = _register_user(client, "webhook1@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    event = {
        "id": "evt_test_checkout_completed",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": chk["stripe_session_id"],
                "payment_status": "paid",
                "status": "complete",
                "amount_total": 1900,
                "currency": "eur",
                "metadata": {
                    "order_id": chk["order_id"],
                    "assistant_session_id": sid,
                    "user_id": reg["user"]["id"],
                },
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")
    sig = sign_webhook(raw)

    r_wh = client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": sig},
    )
    assert r_wh.status_code == 200
    assert r_wh.json()["received"] is True
    assert r_wh.json()["unlocked"] is True

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.status_code == 200
    assert r_status.json()["unlocked"] is True


def test_t1_f7_webhook_payment_intent_succeeded_with_metadata_unlocks(client, mock_stripe_server, sign_webhook):
    reg = _register_user(client, "webhook2@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    pi_id = mock_stripe_server.sessions[chk["stripe_session_id"]]["payment_intent"]
    event = {
        "id": "evt_test_pi_succeeded",
        "type": "payment_intent.succeeded",
        "data": {
            "object": {
                "id": pi_id,
                "status": "succeeded",
                "amount_received": 1900,
                "currency": "eur",
                "metadata": {
                    "order_id": chk["order_id"],
                    "assistant_session_id": sid,
                    "user_id": reg["user"]["id"],
                },
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")
    sig = sign_webhook(raw)

    r_wh = client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": sig},
    )
    assert r_wh.status_code == 200
    assert r_wh.json()["received"] is True
    assert r_wh.json()["unlocked"] is True

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.status_code == 200
    assert r_status.json()["unlocked"] is True


def test_t1_f7_custom_report_price_cents_env_override(make_client, mock_stripe_server):
    c = make_client({"REPORT_PRICE_CENTS": "2900", "REPORT_CURRENCY": "eur"})
    cfg = c.get("/api/payments/config")
    assert cfg.status_code == 200
    assert cfg.json()["price_cents"] == 2900
    assert cfg.json()["price_eur"] == 29.0

    reg = _register_user(c, "customprice@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(c, headers=headers)

    chk = c.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert chk.status_code == 200
    assert chk.json()["amount_cents"] == 2900
    assert mock_stripe_server.created_sessions[-1]["amount_total"] == 2900


# ---------------------------------------------------------------------------
# F8: Gated Full Assistant Report Delivery (5 tests)
# ---------------------------------------------------------------------------


def _unlock_session(client: TestClient, mock_stripe_server, email: str) -> tuple[str, dict[str, str]]:
    reg = _register_user(client, email)
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])
    r_conf = client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )
    assert r_conf.status_code == 200
    return sid, headers


def test_t1_f8_full_json_report_unlocked_after_confirm(client, mock_stripe_server):
    sid, headers = _unlock_session(client, mock_stripe_server, "report.json@example.com")

    resp = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["session_id"] == sid
    assert isinstance(data["generated_at"], str) and len(data["generated_at"]) >= 10
    assert "input" in data and data["input"]["superficie_m2"] == 120.0
    assert "simulation" in data and data["simulation"]["inversion_total"] > 0
    assert len(data["simulation"]["flujo_caja"]) >= 6
    assert len(data["simulation"]["desglose_ayudas"]) >= 1
    assert len(data["simulation"]["desglose_partidas"]) >= 1
    assert "optimization" in data and len(data["optimization"]["escenarios"]) == 6
    assert "report" in data
    assert data["report"]["titulo"]
    assert data["report"]["resumen_ejecutivo"]
    assert data["report"]["diagnostico_financiero"]
    assert len(data["report"]["checklist_tramites"]) >= 4


def test_t1_f8_full_html_report_unlocked_after_confirm(client, mock_stripe_server):
    sid, headers = _unlock_session(client, mock_stripe_server, "report.html@example.com")

    resp = client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers)
    assert resp.status_code == 200
    assert resp.headers.get("content-type", "").startswith("text/html")

    soup = BeautifulSoup(resp.text, "html.parser")
    assert soup.find("html") is not None
    text = soup.get_text(" ", strip=True)
    assert "€" in text
    assert "%" in text
    assert any(w in text.lower() for w in ("trámite", "checklist", "subvenc", "flujo", "amortiz"))


def test_t1_f8_unlocked_report_matches_engine_and_optimizer_outputs(client, mock_stripe_server):
    sid, headers = _unlock_session(client, mock_stripe_server, "report.match@example.com")

    data = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).json()
    sim_input = SimulationInput(**data["input"])
    expected_sim = run_simulation(sim_input)
    expected_opt = optimize_scenarios(sim_input)
    expected_rep = generate_report(sim_input, usar_ia=False)

    assert abs(data["simulation"]["inversion_total"] - expected_sim.inversion_total) <= 0.01
    assert abs(data["simulation"]["ayudas_y_fiscales_total"] - expected_sim.ayudas_y_fiscales_total) <= 0.01
    assert abs(data["simulation"]["van_con_ayudas"] - expected_sim.van_con_ayudas) <= 0.01
    assert data["optimization"]["optimo_payback_id"] == expected_opt.optimo_payback_id
    assert data["report"]["resumen_ejecutivo"] == expected_rep.resumen_ejecutivo


def test_t1_f8_session_detail_reflects_unlocked_status_after_payment(client, mock_stripe_server):
    reg = _register_user(client, "status.transition@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    before = client.get(f"/api/assistant/sessions/{sid}", headers=headers)
    assert before.status_code == 200
    assert before.json()["report_unlocked"] is False

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )

    after = client.get(f"/api/assistant/sessions/{sid}", headers=headers)
    assert after.status_code == 200
    assert after.json()["report_unlocked"] is True


def test_t1_f8_unlock_persists_across_relogin_and_db_reload(make_client, mock_stripe_server):
    c1 = make_client(None)
    sid, headers = _unlock_session(c1, mock_stripe_server, "relogin.unlock@example.com")
    r_logout = c1.post("/api/auth/logout", headers=headers)
    assert r_logout.status_code == 200

    c2 = make_client(None)
    r_login = c2.post(
        "/api/auth/login",
        json={"email": "relogin.unlock@example.com", "password": "Password123!"},
    )
    assert r_login.status_code == 200
    new_token = r_login.json()["access_token"]

    r_rep = c2.get(
        f"/api/assistant/sessions/{sid}/report",
        headers={"Authorization": f"Bearer {new_token}"},
    )
    assert r_rep.status_code == 200
    assert r_rep.json()["session_id"] == sid
