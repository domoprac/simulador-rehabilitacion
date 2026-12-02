from __future__ import annotations

import json
import re
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from simulador import get_presets, optimize_scenarios, run_simulation
from simulador.catalog import build_default_partidas
from simulador.models import SimulationInput

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_t3_01_catastro_to_slot_fill_to_simulation_to_optimizer(client, mock_catastro):
    mock_catastro.set_sec("9872023VH5797S0001WX", superficie_m2=145.0, uso="Residencial", municipio="SANTACARA")

    r1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Mi referencia catastral es 9872023VH5797S0001WX, casa unifamiliar en zona D, letra F, en Navarra foral",
            "usar_ia": False,
        },
    )
    assert r1.status_code == 200
    d1 = r1.json()
    sid = d1["session_id"]
    assert d1["collected_params"].get("superficie_m2") == 145.0

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Quiero SATE en fachada y aerotermia", "usar_ia": False},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["preliminary_estimate"] is not None

    partidas = build_default_partidas(145.0, "unifamiliar")
    for p in partidas:
        p.activa = p.id in {"envolvente_sate", "aerotermia"}
    expected_sim = run_simulation(
        SimulationInput(
            superficie_m2=145.0,
            zona_climatica="D",
            tipo_vivienda="unifamiliar",
            letra_actual="F",
            regimen_territorial="navarra_foral",
            partidas=partidas,
        )
    )
    assert abs(d2["preliminary_estimate"]["inversion_total"] - expected_sim.inversion_total) <= max(
        5.0, expected_sim.inversion_total * 0.01
    )

    r3 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Ahora optimiza y compara todos los escenarios", "usar_ia": False},
    )
    assert r3.status_code == 200
    comp = r3.json()["scenario_comparison"]
    assert comp is not None
    assert len(comp["escenarios"]) == 6

    expected_opt = optimize_scenarios(
        SimulationInput(
            superficie_m2=145.0,
            zona_climatica="D",
            tipo_vivienda="unifamiliar",
            letra_actual="F",
            regimen_territorial="navarra_foral",
            partidas=build_default_partidas(145.0, "unifamiliar"),
        )
    )
    assert comp["optimo_van_id"] == expected_opt.optimo_van_id


def test_t3_02_anonymous_chat_claimed_on_register_then_paid_and_unlocked(client, mock_stripe_server):
    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Tengo una vivienda unifamiliar de 120 m2 en zona D", "usar_ia": False},
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Letra F, rural reto demográfico, quiero SATE, ventanas y aerotermia",
            "usar_ia": False,
        },
    )
    assert r2.status_code == 200
    assert r2.json()["preliminary_estimate"] is not None

    reg_a = client.post(
        "/api/auth/register",
        json={"email": "claimer.a@example.com", "password": "Password123!", "nombre": "User A"},
    )
    assert reg_a.status_code == 201
    h_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}
    client.cookies.clear()

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=h_a)
    assert chk.status_code == 200
    chk_data = chk.json()
    mock_stripe_server.mark_paid(chk_data["stripe_session_id"])

    conf = client.post(
        "/api/payments/confirm",
        json={"order_id": chk_data["order_id"], "stripe_session_id": chk_data["stripe_session_id"]},
        headers=h_a,
    )
    assert conf.status_code == 200
    assert conf.json()["unlocked"] is True

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=h_a).status_code == 200
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=h_a).status_code == 200

    reg_b = client.post(
        "/api/auth/register",
        json={"email": "intruder.b@example.com", "password": "Password123!", "nombre": "User B"},
    )
    assert reg_b.status_code == 201
    h_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}
    client.cookies.clear()

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=h_b).status_code == 403


