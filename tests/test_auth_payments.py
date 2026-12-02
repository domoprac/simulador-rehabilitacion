from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import sqlite3
import time
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from api.config import get_settings, reload_settings
from api.db import (
    add_assistant_message,
    bind_assistant_session_user,
    create_assistant_session,
    get_assistant_session,
    init_db,
    is_report_unlocked,
    list_assistant_messages,
    update_assistant_session,
)
from api.main import app
from api.payments import get_stripe_client


def _sign_stripe_webhook(payload_bytes: bytes, secret: str, timestamp: int | None = None) -> str:
    ts = int(time.time()) if timestamp is None else timestamp
    signed_payload = f"{ts}.".encode("utf-8") + payload_bytes
    sig = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "nested" / "simulador_test.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.delenv("SIMULADOR_DB_PATH", raising=False)
    monkeypatch.setenv("AUTH_SECRET", "test-auth-secret-m1-key")
    monkeypatch.setenv("SESSION_TTL_HOURS", "24")
    monkeypatch.setenv("REPORT_PRICE_CENTS", "1900")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_mock_secret")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:8000")
    init_db(db_file)
    try:
        yield db_file
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def client(isolated_env):
    with TestClient(app) as test_client:
        yield test_client


def _register_user(client: TestClient, email: str, password: str = "Segura1234!", nombre: str = "Ana") -> dict:
    resp = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "nombre": nombre},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_config_defaults_and_env_override(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.delenv("SIMULADOR_DB_PATH", raising=False)
    monkeypatch.delenv("REPORT_PRICE_CENTS", raising=False)
    monkeypatch.delenv("REPORT_CURRENCY", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)

    defaults = get_settings()
    assert defaults.report_price_cents == 1900
    assert defaults.report_currency == "eur"
    assert defaults.stripe_api_base == "https://api.stripe.com"
    assert defaults.database_path.name == "simulador.db"
    assert defaults.stripe_configured is False

    custom_db = tmp_path / "custom.db"
    monkeypatch.setenv("SIMULADOR_DB_PATH", str(custom_db))
    monkeypatch.setenv("REPORT_PRICE_CENTS", "2450")
    monkeypatch.setenv("REPORT_CURRENCY", "EUR")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_abc")

    updated = reload_settings()
    assert updated.database_path == custom_db
    assert updated.report_price_cents == 2450
    assert updated.report_currency == "eur"
    assert updated.stripe_configured is True


def test_db_schema_and_assistant_repository_roundtrip(isolated_env):
    with sqlite3.connect(isolated_env) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    expected_tables = {
        "users",
        "auth_sessions",
        "assistant_sessions",
        "assistant_messages",
        "payment_orders",
        "unlocked_reports",
    }
    assert expected_tables.issubset(tables)

    sess = create_assistant_session(
        session_id="sess-m2-ready",
        title="Consulta piso",
        params={"superficie_m2": 90, "zona_climatica": "C"},
        last_intent="consulta_datos",
    )
    assert sess["id"] == "sess-m2-ready"
    assert sess["user_id"] is None
    assert sess["params"]["superficie_m2"] == 90

    updated = update_assistant_session(
        "sess-m2-ready",
        catastro={"referencia": "9872023VH5797S0001WX", "superficie_m2": 92.0},
        last_estimate={"inversion_total": 14345.28},
        last_intent="estimacion_preliminar",
    )
    assert updated is not None
    assert updated["catastro"]["superficie_m2"] == 92.0
    assert updated["last_estimate"]["inversion_total"] == 14345.28
    assert updated["last_intent"] == "estimacion_preliminar"

    msg1 = add_assistant_message("sess-m2-ready", "user", "Tengo un piso de 90 m2", {"turn": 1})
    msg2 = add_assistant_message("sess-m2-ready", "assistant", "¿En qué provincia está?", {"turn": 1})
    assert msg1["metadata"]["turn"] == 1
    assert msg2["role"] == "assistant"

    history = list_assistant_messages("sess-m2-ready")
    assert len(history) == 2
    assert [m["role"] for m in history] == ["user", "assistant"]


def test_db_reload_preserves_sentinels_and_prebound_update_assistant_session(isolated_env):
    import api.db as db_mod

    pre_lock = db_mod._DB_LOCK
    pre_paths = db_mod._INITIALIZED_PATHS
    pre_unset = db_mod._UNSET
    pre_bound_update = update_assistant_session

    importlib.reload(db_mod)

    assert db_mod._DB_LOCK is pre_lock
    assert db_mod._INITIALIZED_PATHS is pre_paths
    assert db_mod._UNSET is pre_unset

    create_assistant_session(
        session_id="sess-reload-1",
        title="Inicial",
        params={"superficie_m2": 95},
        last_intent="consulta_datos",
    )
    updated = pre_bound_update("sess-reload-1", last_intent="estimacion_preliminar")
    assert updated is not None
    assert updated["title"] == "Inicial"
    assert updated["params"] == {"superficie_m2": 95}
    assert updated["last_intent"] == "estimacion_preliminar"


def test_auth_validation_register_login_me_and_logout(client: TestClient):
    # Invalid email and short password -> 422
    bad_email = client.post("/api/auth/register", json={"email": "no-es-email", "password": "Password123!"})
    assert bad_email.status_code == 422

    short_pwd = client.post("/api/auth/register", json={"email": "a@example.com", "password": "123"})
    assert short_pwd.status_code == 422

    # Unauthenticated /me -> 401
    assert client.get("/api/auth/me").status_code == 401

    # Register -> 201 + cookie + bearer
    reg_resp = client.post(
        "/api/auth/register",
        json={"email": "  Propietario@Example.COM ", "password": "MiPasswordSegura1", "nombre": "Carlos"},
    )
    assert reg_resp.status_code == 201
    reg_data = reg_resp.json()
    assert reg_data["user"]["email"] == "propietario@example.com"
    assert reg_data["user"]["nombre"] == "Carlos"
    assert reg_data["token_type"] == "bearer"
    token = reg_data["access_token"]
    assert "simulador_session=" in reg_resp.headers.get("set-cookie", "")
    assert "HttpOnly" in reg_resp.headers.get("set-cookie", "")

    # Duplicate email -> 409
    dup_resp = client.post(
        "/api/auth/register",
        json={"email": "propietario@example.com", "password": "MiPasswordSegura1"},
    )
    assert dup_resp.status_code == 409

    # /me works via cookie (client already holds cookie)
    me_cookie = client.get("/api/auth/me")
    assert me_cookie.status_code == 200
    assert me_cookie.json()["email"] == "propietario@example.com"

    # /me works via Bearer on a fresh client without cookies
    with TestClient(app) as bearer_client:
        me_bearer = bearer_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me_bearer.status_code == 200
        assert me_bearer.json()["id"] == reg_data["user"]["id"]

        # Logout with Bearer token revokes session
        logout_resp = bearer_client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
        assert logout_resp.status_code == 200
        assert logout_resp.json() == {"ok": True}

        # Revoked token fails /me
        assert bearer_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401

    # Wrong password -> 401
    bad_login = client.post(
        "/api/auth/login",
        json={"email": "propietario@example.com", "password": "Incorrecta"},
    )
    assert bad_login.status_code == 401

    # Valid login -> 200
    ok_login = client.post(
        "/api/auth/login",
        json={"email": "propietario@example.com", "password": "MiPasswordSegura1"},
    )
    assert ok_login.status_code == 200
    assert ok_login.json()["user"]["email"] == "propietario@example.com"


def test_payments_config_and_fail_closed_when_stripe_unconfigured(client: TestClient, monkeypatch):
    cfg = client.get("/api/payments/config")
    assert cfg.status_code == 200
    assert cfg.json() == {
        "price_cents": 1900,
        "price_eur": 19.0,
        "currency": "eur",
        "stripe_configured": True,
    }

    monkeypatch.setenv("REPORT_PRICE_CENTS", "2900")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "")

    cfg_updated = client.get("/api/payments/config").json()
    assert cfg_updated["price_cents"] == 2900
    assert cfg_updated["price_eur"] == 29.0
    assert cfg_updated["stripe_configured"] is False

    reg = _register_user(client, "failclosed@example.com")
    create_assistant_session(session_id="sess-unconfigured")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}

    checkout = client.post("/api/payments/checkout", json={"session_id": "sess-unconfigured"}, headers=headers)
    assert checkout.status_code == 503

    webhook = client.post("/api/payments/webhook", content=b"{}")
    assert webhook.status_code == 503


