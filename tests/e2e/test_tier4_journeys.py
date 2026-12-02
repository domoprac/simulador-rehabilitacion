from __future__ import annotations

import json

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from simulador import generate_report, optimize_scenarios, run_simulation
from simulador.catalog import build_default_partidas
from simulador.models import SimulationInput


def test_t4_01_rural_navarra_homeowner_incremental_catastro_optimize_pay_unlock(
    client, mock_catastro, sign_webhook
):
    """Persona 1: Rural Navarra homeowner (Santacara) full journey from anonymous chat to webhook-unlocked report."""
    mock_catastro.set_navarra(220, 7, 1097, superficie_str="175,00 m²")

    t1 = client.post(
        "/api/assistant/message",
        json={"message": "Hola, quiero rehabilitar una casa antigua de pueblo en Santacara", "usar_ia": False},
    )
    assert t1.status_code == 200
    sid = t1.json()["session_id"]
    assert t1.json()["needs_more_info"] is True

    t2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Consulta en Catastro de Navarra municipio 220, polígono 7, parcela 1097",
            "usar_ia": False,
        },
    )
    assert t2.status_code == 200
    assert t2.json()["catastro_result"]["superficie_m2"] == 175.0
    assert t2.json()["collected_params"].get("superficie_m2") == 175.0

    t3 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Es unifamiliar en zona D, letra F, régimen rural reto demográfico con SATE, ventanas, aerotermia y fotovoltaica",
            "usar_ia": False,
        },
    )
    assert t3.status_code == 200
    d3 = t3.json()
    assert d3["preliminary_estimate"] is not None
    assert d3["preliminary_estimate"]["ayudas_y_fiscales_total"] > 0

    t4 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Compara escenarios y dime cuál es óptimo", "usar_ia": False},
    )
    assert t4.status_code == 200
    assert len(t4.json()["scenario_comparison"]["escenarios"]) == 6

    # Gated before auth & payment
    assert client.get(f"/api/assistant/sessions/{sid}/report").status_code == 401

    reg = client.post(
        "/api/auth/register",
        json={"email": "carlos@santacara.es", "password": "Santacara2026!", "nombre": "Carlos"},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    client.cookies.clear()

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).status_code == 402

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert chk.status_code == 200
    chk_data = chk.json()
    assert chk_data["amount_cents"] == 1900

    event = {
        "id": "evt_t4_01",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": chk_data["stripe_session_id"],
                "payment_status": "paid",
                "status": "complete",
                "metadata": {"order_id": chk_data["order_id"], "assistant_session_id": sid},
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

    rep_json = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers)
    assert rep_json.status_code == 200
    rj = rep_json.json()
    assert rj["input"]["superficie_m2"] == 175.0
    assert len(rj["simulation"]["flujo_caja"]) >= 6
    assert len(rj["report"]["checklist_tramites"]) >= 4

    rep_html = client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers)
    assert rep_html.status_code == 200
    assert "175" in rep_html.text


def test_t4_02_urban_piso_owner_sec_14char_ref_cookie_checkout_confirm(
    client, mock_catastro, mock_stripe_server
):
    """Persona 2: Urban apartment owner using 14-char SEC parcel ref + cookie-only auth & confirm."""
    mock_catastro.set_sec("9872023VH5797S", superficie_m2=88.0, uso="Residencial", municipio="VALENCIA", provincia="VALENCIA")

    assert client.get("/").status_code == 200

    r_chat = client.post(
        "/api/assistant/message",
        json={
            "message": (
                "Tengo un piso con parcela catastral 9872023VH5797S en zona climática C, "
                "letra E, régimen España general, quiero cambiar ventanas y poner aerotermia"
            ),
            "usar_ia": False,
        },
    )
    assert r_chat.status_code == 200
    d_chat = r_chat.json()
    sid = d_chat["session_id"]
    assert d_chat["catastro_result"]["valida"] is True
    assert d_chat["catastro_result"]["superficie_m2"] == 88.0
    assert d_chat["preliminary_estimate"] is not None

    r_reg = client.post(
        "/api/auth/register",
        json={"email": "lucia.piso@example.com", "password": "UrbanPass123!", "nombre": "Lucía"},
    )
    assert r_reg.status_code == 201
    assert "simulador_session" in client.cookies

    r_chk = client.post("/api/payments/checkout", json={"session_id": sid})
    assert r_chk.status_code == 200
    chk = r_chk.json()
    mock_stripe_server.mark_paid(chk["stripe_session_id"])

    r_conf = client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
    )
    assert r_conf.status_code == 200 and r_conf.json()["unlocked"] is True

    r_rep = client.get(f"/api/assistant/sessions/{sid}/report")
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert rep["input"]["tipo_vivienda"] == "piso"
    assert rep["input"]["zona_climatica"] == "C"
    assert rep["input"]["regimen_territorial"] == "espana_general"

    r_html = client.get(f"/api/assistant/sessions/{sid}/report/html")
    assert r_html.status_code == 200
    assert BeautifulSoup(r_html.text, "html.parser").find("html") is not None