def test_t3_03_cookie_auth_vs_bearer_auth_across_chat_payments_report(client, mock_stripe_server):
    # Cookie-only registration, chat, and checkout
    r_reg = client.post(
        "/api/auth/register",
        json={"email": "hybrid.auth@example.com", "password": "Password123!", "nombre": "Hybrid"},
    )
    assert r_reg.status_code == 201
    assert "simulador_session" in client.cookies

    r_chat = client.post(
        "/api/assistant/message",
        json={
            "message": "Piso de 95 m2, zona C, letra E, España general, ventanas y aerotermia",
            "usar_ia": False,
        },
    )
    assert r_chat.status_code == 200
    sid = r_chat.json()["session_id"]

    r_chk = client.post("/api/payments/checkout", json={"session_id": sid})
    assert r_chk.status_code == 200
    chk = r_chk.json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])

    # Separate Bearer-only client without cookies confirms & fetches report
    with TestClient(client.app) as bearer_client:
        r_login = bearer_client.post(
            "/api/auth/login",
            json={"email": "hybrid.auth@example.com", "password": "Password123!"},
        )
        assert r_login.status_code == 200
        token = r_login.json()["access_token"]
        bearer_client.cookies.clear()
        headers = {"Authorization": f"Bearer {token}"}

        r_conf = bearer_client.post(
            "/api/payments/confirm",
            json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
            headers=headers,
        )
        assert r_conf.status_code == 200
        assert r_conf.json()["unlocked"] is True

        r_rep = bearer_client.get(f"/api/assistant/sessions/{sid}/report", headers=headers)
        assert r_rep.status_code == 200
        assert r_rep.json()["input"]["superficie_m2"] == 95.0


def test_t3_04_classic_flow_unaffected_while_auth_and_paywall_active(client, mock_stripe_server):
    # Create an authenticated user with both a locked and an unlocked assistant session
    reg = client.post(
        "/api/auth/register",
        json={"email": "paywall.active@example.com", "password": "Password123!"},
    ).json()
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    client.cookies.clear()

    s_locked = client.post(
        "/api/assistant/message",
        json={"message": "Unifamiliar 120 m2 zona D letra F rural SATE y aerotermia", "usar_ia": False},
        headers=headers,
    ).json()["session_id"]
    s_unlocked = client.post(
        "/api/assistant/message",
        json={"message": "Piso 80 m2 zona C letra E España general ventanas y aerotermia", "usar_ia": False},
        headers=headers,
    ).json()["session_id"]
    chk = client.post("/api/payments/checkout", json={"session_id": s_unlocked}, headers=headers).json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )

    assert client.get(f"/api/assistant/sessions/{s_locked}/report", headers=headers).status_code == 402
    assert client.get(f"/api/assistant/sessions/{s_unlocked}/report", headers=headers).status_code == 200

    # Unauthenticated classic client operates with zero friction
    with TestClient(client.app) as classic_client:
        presets = classic_client.get("/api/presets")
        assert presets.status_code == 200
        preset_input = presets.json()["presets"][0]["input"]
        assert classic_client.post("/api/simulate", json=preset_input).status_code == 200
        assert classic_client.post("/api/optimize", json=preset_input).status_code == 200
        assert classic_client.post("/api/report", json={"input": preset_input, "usar_ia": False}).status_code == 200
        assert (
            classic_client.get("/api/catastro/validar", params={"referencia": "9872023VH5797S0001WX"}).status_code
            == 200
        )


def test_t3_05_custom_report_price_consistent_across_config_chat_and_checkout(make_client, mock_stripe_server):
    c = make_client({"REPORT_PRICE_CENTS": "2900", "REPORT_CURRENCY": "eur"})

    cfg = c.get("/api/payments/config")
    assert cfg.status_code == 200
    assert cfg.json()["price_cents"] == 2900
    assert cfg.json()["price_eur"] == 29.0

    reg = c.post(
        "/api/auth/register",
        json={"email": "price29@example.com", "password": "Password123!"},
    ).json()
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    c.cookies.clear()

    chat = c.post(
        "/api/assistant/message",
        json={"message": "Unifamiliar 120 m2 zona D letra F rural SATE y aerotermia", "usar_ia": False},
        headers=headers,
    )
    assert chat.status_code == 200
    chat_data = chat.json()
    assert chat_data["report_price_cents"] == 2900
    assert chat_data["report_currency"] == "eur"

    chk = c.post("/api/payments/checkout", json={"session_id": chat_data["session_id"]}, headers=headers)
    assert chk.status_code == 200
    assert chk.json()["amount_cents"] == 2900
    assert mock_stripe_server.created_sessions[-1]["amount_total"] == 2900


