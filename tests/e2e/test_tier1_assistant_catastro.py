from __future__ import annotations

import httpx

from simulador import optimize_scenarios, run_simulation
from simulador.catalog import build_default_partidas
from simulador.models import SimulationInput


# ---------------------------------------------------------------------------
# F2: Multi-Turn Conversational NLU & Slot Filling (5 tests)
# ---------------------------------------------------------------------------


def test_t1_f2_incomplete_greeting_requests_missing_fields(client):
    resp = client.post(
        "/api/assistant/message",
        json={"message": "Hola, quiero rehabilitar mi casa y pedir subvenciones", "usar_ia": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data["session_id"], str) and len(data["session_id"]) >= 8
    assert data["needs_more_info"] is True
    assert isinstance(data["missing_fields"], list) and len(data["missing_fields"]) >= 1
    assert data["preliminary_estimate"] is None
    assert isinstance(data["reply"], str) and len(data["reply"].strip()) > 10


def test_t1_f2_three_turn_slot_filling_completes_estimate(client):
    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Tengo una vivienda unifamiliar de 130 m2 en zona D", "usar_ia": False},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    sid = d1["session_id"]
    assert d1["collected_params"].get("superficie_m2") == 130.0
    assert d1["collected_params"].get("tipo_vivienda") == "unifamiliar"
    assert d1["collected_params"].get("zona_climatica") == "D"
    assert d1["needs_more_info"] is True

    r2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Tiene calificación energética F y está en un pueblo rural (reto demográfico)",
            "usar_ia": False,
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["session_id"] == sid
    assert d2["collected_params"].get("letra_actual") == "F"
    assert d2["collected_params"].get("regimen_territorial") == "rural_reto_demografico"

    r3 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Quiero poner SATE en fachada, cambiar ventanas y poner aerotermia",
            "usar_ia": False,
        },
    )
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["session_id"] == sid
    assert d3["needs_more_info"] is False
    assert d3["missing_fields"] == []
    assert d3["preliminary_estimate"] is not None
    assert d3["preliminary_estimate"]["inversion_total"] > 0
    assert d3["report_unlocked"] is False


def test_t1_f2_session_persistence_get_history(client):
    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Tengo un piso de 90 m2 en zona C", "usar_ia": False},
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Tiene letra E en España general con ventanas", "usar_ia": False},
    )
    assert r2.status_code == 200

    r_hist = client.get(f"/api/assistant/sessions/{sid}")
    assert r_hist.status_code == 200
    hist = r_hist.json()
    assert hist["session_id"] == sid
    assert hist["report_unlocked"] is False

    msgs = hist.get("messages") or hist.get("mensajes") or hist.get("history")
    assert isinstance(msgs, list) and len(msgs) >= 4
    assert hist.get("collected_params") is not None


