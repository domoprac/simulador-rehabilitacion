from __future__ import annotations

import json
import time
import uuid

from fastapi.testclient import TestClient


def _register(client: TestClient, email: str, password: str = "Password123!") -> dict:
    resp = client.post("/api/auth/register", json={"email": email, "password": password, "nombre": "Test"})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_complete_chat(client: TestClient, headers: dict[str, str] | None = None) -> str:
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Unifamiliar 120 m2, zona D, letra F, rural reto demográfico, SATE y aerotermia",
            "usar_ia": False,
        },
        headers=headers or {},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["session_id"]


# ---------------------------------------------------------------------------
# F6 Edge Cases: Auth & Access Control Boundaries (6 tests)
# ---------------------------------------------------------------------------


def test_t2_f6_register_duplicate_email_returns_409(client):
    r1 = client.post("/api/auth/register", json={"email": "dup@example.com", "password": "Password123!"})
    assert r1.status_code == 201

    r2 = client.post("/api/auth/register", json={"email": "DUP@example.com", "password": "Password123!"})
    assert r2.status_code == 409


def test_t2_f6_register_weak_password_under_8_chars_returns_422(client):
    for idx, weak_pw in enumerate(("", "abc", "1234567")):
        resp = client.post(
            "/api/auth/register",
            json={"email": f"weak{idx}@example.com", "password": weak_pw},
        )
        assert resp.status_code == 422


def test_t2_f6_register_invalid_email_format_returns_422(client):
    for bad_email in ("plainaddress", "@missing.com", "a@b", "'; DROP TABLE users;--"):
        resp = client.post(
            "/api/auth/register",
            json={"email": bad_email, "password": "Password123!"},
        )
        assert resp.status_code == 422


def test_t2_f6_login_wrong_password_or_unknown_email_returns_401(client):
    _register(client, "known@example.com", "Password123!")
    client.cookies.clear()

    for payload in (
        {"email": "known@example.com", "password": "WrongPassword99!"},
        {"email": "nobody@example.com", "password": "Password123!"},
    ):
        resp = client.post("/api/auth/login", json=payload)
        assert resp.status_code == 401
        assert "access_token" not in resp.json()
        assert "simulador_session=" not in resp.headers.get("set-cookie", "")


def test_t2_f6_me_missing_malformed_or_tampered_token_returns_401(client):
    reg = _register(client, "tamper@example.com", "Password123!")
    valid_token = reg["access_token"]
    tampered_char = "A" if valid_token[-1] != "A" else "B"
    tampered_token = valid_token[:-1] + tampered_char

    with TestClient(client.app) as clean_client:
        assert clean_client.get("/api/auth/me").status_code == 401
        assert (
            clean_client.get("/api/auth/me", headers={"Authorization": "Bearer invalid.token.here"}).status_code
            == 401
        )
        assert (
            clean_client.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered_token}"}).status_code
            == 401
        )
        clean_client.cookies.set("simulador_session", tampered_token)
        assert clean_client.get("/api/auth/me").status_code == 401


def test_t2_f6_password_boundary_exactly_8_chars_accepted(client):
    resp = client.post(
        "/api/auth/register",
        json={"email": "exact8@example.com", "password": "Abcd1234", "nombre": "Ocho"},
    )
    assert resp.status_code == 201


# ---------------------------------------------------------------------------
# F7 Edge Cases: Stripe Payments Boundaries (9 tests)
# ---------------------------------------------------------------------------


def test_t2_f7_checkout_unauthenticated_returns_401(client):
    sid = _create_complete_chat(client)
    resp = client.post("/api/payments/checkout", json={"session_id": sid})
    assert resp.status_code == 401


def test_t2_f7_checkout_nonexistent_session_returns_404_and_foreign_session_returns_403(client):
    u1 = _register(client, "owner.a@example.com")
    h1 = {"Authorization": f"Bearer {u1['access_token']}"}
    s1 = _create_complete_chat(client, headers=h1)
    client.cookies.clear()

    u2 = _register(client, "other.b@example.com")
    h2 = {"Authorization": f"Bearer {u2['access_token']}"}

    r_404 = client.post("/api/payments/checkout", json={"session_id": str(uuid.uuid4())}, headers=h2)
    assert r_404.status_code == 404

    r_403 = client.post("/api/payments/checkout", json={"session_id": s1}, headers=h2)
    assert r_403.status_code == 403