def test_t4_03_classic_technician_runs_preset_and_report_zero_auth_zero_payment(client):
    """Persona 3: Architecture/Engineering technician uses classic 5-tab workflow with zero auth or payment."""
    assert client.get("/").status_code == 200
    assert client.get("/api/catalog").status_code == 200
    presets = client.get("/api/presets")
    assert presets.status_code == 200

    preset3 = presets.json()["presets"][3]["input"]
    sim_resp = client.post("/api/simulate", json=preset3)
    opt_resp = client.post("/api/optimize", json=preset3)
    rep_resp = client.post("/api/report", json={"input": preset3, "usar_ia": False})
    val_resp = client.get("/api/catastro/validar", params={"referencia": "9872023VH5797S0001WX"})

    assert sim_resp.status_code == 200
    assert opt_resp.status_code == 200
    assert rep_resp.status_code == 200
    assert val_resp.status_code == 200

    expected_sim = run_simulation(SimulationInput(**preset3))
    expected_opt = optimize_scenarios(SimulationInput(**preset3))
    expected_rep = generate_report(SimulationInput(**preset3), usar_ia=False)

    assert abs(sim_resp.json()["inversion_total"] - expected_sim.inversion_total) <= 0.01
    assert opt_resp.json()["optimo_van_id"] == expected_opt.optimo_van_id
    assert rep_resp.json()["resumen_ejecutivo"] == expected_rep.resumen_ejecutivo
    assert val_resp.json()["valida"] is True


def test_t4_04_indecisive_owner_changes_measures_and_regime_mid_chat_before_checkout(
    client, mock_stripe_server
):
    """Persona 4: Indecisive homeowner switches measures and regime mid-chat before paying."""
    t1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Tengo una casa unifamiliar de 140 m2 en zona E, letra F, régimen España general, solo SATE",
            "usar_ia": False,
        },
    )
    assert t1.status_code == 200
    sid = t1.json()["session_id"]

    t2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "¿Y si añado fotovoltaica y aerotermia?", "usar_ia": False},
    )
    assert t2.status_code == 200

    t3 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "¿Cuánto baja si cambio al régimen de Navarra foral?", "usar_ia": False},
    )
    assert t3.status_code == 200

    t4 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Compara todos los escenarios ahora", "usar_ia": False},
    )
    assert t4.status_code == 200
    assert t4.json()["scenario_comparison"] is not None

    reg = client.post(
        "/api/auth/register",
        json={"email": "indecisive@example.com", "password": "Password123!"},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    client.cookies.clear()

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
    assert rep_data["input"]["superficie_m2"] == 140.0
    assert rep_data["input"]["zona_climatica"] == "E"
    assert rep_data["input"]["regimen_territorial"] == "navarra_foral"
    active_ids = {p["id"] for p in rep_data["input"]["partidas"] if p["activa"]}
    assert {"envolvente_sate", "aerotermia", "fotovoltaica"}.issubset(active_ids)

    expected = run_simulation(SimulationInput(**rep_data["input"]))
    assert abs(rep_data["simulation"]["inversion_total"] - expected.inversion_total) <= 0.01


def test_t4_05_paywall_bypass_attempt_at_every_step_before_stripe_confirm(
    client, mock_stripe_server, sign_webhook
):
    """Persona 5: Adversarial user tests every bypass vector before genuine Stripe confirmation."""
    sid = client.post(
        "/api/assistant/message",
        json={"message": "Unifamiliar 120 m2 zona D letra F rural SATE y aerotermia", "usar_ia": False},
    ).json()["session_id"]

    # 1. Unauthenticated
    assert client.get(f"/api/assistant/sessions/{sid}/report").status_code == 401
    assert client.get(f"/api/assistant/sessions/{sid}/report/html").status_code == 401

    # 2. Authenticated but unpaid
    reg_a = client.post("/api/auth/register", json={"email": "bypass.a@example.com", "password": "Password123!"}).json()
    h_a = {"Authorization": f"Bearer {reg_a['access_token']}"}
    client.cookies.clear()

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=h_a).status_code == 402
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=h_a).status_code == 402

    # 3. Checkout created, still unpaid on Stripe -> /confirm must return 402
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=h_a).json()
    r_unpaid = client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=h_a,
    )
    assert r_unpaid.status_code == 402

    # 4. Spoofed webhook signature rejected
    spoof_raw = json.dumps(
        {
            "id": "evt_spoof",
            "type": "checkout.session.completed",
            "data": {"object": {"id": chk["stripe_session_id"], "payment_status": "paid", "metadata": {"order_id": chk["order_id"], "assistant_session_id": sid}}},
        }
    ).encode("utf-8")
    r_spoof = client.post(
        "/api/payments/webhook",
        content=spoof_raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": sign_webhook(spoof_raw, secret="whsec_wrong")},
    )
    assert r_spoof.status_code in (400, 401)
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=h_a).status_code == 402

    # 5. Another user B gets 403
    reg_b = client.post("/api/auth/register", json={"email": "bypass.b@example.com", "password": "Password123!"}).json()
    h_b = {"Authorization": f"Bearer {reg_b['access_token']}"}
    client.cookies.clear()
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=h_b).status_code == 403

    # 6. Genuine Stripe payment unlocks cleanly
    mock_stripe_server.mark_paid(chk["stripe_session_id"])
    r_ok = client.post(
        "/api/payments/confirm",
        json={"order_id": chk["order_id"], "stripe_session_id": chk["stripe_session_id"]},
        headers=h_a,
    )
    assert r_ok.status_code == 200 and r_ok.json()["unlocked"] is True
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=h_a).status_code == 200
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=h_a).status_code == 200