def test_t3_06_two_users_isolated_sessions_payments_and_reports(client, mock_stripe_server):
    reg_a = client.post("/api/auth/register", json={"email": "iso.a@example.com", "password": "Password123!"}).json()
    h_a = {"Authorization": f"Bearer {reg_a['access_token']}"}
    client.cookies.clear()

    reg_b = client.post("/api/auth/register", json={"email": "iso.b@example.com", "password": "Password123!"}).json()
    h_b = {"Authorization": f"Bearer {reg_b['access_token']}"}
    client.cookies.clear()

    sa = client.post(
        "/api/assistant/message",
        json={"message": "Unifamiliar 135 m2 zona D letra F rural SATE y aerotermia", "usar_ia": False},
        headers=h_a,
    ).json()["session_id"]

    sb = client.post(
        "/api/assistant/message",
        json={"message": "Piso 75 m2 zona B letra E España general ventanas y aerotermia", "usar_ia": False},
        headers=h_b,
    ).json()["session_id"]

    chk_a = client.post("/api/payments/checkout", json={"session_id": sa}, headers=h_a).json()
    mock_stripe_server.mark_paid(chk_a["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk_a["order_id"], "stripe_session_id": chk_a["stripe_session_id"]},
        headers=h_a,
    )

    assert client.get(f"/api/assistant/sessions/{sb}", headers=h_a).status_code == 403
    assert client.get(f"/api/assistant/sessions/{sa}", headers=h_b).status_code == 403
    assert client.get(f"/api/assistant/sessions/{sa}/report", headers=h_b).status_code == 403
    assert client.get(f"/api/assistant/sessions/{sb}/report", headers=h_b).status_code == 402

    rep_a = client.get(f"/api/assistant/sessions/{sa}/report", headers=h_a)
    assert rep_a.status_code == 200
    assert rep_a.json()["input"]["superficie_m2"] == 135.0


def test_t3_07_webhook_unlocks_while_client_polls_status_and_fetches_html(client, sign_webhook):
    reg = client.post("/api/auth/register", json={"email": "poll.wh@example.com", "password": "Password123!"}).json()
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    client.cookies.clear()

    sid = client.post(
        "/api/assistant/message",
        json={"message": "Unifamiliar 120 m2 zona D letra F rural SATE y aerotermia", "usar_ia": False},
        headers=headers,
    ).json()["session_id"]

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    s1 = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert s1.status_code == 200
    assert s1.json()["unlocked"] is False

    event = {
        "id": "evt_poll_1",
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
    r_wh = client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": sign_webhook(raw)},
    )
    assert r_wh.status_code == 200 and r_wh.json()["unlocked"] is True

    s2 = client.get(f"/api/payments/status/{sid}", headers=headers)
    assert s2.status_code == 200
    assert s2.json()["unlocked"] is True

    r_html = client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers)
    assert r_html.status_code == 200
    assert "<html" in r_html.text.lower()