def test_t1_f2_single_turn_complete_prompt_skips_extra_turns(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Piso de 95 m2 en zona climática C, letra E, régimen España general, quiero ventanas eficientes y aerotermia",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["needs_more_info"] is False
    assert data["collected_params"].get("superficie_m2") == 95.0
    assert data["collected_params"].get("tipo_vivienda") == "piso"
    assert data["collected_params"].get("zona_climatica") == "C"
    assert data["collected_params"].get("letra_actual") == "E"
    assert data["preliminary_estimate"] is not None


def test_t1_f2_slot_override_in_followup_turn_recalculates(client):
    r1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Casa unifamiliar de 120 m2, zona D, letra F, rural reto demográfico, SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert r1.status_code == 200
    d1 = r1.json()
    sid = d1["session_id"]
    inv1 = d1["preliminary_estimate"]["inversion_total"]

    r2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "En realidad son 160 m2 y añado placas solares fotovoltaicas",
            "usar_ia": False,
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["collected_params"].get("superficie_m2") == 160.0
    assert d2["preliminary_estimate"]["inversion_total"] > inv1


# ---------------------------------------------------------------------------
# F3: Engine-Backed Subsidies & Catalog/Req Q&A (5 tests)
# ---------------------------------------------------------------------------


def test_t1_f3_preliminary_estimate_matches_engine_rural_unifamiliar(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": (
                "Vivienda unifamiliar de 120 m2, zona climática D, letra F, "
                "régimen rural reto demográfico, quiero SATE en fachada, aislamiento de cubierta, "
                "ventanas eficientes, aerotermia y fotovoltaica."
            ),
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    est = resp.json()["preliminary_estimate"]
    assert est is not None

    partidas = build_default_partidas(120.0, "unifamiliar")
    for p in partidas:
        p.activa = p.id in {
            "envolvente_sate",
            "cubierta_aislamiento",
            "ventanas_eficientes",
            "aerotermia",
            "fotovoltaica",
        }
    expected = run_simulation(
        SimulationInput(
            superficie_m2=120.0,
            zona_climatica="D",
            tipo_vivienda="unifamiliar",
            letra_actual="F",
            regimen_territorial="rural_reto_demografico",
            partidas=partidas,
        )
    )

    assert est["letra_actual"] == "F"
    assert est["letra_estimada"] == expected.letra_estimada
    assert abs(est["inversion_total"] - expected.inversion_total) <= max(5.0, expected.inversion_total * 0.01)
    assert abs(est["ayudas_y_fiscales_total"] - expected.ayudas_y_fiscales_total) <= max(
        5.0, expected.ayudas_y_fiscales_total * 0.01
    )
    assert abs(est["inversion_neta_propietario"] - expected.inversion_neta_propietario) <= max(
        5.0, expected.inversion_neta_propietario * 0.01
    )
    assert abs(est["ahorro_epnr_pct"] - expected.ahorro_epnr_pct) <= 0.5


def test_t1_f3_preliminary_estimate_matches_engine_piso_espana_general(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Piso de 85 m2 en zona C, letra E, régimen España general, sustituir ventanas y poner aerotermia",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    est = resp.json()["preliminary_estimate"]
    assert est is not None

    partidas = build_default_partidas(85.0, "piso")
    for p in partidas:
        p.activa = p.id in {"ventanas_eficientes", "aerotermia"}
    expected = run_simulation(
        SimulationInput(
            superficie_m2=85.0,
            zona_climatica="C",
            tipo_vivienda="piso",
            letra_actual="E",
            regimen_territorial="espana_general",
            partidas=partidas,
        )
    )

    assert est["letra_actual"] == "E"
    assert est["ayudas_y_fiscales_total"] > 0
    assert est["inversion_neta_propietario"] < est["inversion_total"]
    assert abs(est["inversion_total"] - expected.inversion_total) <= max(5.0, expected.inversion_total * 0.01)
    assert abs(est["ayudas_y_fiscales_total"] - expected.ayudas_y_fiscales_total) <= max(
        5.0, expected.ayudas_y_fiscales_total * 0.01
    )


def test_t1_f3_catalog_qa_lists_available_measures(client):
    resp = client.post(
        "/api/assistant/message",
        json={"message": "¿Qué medidas o partidas de obra incluye el simulador?", "usar_ia": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] in ("consulta_catalogo", "ayuda")
    lower = data["reply"].lower()
    for term in ("sate", "cubierta", "ventanas", "aerotermia", "fotovoltaica"):
        assert term in lower, f"Expected catalog Q&A reply to mention {term}"


def test_t1_f3_subsidy_requirements_qa_irpf_cae_epnr(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "¿Qué requisitos de ahorro EPNR necesito para las subvenciones y cómo funciona el IRPF y los CAEs?",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] in ("consulta_catalogo", "ayuda")
    lower = data["reply"].lower()
    assert "30" in lower and ("45" in lower or "60" in lower)
    assert "irpf" in lower
    assert "cae" in lower


def test_t1_f3_preliminary_estimate_does_not_leak_full_report_details(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Unifamiliar 120 m2, zona D, letra F, rural reto demográfico, SATE, ventanas y aerotermia",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["report_unlocked"] is False
    assert data["report_price_cents"] == 1900
    assert data["report_currency"] == "eur"
    assert "flujo_caja" not in data
    assert "checklist_tramites" not in data


# ---------------------------------------------------------------------------
# F4: Scenario Comparison & Optimization in Chat (5 tests)
# ---------------------------------------------------------------------------


def test_t1_f4_compare_scenarios_direct_prompt(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Compara escenarios para una casa unifamiliar de 120 m2, zona D, letra F, en Navarra foral",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] == "comparar_escenarios"
    comp = data["scenario_comparison"]
    assert comp is not None
    assert len(comp["escenarios"]) == 6
    ids = {e["id"] for e in comp["escenarios"]}
    assert {
        "escenario_actual",
        "solo_envolvente",
        "fachada_mas_aerotermia",
        "integral_energetica",
        "integral_mas_fv",
        "maxima_eficiencia_vrc",
    } == ids

    expected = optimize_scenarios(
        SimulationInput(
            superficie_m2=120.0,
            zona_climatica="D",
            tipo_vivienda="unifamiliar",
            letra_actual="F",
            regimen_territorial="navarra_foral",
            partidas=build_default_partidas(120.0, "unifamiliar"),
        )
    )
    assert comp["optimo_van_id"] == expected.optimo_van_id
    assert comp["optimo_cobertura_id"] == expected.optimo_cobertura_id


def test_t1_f4_followup_optimization_after_simulation(client):
    r1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Unifamiliar 120 m2, zona D, letra F, régimen rural reto demográfico, SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "¿Qué paquete alternativo me conviene más por payback y VAN?", "usar_ia": False},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    comp = d2["scenario_comparison"]
    assert comp is not None
    assert comp["optimo_payback_id"] is not None
    assert comp["optimo_van_id"] is not None
    assert len(d2["reply"].strip()) > 30


def test_t1_f4_optimizer_identifies_max_subsidy_coverage(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Compara escenarios y dime cuál consigue máxima cobertura de subvención para 150 m2 unifamiliar zona E letra G rural",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    comp = resp.json()["scenario_comparison"]
    assert comp is not None

    expected = optimize_scenarios(
        SimulationInput(
            superficie_m2=150.0,
            zona_climatica="E",
            tipo_vivienda="unifamiliar",
            letra_actual="G",
            regimen_territorial="rural_reto_demografico",
            partidas=build_default_partidas(150.0, "unifamiliar"),
        )
    )
    assert comp["optimo_cobertura_id"] == expected.optimo_cobertura_id
    best_cov = max(e["cobertura_ayudas_pct"] for e in comp["escenarios"])
    assert best_cov > 0


def test_t1_f4_compare_two_specific_measures_sate_vs_integral_fv(client):
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Compara solo envolvente frente a integral energética con fotovoltaica para una casa de 110 m2 en zona D letra F en régimen España general",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    comp = resp.json()["scenario_comparison"]
    assert comp is not None
    by_id = {e["id"]: e for e in comp["escenarios"]}
    assert by_id["integral_mas_fv"]["ahorro_epnr_pct"] > by_id["solo_envolvente"]["ahorro_epnr_pct"]
    assert by_id["integral_mas_fv"]["inversion_total"] > by_id["solo_envolvente"]["inversion_total"]


def test_t1_f4_optimization_preserves_user_climate_and_regime(client):
    r1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Piso 90 m2 zona B letra E régimen España general ventanas y aerotermia",
            "usar_ia": False,
        },
    )
    assert r1.status_code == 200
    sid = r1.json()["session_id"]

    r2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Optimiza los escenarios manteniendo mis datos", "usar_ia": False},
    )
    assert r2.status_code == 200
    comp = r2.json()["scenario_comparison"]
    assert comp is not None

    expected = optimize_scenarios(
        SimulationInput(
            superficie_m2=90.0,
            zona_climatica="B",
            tipo_vivienda="piso",
            letra_actual="E",
            regimen_territorial="espana_general",
            partidas=build_default_partidas(90.0, "piso"),
        )
    )
    got_solo = next(e for e in comp["escenarios"] if e["id"] == "solo_envolvente")
    exp_solo = next(e for e in expected.escenarios if e.id == "solo_envolvente")
    assert abs(got_solo["inversion_total"] - exp_solo.inversion_total) <= max(5.0, exp_solo.inversion_total * 0.01)
    assert abs(got_solo["subvenciones_total"] - exp_solo.subvenciones_total) <= max(5.0, exp_solo.subvenciones_total * 0.01)


# ---------------------------------------------------------------------------
# F5: Cadastral Queries in Chat — SEC & Navarra (5 tests)
# ---------------------------------------------------------------------------


def test_t1_f5_direct_sec_20char_lookup_contract():
    from simulador.catastro import consultar_referencia_catastral

    xml_20 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<consulta_dnp xmlns="http://www.catastro.meh.es/">'
        "<bico><bi>"
        "<idbi><rc><pc1>9872023</pc1><pc2>VH5797S</pc2><car>0001</car><cc1>W</cc1><cc2>X</cc2></rc></idbi>"
        "<dt><np>NAVARRA</np><nm>SANTACARA</nm></dt>"
        "<debi><luso>Residencial</luso><sfc>142</sfc></debi>"
        "</bi></bico></consulta_dnp>"
    )
    res = consultar_referencia_catastral("9872023VH5797S0001WX", fetcher=lambda _url: xml_20)
    assert res["referencia"] == "9872023VH5797S0001WX"
    assert res["valida"] is True
    assert res["encontrado"] is True
    assert res["superficie_m2"] == 142.0
    assert res["uso"]
    assert res["municipio"]
    assert res["provincia"]
    assert res["fuente"]
    assert res["mensaje"]


def test_t1_f5_direct_sec_14char_parcel_lookup_contract():
    from simulador.catastro import consultar_referencia_catastral

    xml_14 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<consulta_dnp xmlns="http://www.catastro.meh.es/">'
        "<bico><bi>"
        "<idbi><rc><pc1>9872023</pc1><pc2>VH5797S</pc2></rc></idbi>"
        "<dt><np>MADRID</np><nm>MADRID</nm></dt>"
        "<debi><luso>Residencial</luso><sfc>210</sfc></debi>"
        "</bi></bico></consulta_dnp>"
    )
    res = consultar_referencia_catastral("9872023VH5797S", fetcher=lambda _url: xml_14)
    assert res["valida"] is True
    assert "14" in res["tipo"] or "parcela" in res["tipo"].lower()
    assert res["encontrado"] is True
    assert res["superficie_m2"] == 210.0