def test_t4_06_multi_user_concurrent_journeys_with_custom_price_override(
    make_client, mock_stripe_server, sign_webhook
):
    """Persona 6: Custom tariff (24,00 EUR) across two concurrent users unlocked via webhook & confirm."""
    base_client = make_client({"REPORT_PRICE_CENTS": "2400", "REPORT_CURRENCY": "eur"})

    cfg = base_client.get("/api/payments/config")
    assert cfg.status_code == 200
    assert cfg.json()["price_cents"] == 2400
    assert cfg.json()["price_eur"] == 24.0

    with TestClient(base_client.app) as c1, TestClient(base_client.app) as c2:
        u1 = c1.post("/api/auth/register", json={"email": "concurrent1@example.com", "password": "Password123!"}).json()
        u2 = c2.post("/api/auth/register", json={"email": "concurrent2@example.com", "password": "Password123!"}).json()
        h1 = {"Authorization": f"Bearer {u1['access_token']}"}
        h2 = {"Authorization": f"Bearer {u2['access_token']}"}
        c1.cookies.clear()
        c2.cookies.clear()

        s1 = c1.post(
            "/api/assistant/message",
            json={"message": "Piso de 82 m2 en zona B, letra E, España general, ventanas y aerotermia", "usar_ia": False},
            headers=h1,
        ).json()["session_id"]

        s2 = c2.post(
            "/api/assistant/message",
            json={"message": "Unifamiliar de 165 m2 en zona E, letra G, rural reto demográfico, SATE, cubierta, aerotermia y FV", "usar_ia": False},
            headers=h2,
        ).json()["session_id"]

        chk1 = c1.post("/api/payments/checkout", json={"session_id": s1}, headers=h1).json()
        chk2 = c2.post("/api/payments/checkout", json={"session_id": s2}, headers=h2).json()
        assert chk1["amount_cents"] == 2400
        assert chk2["amount_cents"] == 2400
        assert len(mock_stripe_server.created_sessions) == 2

        # User 1 unlocks via signed webhook
        raw1 = json.dumps(
            {
                "id": "evt_t4_06_u1",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": chk1["stripe_session_id"],
                        "payment_status": "paid",
                        "status": "complete",
                        "metadata": {"order_id": chk1["order_id"], "assistant_session_id": s1},
                    }
                },
            }
        ).encode("utf-8")
        assert (
            c1.post(
                "/api/payments/webhook",
                content=raw1,
                headers={"Content-Type": "application/json", "Stripe-Signature": sign_webhook(raw1)},
            ).status_code
            == 200
        )

        # User 2 unlocks via /confirm
        mock_stripe_server.mark_paid(chk2["stripe_session_id"])
        assert (
            c2.post(
                "/api/payments/confirm",
                json={"order_id": chk2["order_id"], "stripe_session_id": chk2["stripe_session_id"]},
                headers=h2,
            ).status_code
            == 200
        )

        rep1 = c1.get(f"/api/assistant/sessions/{s1}/report", headers=h1).json()
        rep2 = c2.get(f"/api/assistant/sessions/{s2}/report", headers=h2).json()
        assert rep1["input"]["tipo_vivienda"] == "piso"
        assert rep1["input"]["zona_climatica"] == "B"
        assert rep2["input"]["tipo_vivienda"] == "unifamiliar"
        assert rep2["input"]["zona_climatica"] == "E"

        # Zero cross-user leakage
        assert c1.get(f"/api/assistant/sessions/{s2}/report", headers=h1).status_code == 403
        assert c2.get(f"/api/assistant/sessions/{s1}/report", headers=h2).status_code == 403
