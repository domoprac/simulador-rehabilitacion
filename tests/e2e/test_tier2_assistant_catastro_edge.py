from __future__ import annotations

import math

import httpx

from simulador import optimize_scenarios
from simulador.catalog import build_default_partidas
from simulador.catastro import validar_referencia_catastral
from simulador.models import SimulationInput


# ---------------------------------------------------------------------------
# F2 Edge Cases: Assistant NLU & Session Boundaries (6 tests)
# ---------------------------------------------------------------------------


def test_t2_f2_empty_and_whitespace_message_rejected(client):
    for blank in ("", "   \n\t  "):
        resp = client.post("/api/assistant/message", json={"message": blank})
        assert resp.status_code in (400, 422)


def test_t2_f2_malformed_json_and_missing_message_key(client):
    r_bad = client.post(
        "/api/assistant/message",
        content=b"{bad json",
        headers={"Content-Type": "application/json"},
    )
    assert r_bad.status_code in (400, 422)

    r_missing = client.post("/api/assistant/message", json={})
    assert r_missing.status_code == 422


def test_t2_f2_get_nonexistent_session_returns_404(client):
    resp = client.get("/api/assistant/sessions/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


def test_t2_f2_extremely_long_message_handled_safely(client):
    long_msg = "casa unifamiliar 120 m2 zona D letra F " + ("detalle " * 1000)
    resp = client.post("/api/assistant/message", json={"message": long_msg, "usar_ia": False})
    assert resp.status_code in (200, 422)


def test_t2_f2_contradictory_or_ambiguous_inputs_handled_gracefully(client):
    for msg in ("Quiero ahorrar con 0 m2", "vivienda de 99999 m2 en zona Z"):
        resp = client.post("/api/assistant/message", json={"message": msg, "usar_ia": False})
        assert resp.status_code == 200
        data = resp.json()
        sup = data["collected_params"].get("superficie_m2")
        if sup is not None:
            assert 10.0 < sup <= 5000.0
        zona = data["collected_params"].get("zona_climatica")
        if zona is not None:
            assert zona in ("A", "B", "C", "D", "E")


def test_t2_f2_cross_user_post_message_to_foreign_session_returns_403(client):
    r_u1 = client.post(
        "/api/auth/register",
        json={"email": "chat.owner@example.com", "password": "Password123!", "nombre": "Owner"},
    )
    assert r_u1.status_code == 201
    h1 = {"Authorization": f"Bearer {r_u1.json()['access_token']}"}
    r_chat1 = client.post(
        "/api/assistant/message",
        json={"message": "Tengo una vivienda unifamiliar de 120 m2 en zona D", "usar_ia": False},
        headers=h1,
    )
    assert r_chat1.status_code == 200
    foreign_sid = r_chat1.json()["session_id"]

    client.cookies.clear()
    r_u2 = client.post(
        "/api/auth/register",
        json={"email": "chat.intruder@example.com", "password": "Password123!", "nombre": "Intruder"},
    )
    assert r_u2.status_code == 201
    h2 = {"Authorization": f"Bearer {r_u2.json()['access_token']}"}
    r_attack = client.post(
        "/api/assistant/message",
        json={"session_id": foreign_sid, "message": "Añade aerotermia", "usar_ia": False},
        headers=h2,
    )
    assert r_attack.status_code == 403


# ---------------------------------------------------------------------------
# F3 Edge Cases: Engine-Backed Subsidies & Q&A Boundaries (5 tests)
# ---------------------------------------------------------------------------


def test_t2_f3_habitabilidad_only_yields_zero_energy_subsidy(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Casa unifamiliar de 100 m2 en zona D, letra F, régimen Navarra foral, solo quiero reforma interior de habitabilidad",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["needs_more_info"] is False
    est = data["preliminary_estimate"]
    assert est is not None
    assert est["inversion_total"] > 0
    assert est["ayudas_y_fiscales_total"] == 0.0


def test_t2_f3_already_class_a_dwelling_low_or_zero_jump(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Piso de 100 m2 en zona A, ya tiene letra A, régimen España general, cambiar ventanas",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    est = resp.json()["preliminary_estimate"]
    assert est is not None
    assert est["letra_actual"] == "A"
    assert est["letra_estimada"] == "A"
    assert 0.0 <= est["ahorro_epnr_pct"] < 100.0


def test_t2_f3_minimum_and_maximum_valid_surface_boundaries(client):
    r_min = client.post(
        "/api/assistant/message",
        json={
            "message": "Piso pequeño de 15 m2, zona D, letra F, España general, SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert r_min.status_code == 200
    e_min = r_min.json()["preliminary_estimate"]
    assert e_min is not None
    assert e_min["inversion_total"] > 0
    assert 0.0 < e_min["ahorro_epnr_pct"] < 100.0

    r_max = client.post(
        "/api/assistant/message",
        json={
            "message": "Vivienda unifamiliar de 5000 m2, zona D, letra F, España general, SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert r_max.status_code == 200
    e_max = r_max.json()["preliminary_estimate"]
    assert e_max is not None
    assert e_max["inversion_total"] > e_min["inversion_total"]
    assert 0.0 < e_max["ahorro_epnr_pct"] < 100.0


def test_t2_f3_custom_regime_personalizado_in_chat(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Unifamiliar 120 m2, zona D, letra F, régimen personalizado con 50% de subvención y tope de 4000 euros, SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["collected_params"].get("regimen_territorial") == "personalizado"
    est = data["preliminary_estimate"]
    assert est is not None
    assert est["ayudas_y_fiscales_total"] > 0


def test_t2_f3_off_topic_question_redirects_gracefully(client):
    resp = client.post(
        "/api/assistant/message",
        json={"message": "¿Cuál es la capital de Francia o la receta de la paella?", "usar_ia": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["preliminary_estimate"] is None
    assert data["needs_more_info"] is True or data["intent"] == "ayuda"
    assert len(data["reply"].strip()) > 10


# ---------------------------------------------------------------------------
# F4 Edge Cases: Scenario Comparison Boundaries (5 tests)
# ---------------------------------------------------------------------------


def test_t2_f4_compare_scenarios_without_dwelling_params_prompts_first(client):
    resp = client.post(
        "/api/assistant/message",
        json={"message": "Compara todos los escenarios de rehabilitación", "usar_ia": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["needs_more_info"] is True
    assert len(data["missing_fields"]) >= 1


def test_t2_f4_optimizer_with_habitabilidad_active_preserves_habitabilidad(client):
    r1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Unifamiliar 110 m2 zona D letra F Navarra con reforma interior de habitabilidad y SATE",
            "usar_ia": False,
        },
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Compara escenarios", "usar_ia": False},
    )
    assert r2.status_code == 200
    comp = r2.json()["scenario_comparison"]
    assert comp is not None
    assert len(comp["escenarios"]) == 6
    partidas = build_default_partidas(110.0, "unifamiliar")
    for p in partidas:
        p.activa = p.id in {"habitabilidad_reforma", "envolvente_sate"}
    expected = optimize_scenarios(
        SimulationInput(
            superficie_m2=110.0,
            zona_climatica="D",
            tipo_vivienda="unifamiliar",
            letra_actual="F",
            regimen_territorial="navarra_foral",
            partidas=partidas,
        )
    )
    got_solo = next(e for e in comp["escenarios"] if e["id"] == "solo_envolvente")
    exp_solo = next(e for e in expected.escenarios if e.id == "solo_envolvente")
    assert got_solo["inversion_total"] >= exp_solo.inversion_total - 50.0


def test_t2_f4_optimizer_all_measures_already_active_still_returns_6_scenarios(client):
    r1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Unifamiliar 140 m2 zona E letra G rural con SATE, cubierta, ventanas, aerotermia, recuperador y fotovoltaica",
            "usar_ia": False,
        },
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Compara escenarios", "usar_ia": False},
    )
    assert r2.status_code == 200
    comp = r2.json()["scenario_comparison"]
    assert comp is not None
    assert len(comp["escenarios"]) == 6


def test_t2_f4_optimizer_with_loan_financing_mentioned(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Compara escenarios para 120 m2 unifamiliar zona D letra F en régimen España general financiado al 80% a 10 años",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    params = data["collected_params"]
    assert params.get("financiado_pct") == 80.0
    assert params.get("plazo_prestamo_anos") == 10
    comp = data["scenario_comparison"]
    assert comp is not None
    assert len(comp["escenarios"]) == 6
    for sc in comp["escenarios"]:
        assert math.isfinite(sc["inversion_total"])
        assert math.isfinite(sc["liquidez_puente_requerida"])
        assert math.isfinite(sc["van_con_ayudas"])
    expected_financed = optimize_scenarios(
        SimulationInput(
            superficie_m2=120.0,
            zona_climatica="D",
            tipo_vivienda="unifamiliar",
            letra_actual="F",
            regimen_territorial="espana_general",
            financiado_pct=80.0,
            plazo_prestamo_anos=10,
            partidas=build_default_partidas(120.0, "unifamiliar"),
        )
    )
    got_int = next(e for e in comp["escenarios"] if e["id"] == "integral_energetica")
    exp_int = next(e for e in expected_financed.escenarios if e.id == "integral_energetica")
    assert abs(got_int["liquidez_puente_requerida"] - exp_int.liquidez_puente_requerida) <= max(
        5.0, exp_int.liquidez_puente_requerida * 0.01
    )


def test_t2_f4_optimizer_zone_a_letra_b_no_payback_crash(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Compara escenarios para piso 60 m2 en zona A con letra B en régimen España general",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    comp = resp.json()["scenario_comparison"]
    assert comp is not None
    assert len(comp["escenarios"]) == 6


# ---------------------------------------------------------------------------
# F5 Edge Cases: Cadastral Lookup Boundaries (5 tests)
# ---------------------------------------------------------------------------


def test_t2_f5_ref_normalization_lowercase_and_whitespace(client, mock_catastro):
    from simulador.catastro import consultar_referencia_catastral

    xml_ok = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<consulta_dnp xmlns="http://www.catastro.meh.es/">'
        "<bico><bi><dt><np>NAVARRA</np><nm>SANTACARA</nm></dt>"
        "<debi><luso>Residencial</luso><sfc>142</sfc></debi></bi></bico>"
        "</consulta_dnp>"
    )
    direct = consultar_referencia_catastral("  9872023vh5797s0001wx  ", fetcher=lambda _u: xml_ok)
    assert direct["referencia"] == "9872023VH5797S0001WX"
    assert direct["valida"] is True
    assert direct["encontrado"] is True

    mock_catastro.set_sec("9872023VH5797S0001WX", superficie_m2=142.0)
    chat = client.post(
        "/api/assistant/message",
        json={"message": "Consulta ref 9872023 vh5797s 0001wx", "usar_ia": False},
    )
    assert chat.status_code == 200
    cat_res = chat.json()["catastro_result"]
    assert cat_res is not None
    assert cat_res["referencia"] == "9872023VH5797S0001WX"
    assert cat_res["valida"] is True


def test_t2_f5_invalid_cadastral_ref_formats_rejected(client):
    from simulador.catastro import consultar_referencia_catastral

    for bad_ref in ("12345", "9872023VH5797S0", "9872023VH5797S0001W!", ""):
        v = validar_referencia_catastral(bad_ref)
        assert v["valida"] is False
        c = consultar_referencia_catastral(bad_ref, fetcher=lambda _u: "<xml/>")
        assert c["valida"] is False
        assert c["encontrado"] is False

    chat = client.post(
        "/api/assistant/message",
        json={"message": "Mi referencia catastral es 9872023VH5797S0001W!", "usar_ia": False},
    )
    assert chat.status_code == 200
    data = chat.json()
    cat_res = data.get("catastro_result")
    assert cat_res is None or (cat_res["valida"] is False and cat_res["encontrado"] is False)
    assert data["collected_params"].get("superficie_m2") is None


def test_t2_f5_sec_timeout_returns_graceful_not_found(client, mock_catastro):
    from simulador.catastro import consultar_referencia_catastral

    def _timeout_fetcher(_url: str) -> str:
        raise httpx.TimeoutException("timeout")

    res = consultar_referencia_catastral("9872023VH5797S0001WX", fetcher=_timeout_fetcher)
    assert res["encontrado"] is False
    assert res["superficie_m2"] is None
    assert res["mensaje"]

    mock_catastro.set_sec("9872023VH5797S0001WX", exc=httpx.TimeoutException("timeout"))
    chat = client.post(
        "/api/assistant/message",
        json={"message": "Consulta referencia catastral 9872023VH5797S0001WX", "usar_ia": False},
    )
    assert chat.status_code == 200
    data = chat.json()
    assert data["catastro_result"]["encontrado"] is False
    assert data["collected_params"].get("superficie_m2") is None


def test_t2_f5_sec_http_500_or_not_found_xml_html_graceful(client, mock_catastro):
    from simulador.catastro import consultar_referencia_catastral

    not_found_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<consulta_dnp xmlns="http://www.catastro.meh.es/">'
        "<lerr><err><cod>43</cod><des>No existe referencia</des></err></lerr>"
        "</consulta_dnp>"
    )
    res = consultar_referencia_catastral("9872023VH5797S0001WX", fetcher=lambda _u: not_found_xml)
    assert res["encontrado"] is False
    assert res["superficie_m2"] is None

    mock_catastro.set_sec("9872023VH5797S0001WX", status_code=500, xml="Internal Server Error")
    chat = client.post(
        "/api/assistant/message",
        json={"message": "Referencia catastral 9872023VH5797S0001WX", "usar_ia": False},
    )
    assert chat.status_code == 200
    data = chat.json()
    assert data["catastro_result"]["encontrado"] is False
    assert data["needs_more_info"] is True


def test_t2_f5_navarra_timeout_and_out_of_range_surface_ignored(client, mock_catastro):
    mock_catastro.set_navarra(220, 7, 1097, exc=httpx.TimeoutException("navarra timeout"))
    r_timeout = client.post(
        "/api/assistant/message",
        json={"message": "Catastro de Navarra municipio 220, polígono 7, parcela 1097", "usar_ia": False},
    )
    assert r_timeout.status_code == 200
    assert r_timeout.json()["catastro_result"]["encontrado"] is False

    for bogus_html in (
        "<table><tr><td>Superficie Construida</td><td>0,5 m²</td></tr></table>",
        "<table><tr><td>Superficie Construida</td><td>999999 m²</td></tr></table>",
    ):
        mock_catastro.set_navarra(220, 7, 1097, html=bogus_html)
        r_bogus = client.post(
            "/api/assistant/message",
            json={"message": "Catastro de Navarra municipio 220, polígono 7, parcela 1097", "usar_ia": False},
        )
        assert r_bogus.status_code == 200
        d_bogus = r_bogus.json()
        assert d_bogus["catastro_result"]["encontrado"] is False
        assert d_bogus["collected_params"].get("superficie_m2") is None