def test_t3_08_navarra_catastro_to_navarra_foral_simulation_and_full_report(client, mock_catastro, mock_stripe_server):
    mock_catastro.set_navarra(220, 7, 1097, superficie_str="180,00 m²")

    reg = client.post("/api/auth/register", json={"email": "navarra.full@example.com", "password": "Password123!"}).json()
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    client.cookies.clear()

    r_chat = client.post(
        "/api/assistant/message",
        json={
            "message": (
                "Consulta Catastro de Navarra municipio 220, polígono 7, parcela 1097. "
                "Es una unifamiliar en zona D, letra F, régimen Navarra foral, "
                "con SATE, cubierta, ventanas, aerotermia y fotovoltaica."
            ),
            "usar_ia": False,
        },
        headers=headers,
    )
    assert r_chat.status_code == 200
    d_chat = r_chat.json()
    sid = d_chat["session_id"]
    assert d_chat["catastro_result"]["superficie_m2"] == 180.0
    assert d_chat["collected_params"].get("superficie_m2") == 180.0

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )

    rep = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers)
    assert rep.status_code == 200
    rep_data = rep.json()
    assert rep_data["input"]["superficie_m2"] == 180.0
    assert rep_data["input"]["regimen_territorial"] == "navarra_foral"


def test_t3_09_logout_blocks_previously_unlocked_report_until_relogin(client, mock_stripe_server):
    reg = client.post("/api/auth/register", json={"email": "logout.gate@example.com", "password": "Password123!"}).json()
    token = reg["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    client.cookies.clear()

    sid = client.post(
        "/api/assistant/message",
        json={"message": "Unifamiliar 120 m2 zona D letra F rural SATE y aerotermia", "usar_ia": False},
        headers=headers,
    ).json()["session_id"]

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).status_code == 200
    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).status_code == 401

    login = client.post("/api/auth/login", json={"email": "logout.gate@example.com", "password": "Password123!"})
    assert login.status_code == 200
    new_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    client.cookies.clear()
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=new_headers).status_code == 200


def test_t3_10_measure_modification_after_preliminary_updates_report_content(client, mock_stripe_server):
    reg = client.post("/api/auth/register", json={"email": "mod.report@example.com", "password": "Password123!"}).json()
    headers = {"Authorization": f"Bearer {reg['access_token']}"}
    client.cookies.clear()

    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Piso 80 m2 zona C letra E España general con ventanas eficientes", "usar_ia": False},
        headers=headers,
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Añade aerotermia y cambia la superficie a 95 m2", "usar_ia": False},
        headers=headers,
    )
    assert r2.status_code == 200
    assert r2.json()["collected_params"].get("superficie_m2") == 95.0

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])
    client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=headers,
    )

    rep = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).json()
    assert rep["input"]["superficie_m2"] == 95.0
    active_ids = {p["id"] for p in rep["input"]["partidas"] if p["activa"]}
    assert "aerotermia" in active_ids
    assert "ventanas_eficientes" in active_ids


def test_t3_11_catalog_qa_mixed_inside_simulation_session_preserves_slots(client):
    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Tengo una vivienda unifamiliar de 130 m2 en zona D", "usar_ia": False},
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "¿Qué es el CAE y qué partidas hay?", "usar_ia": False},
    )
    assert r2.status_code == 200
    assert r2.json()["collected_params"].get("superficie_m2") == 130.0
    assert r2.json()["collected_params"].get("zona_climatica") == "D"

    r3 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Tiene letra F, régimen rural reto demográfico, quiero SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["collected_params"].get("superficie_m2") == 130.0
    assert d3["collected_params"].get("zona_climatica") == "D"
    assert d3["preliminary_estimate"] is not None


def test_t3_12_ui_served_assets_and_api_config_cohere_with_pricing_doc(client):
    cfg = client.get("/api/payments/config")
    assert cfg.status_code == 200
    cfg_data = cfg.json()
    assert cfg_data["price_cents"] == 1900
    assert cfg_data["price_eur"] == 19.0

    doc_text = (REPO_ROOT / "docs" / "VALORACION-PRECIOS.md").read_text(encoding="utf-8")
    assert re.search(r"\b19(?:[.,]00)?\s*€", doc_text)

    r_html = client.get("/")
    r_js = client.get("/static/app.js")
    assert r_html.status_code == 200 and r_js.status_code == 200
    assert "/api/payments/config" in r_js.text
    assert "/api/payments/checkout" in r_js.text