def test_t2_f7_confirm_unpaid_session_returns_402(client):
    reg = _register(client, "unpaid.confirm@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    r_conf = client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )
    assert r_conf.status_code == 402

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.status_code == 200
    assert r_status.json()["unlocked"] is False


def test_t2_f7_webhook_missing_or_invalid_stripe_signature_rejected(client, sign_webhook):
    reg = _register(client, "badsig@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()

    event = {
        "id": "evt_bad_sig",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": chk["stripe_session_id"],
                "payment_status": "paid",
                "metadata": {"order_id": chk["order_id"], "assistant_session_id": sid},
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")

    # (a) missing header
    assert client.post("/api/payments/webhook", content=raw, headers={"Content-Type": "application/json"}).status_code in (
        400,
        401,
    )
    # (b) deadbeef v1
    assert client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": "t=1700000000,v1=deadbeef"},
    ).status_code in (400, 401)
    # (c) wrong secret
    wrong_sig = sign_webhook(raw, secret="whsec_completely_wrong_secret")
    assert client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": wrong_sig},
    ).status_code in (400, 401)
    # (d) malformed timestamp
    assert client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": "t=abc,v1=1234"},
    ).status_code in (400, 401)

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.json()["unlocked"] is False


def test_t2_f7_webhook_replay_is_idempotent(client, sign_webhook):
    reg = _register(client, "replay@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()

    event = {
        "id": "evt_replay_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": chk["stripe_session_id"],
                "payment_status": "paid",
                "status": "complete",
                "metadata": {"order_id": chk["order_id"], "assistant_session_id": sid},
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")
    sig = sign_webhook(raw)

    r1 = client.post("/api/payments/webhook", content=raw, headers={"Content-Type": "application/json", "Stripe-Signature": sig})
    r2 = client.post("/api/payments/webhook", content=raw, headers={"Content-Type": "application/json", "Stripe-Signature": sig})
    assert r1.status_code == 200 and r1.json()["received"] is True and r1.json()["unlocked"] is True
    assert r2.status_code == 200 and r2.json()["received"] is True and r2.json()["unlocked"] is True


def test_t2_f7_checkout_handles_stripe_upstream_502_gracefully(client, mock_stripe_server):
    reg = _register(client, "upstream.fail@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    mock_stripe_server.force_error(502)
    resp = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert resp.status_code in (400, 502, 503)
    assert len(mock_stripe_server.created_sessions) == 0

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.status_code == 200
    assert r_status.json()["unlocked"] is False

    mock_stripe_server.force_error(None)
    retry = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert retry.status_code == 200, retry.text
    assert len(mock_stripe_server.created_sessions) == 1


def test_t2_f7_webhook_expired_timestamp_replay_rejected(client, sign_webhook):
    reg = _register(client, "expired.ts@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()

    event = {
        "id": "evt_expired_ts",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": chk["stripe_session_id"],
                "payment_status": "paid",
                "status": "complete",
                "metadata": {"order_id": chk["order_id"], "assistant_session_id": sid},
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")
    stale_sig = sign_webhook(raw, timestamp=int(time.time()) - 3600)

    resp = client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": stale_sig},
    )
    assert resp.status_code in (400, 401)

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.status_code == 200
    assert r_status.json()["unlocked"] is False


def test_t2_f7_webhook_signed_unpaid_event_does_not_unlock(client, sign_webhook):
    reg = _register(client, "signed.unpaid@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()

    event = {
        "id": "evt_signed_unpaid",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": chk["stripe_session_id"],
                "payment_status": "unpaid",
                "status": "open",
                "metadata": {"order_id": chk["order_id"], "assistant_session_id": sid},
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")
    sig = sign_webhook(raw)

    resp = client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": sig},
    )
    assert resp.status_code == 200
    assert resp.json()["received"] is True
    assert resp.json()["unlocked"] is False

    r_status = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert r_status.status_code == 200
    assert r_status.json()["unlocked"] is False


def test_t2_f7_confirm_single_field_order_or_stripe_session_and_missing_both_rejected(client, mock_stripe_server):
    reg = _register(client, "single.confirm@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}

    r_empty = client.post("/api/payments/confirm", json={}, headers=headers)
    assert r_empty.status_code in (400, 422)

    sid1 = _create_complete_chat(client, headers=headers)
    chk1 = client.post("/api/payments/checkout", json={"session_id": sid1}, headers=headers).json()
    mock_stripe_server.mark_paid(chk1["stripe_session_id"])
    r_by_order = client.post("/api/payments/confirm", json={"order_id": chk1["order_id"]}, headers=headers)
    assert r_by_order.status_code == 200
    assert r_by_order.json()["unlocked"] is True

    sid2 = _create_complete_chat(client, headers=headers)
    chk2 = client.post("/api/payments/checkout", json={"session_id": sid2}, headers=headers).json()
    mock_stripe_server.mark_paid(chk2["stripe_session_id"])
    r_by_stripe = client.post(
        "/api/payments/confirm",
        json={"stripe_session_id": chk2["stripe_session_id"]},
        headers=headers,
    )
    assert r_by_stripe.status_code == 200
    assert r_by_stripe.json()["unlocked"] is True


# ---------------------------------------------------------------------------
# F8 Edge Cases: Gated Report Delivery Boundaries (5 tests)
# ---------------------------------------------------------------------------


def test_t2_f8_unauthenticated_report_json_and_html_return_401(client):
    sid = _create_complete_chat(client)
    assert client.get(f"/api/assistant/sessions/{sid}/report").status_code == 401
    assert client.get(f"/api/assistant/sessions/{sid}/report/html").status_code == 401


def test_t2_f8_authenticated_unpaid_owner_returns_402(client):
    reg = _register(client, "unpaid.owner@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    sid = _create_complete_chat(client, headers=headers)

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).status_code == 402
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers).status_code == 402


def test_t2_f8_other_authenticated_user_returns_403_even_if_paid_own_session(client, mock_stripe_server):
    u1 = _register(client, "user.one@example.com")
    h1 = {"Authorization": f"Bearer {u1['access_token']}"}
    s1 = _create_complete_chat(client, headers=h1)
    chk1 = client.post("/api/payments/checkout", json={"session_id": s1}, headers=h1).json()
    mock_stripe_server.mark_paid(chk1["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk1["order_id"], "stripe_session_id": chk1["stripe_session_id"]},
        headers=h1,
    )
    client.cookies.clear()

    u2 = _register(client, "user.two@example.com")
    h2 = {"Authorization": f"Bearer {u2['access_token']}"}
    s2 = _create_complete_chat(client, headers=h2)
    chk2 = client.post("/api/payments/checkout", json={"session_id": s2}, headers=h2).json()
    mock_stripe_server.mark_paid(chk2["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk2["order_id"], "stripe_session_id": chk2["stripe_session_id"]},
        headers=h2,
    )

    assert client.get(f"/api/assistant/sessions/{s1}/report", headers=h2).status_code == 403
    assert client.get(f"/api/assistant/sessions/{s1}/report/html", headers=h2).status_code == 403


def test_t2_f8_nonexistent_session_report_returns_404(client):
    reg = _register(client, "missing.rep@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    bad_sid = str(uuid.uuid4())
    assert client.get(f"/api/assistant/sessions/{bad_sid}/report", headers=headers).status_code == 404
    assert client.get(f"/api/assistant/sessions/{bad_sid}/report/html", headers=headers).status_code == 404


def test_t2_f8_incomplete_session_without_simulation_cannot_deliver_empty_report(client, mock_stripe_server):
    reg = _register(client, "incomplete.rep@example.com")
    headers = {"Authorization": f"Bearer {reg['access_token']}"}

    r_chat = client.post(
        "/api/assistant/message",
        json={"message": "Hola, quiero información general", "usar_ia": False},
        headers=headers,
    )
    assert r_chat.status_code == 200
    sid = r_chat.json()["session_id"]
    assert r_chat.json()["needs_more_info"] is True

    r_chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    if r_chk.status_code == 200:
        chk = r_chk.json()
        mock_stripe_server.mark_paid(chk["stripe_session_id"])
        client.post(
            "/api/payments/confirm",
            json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
            headers=headers,
        )
        r_rep = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers)
        assert r_rep.status_code in (400, 422)
    else:
        assert r_chk.status_code in (400, 422)