def test_t1_f5_chat_sec_20char_populates_surface_and_simulates(client, mock_catastro):
    mock_catastro.set_sec("9872023VH5797S0001WX", superficie_m2=142.0, uso="Residencial", municipio="SANTACARA")
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Mi referencia catastral es 9872023VH5797S0001WX, es una casa unifamiliar en zona D letra F régimen Navarra con SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["catastro_result"] is not None
    assert data["catastro_result"]["encontrado"] is True
    assert data["catastro_result"]["superficie_m2"] == 142.0
    assert data["collected_params"].get("superficie_m2") == 142.0
    assert data["preliminary_estimate"] is not None


def test_t1_f5_chat_navarra_parcel_populates_surface(client, mock_catastro):
    mock_catastro.set_navarra(220, 7, 1097, superficie_str="168,00 m²")
    resp = client.post(
        "/api/assistant/message",
        json={
            "message": "Consulta en Catastro de Navarra municipio 220, polígono 7, parcela 1097",
            "usar_ia": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["catastro_result"] is not None
    assert data["catastro_result"]["encontrado"] is True
    assert data["catastro_result"]["superficie_m2"] == 168.0
    assert data["collected_params"].get("superficie_m2") == 168.0


def test_t1_f5_chat_cadastral_query_first_then_followup_measures(client, mock_catastro):
    mock_catastro.set_sec("9872023VH5797S0001WX", superficie_m2=115.0)
    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Consulta mi referencia catastral 9872023VH5797S0001WX", "usar_ia": False},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    sid = d1["session_id"]
    assert d1["catastro_result"]["superficie_m2"] == 115.0
    assert d1["collected_params"].get("superficie_m2") == 115.0

    r2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Es un piso en zona C letra E régimen España general y quiero ventanas y aerotermia",
            "usar_ia": False,
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["collected_params"].get("superficie_m2") == 115.0
    assert d2["preliminary_estimate"] is not None
    assert d2["preliminary_estimate"]["inversion_total"] > 0