def test_checkout_confirm_access_control_and_configurable_price(client: TestClient, monkeypatch):
    monkeypatch.setenv("REPORT_PRICE_CENTS", "2400")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")

    captured_requests: list[dict] = []
    stripe_session_state = {"payment_status": "unpaid", "status": "open", "payment_intent": "pi_mock_1"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/checkout/sessions":
            form = parse_qs(request.content.decode("utf-8"))
            captured_requests.append({"auth": request.headers.get("Authorization"), "form": form})
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_mock_001",
                    "url": "https://checkout.stripe.test/c/pay/cs_test_mock_001",
                    "payment_intent": "pi_mock_1",
                },
            )
        if request.method == "GET" and request.url.path == "/v1/checkout/sessions/cs_test_mock_001":
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_mock_001",
                    "payment_status": stripe_session_state["payment_status"],
                    "status": stripe_session_state["status"],
                    "payment_intent": stripe_session_state["payment_intent"],
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    def override_stripe():
        with httpx.Client(base_url="https://api.stripe.test", transport=httpx.MockTransport(handler)) as mock_client:
            yield mock_client

    app.dependency_overrides[get_stripe_client] = override_stripe

    # Unauthenticated checkout/confirm/status -> 401
    assert client.post("/api/payments/checkout", json={"session_id": "missing"}).status_code == 401
    assert client.post("/api/payments/confirm", json={"order_id": "missing"}).status_code == 401
    assert client.get("/api/payments/status/missing").status_code == 401

    user_a = _register_user(client, "usera@example.com")
    user_b = _register_user(client, "userb@example.com")
    headers_a = {"Authorization": f"Bearer {user_a['access_token']}"}
    headers_b = {"Authorization": f"Bearer {user_b['access_token']}"}

    # Missing session -> 404
    assert client.post("/api/payments/checkout", json={"session_id": "no-existe"}, headers=headers_a).status_code == 404

    # Create anonymous session -> user A claims it at checkout
    create_assistant_session(session_id="sess-claim-1", user_id=None)
    checkout_resp = client.post(
        "/api/payments/checkout",
        json={"session_id": "sess-claim-1"},
        headers=headers_a,
    )
    assert checkout_resp.status_code == 200
    checkout_data = checkout_resp.json()
    assert checkout_data["stripe_session_id"] == "cs_test_mock_001"
    assert checkout_data["amount_cents"] == 2400
    assert checkout_data["currency"] == "eur"
    assert checkout_data["status"] == "pending"

    # Verify Stripe request used configurable REPORT_PRICE_CENTS and metadata
    assert len(captured_requests) == 1
    assert captured_requests[0]["auth"] == "Bearer sk_test_mock_key"
    form = captured_requests[0]["form"]
    assert form["line_items[0][price_data][unit_amount]"] == ["2400"]
    assert form["line_items[0][price_data][currency]"] == ["eur"]
    assert form["metadata[assistant_session_id]"] == ["sess-claim-1"]
    assert form["metadata[user_id]"] == [user_a["user"]["id"]]
    assert get_assistant_session("sess-claim-1")["user_id"] == user_a["user"]["id"]

    # User B cannot access session or confirm User A's order -> 403
    assert client.post("/api/payments/checkout", json={"session_id": "sess-claim-1"}, headers=headers_b).status_code == 403
    assert client.get("/api/payments/status/sess-claim-1", headers=headers_b).status_code == 403
    assert (
        client.post(
            "/api/payments/confirm",
            json={"order_id": checkout_data["order_id"]},
            headers=headers_b,
        ).status_code
        == 403
    )

    # Status before payment -> unlocked=False
    st_before = client.get("/api/payments/status/sess-claim-1", headers=headers_a)
    assert st_before.status_code == 200
    assert st_before.json()["unlocked"] is False
    assert st_before.json()["amount_cents"] == 2400

    # Confirm while Stripe reports unpaid -> 402
    confirm_unpaid = client.post(
        "/api/payments/confirm",
        json={"order_id": checkout_data["order_id"]},
        headers=headers_a,
    )
    assert confirm_unpaid.status_code == 402
    assert not is_report_unlocked(user_a["user"]["id"], "sess-claim-1")

    # Stripe completes payment -> confirm returns 200 & unlocks
    stripe_session_state["payment_status"] = "paid"
    stripe_session_state["status"] = "complete"
    confirm_paid = client.post(
        "/api/payments/confirm",
        json={"stripe_session_id": "cs_test_mock_001"},
        headers=headers_a,
    )
    assert confirm_paid.status_code == 200
    assert confirm_paid.json() == {
        "unlocked": True,
        "assistant_session_id": "sess-claim-1",
        "order_id": checkout_data["order_id"],
        "status": "paid",
    }
    assert is_report_unlocked(user_a["user"]["id"], "sess-claim-1")

    # Idempotent re-confirm -> 200
    assert (
        client.post(
            "/api/payments/confirm",
            json={"order_id": checkout_data["order_id"]},
            headers=headers_a,
        ).status_code
        == 200
    )

    # Re-checkout after unlock -> 409
    assert (
        client.post(
            "/api/payments/checkout",
            json={"session_id": "sess-claim-1"},
            headers=headers_a,
        ).status_code
        == 409
    )

    st_after = client.get("/api/payments/status/sess-claim-1", headers=headers_a)
    assert st_after.status_code == 200
    assert st_after.json()["unlocked"] is True


def test_stripe_webhook_hmac_verification_and_unlock(client: TestClient, isolated_env):
    user = _register_user(client, "webhook@example.com")
    create_assistant_session(session_id="sess-wh-1", user_id=user["user"]["id"])

    from api.db import create_payment_order

    create_payment_order(
        order_id="ord-wh-1",
        user_id=user["user"]["id"],
        assistant_session_id="sess-wh-1",
        amount_cents=1900,
        currency="eur",
        stripe_session_id="cs_wh_1",
        checkout_url="https://checkout.stripe.test/c/pay/cs_wh_1",
    )

    event_payload = json.dumps(
        {
            "id": "evt_test_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_wh_1",
                    "client_reference_id": "ord-wh-1",
                    "payment_status": "paid",
                    "payment_intent": "pi_wh_1",
                    "metadata": {
                        "order_id": "ord-wh-1",
                        "assistant_session_id": "sess-wh-1",
                        "user_id": user["user"]["id"],
                    },
                }
            },
        }
    ).encode("utf-8")

    # Missing signature -> 400
    assert client.post("/api/payments/webhook", content=event_payload).status_code == 400

    # Invalid HMAC signature -> 400
    bad_sig = _sign_stripe_webhook(event_payload, "wrong_secret")
    assert (
        client.post(
            "/api/payments/webhook",
            content=event_payload,
            headers={"Stripe-Signature": bad_sig},
        ).status_code
        == 400
    )

    # Expired timestamp -> 400
    expired_sig = _sign_stripe_webhook(
        event_payload,
        "whsec_test_mock_secret",
        timestamp=int(time.time()) - 900,
    )
    assert (
        client.post(
            "/api/payments/webhook",
            content=event_payload,
            headers={"Stripe-Signature": expired_sig},
        ).status_code
        == 400
    )
    assert not is_report_unlocked(user["user"]["id"], "sess-wh-1")

    # Valid signature -> 200 and unlocks report
    good_sig = _sign_stripe_webhook(event_payload, "whsec_test_mock_secret")
    ok_wh = client.post(
        "/api/payments/webhook",
        content=event_payload,
        headers={"Stripe-Signature": good_sig, "Content-Type": "application/json"},
    )
    assert ok_wh.status_code == 200
    assert ok_wh.json() == {"received": True, "unlocked": True}
    assert is_report_unlocked(user["user"]["id"], "sess-wh-1")

    # Idempotent replay
    replay = client.post(
        "/api/payments/webhook",
        content=event_payload,
        headers={"Stripe-Signature": good_sig, "Content-Type": "application/json"},
    )
    assert replay.status_code == 200
    assert replay.json()["unlocked"] is True

    with sqlite3.connect(isolated_env) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM unlocked_reports WHERE user_id = ? AND assistant_session_id = ?",
            (user["user"]["id"], "sess-wh-1"),
        ).fetchone()[0]
    assert count == 1


def test_classic_endpoints_remain_public_and_cors_supports_auth(client: TestClient):
    assert client.get("/health").status_code == 200
    assert client.get("/api/catalog").status_code == 200
    presets_resp = client.get("/api/presets")
    assert presets_resp.status_code == 200

    preset_input = presets_resp.json()["presets"][0]["input"]
    assert client.post("/api/simulate", json=preset_input).status_code == 200
    assert client.post("/api/optimize", json=preset_input).status_code == 200
    assert client.post("/api/report", json={"input": preset_input, "usar_ia": False}).status_code == 200
    assert client.get("/api/catastro/validar", params={"referencia": "9872023VH5797S0001WX"}).status_code == 200

    # CORS preflight allows Authorization and Stripe-Signature headers
    preflight = client.options(
        "/api/payments/checkout",
        headers={
            "Origin": "https://cliente.example.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert preflight.status_code == 200
    allow_headers = preflight.headers.get("access-control-allow-headers", "").lower()
    assert "authorization" in allow_headers
    assert "content-type" in allow_headers


def test_config_and_assistant_reload_preserve_runtime_sentinels(monkeypatch):
    import api.assistant as assistant_mod
    import api.config as config_mod

    monkeypatch.setenv("AUTH_SECRET", "")
    pre_secret = config_mod._DEFAULT_AUTH_SECRET
    pre_guard = assistant_mod._SESSION_LOCKS_GUARD
    pre_locks = assistant_mod._SESSION_LOCKS

    importlib.reload(config_mod)
    importlib.reload(assistant_mod)

    assert config_mod._DEFAULT_AUTH_SECRET == pre_secret
    assert config_mod.get_settings().auth_secret == pre_secret
    assert assistant_mod._SESSION_LOCKS_GUARD is pre_guard
    assert assistant_mod._SESSION_LOCKS is pre_locks
