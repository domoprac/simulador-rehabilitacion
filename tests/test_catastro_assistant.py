from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from api.assistant import get_catastro_fetcher
from api.db import init_db
from api.main import app
from api.payments import get_stripe_client
from simulador.catalog import build_default_partidas
from simulador.catastro import (
    consultar_referencia_catastral,
    consultar_superficie_navarra,
    validar_referencia_catastral,
)
from simulador.engine import run_simulation
from simulador.models import SimulationInput


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "catastro_assistant_test.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.delenv("SIMULADOR_DB_PATH", raising=False)
    monkeypatch.setenv("AUTH_SECRET", "test-auth-secret-catastro-m2")
    monkeypatch.setenv("REPORT_PRICE_CENTS", "1900")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_mock")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    init_db(db_file)
    try:
        yield db_file
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def client(isolated_env):
    with TestClient(app) as test_client:
        yield test_client


def test_consultar_referencia_catastral_sec_xml_and_json_mocked():
    called_urls: list[str] = []

    sec_xml_20 = """<?xml version="1.0" encoding="utf-8"?>
    <consulta_dnprc xmlns="http://www.catastro.meh.es/">
      <control><cudnp>1</cudnp><cuerr>0</cuerr></control>
      <bico>
        <bi>
          <dt><np>NAVARRA</np><nm>SANTACARA</nm></dt>
          <debi><luso>Residencial</luso><sfc>138,50</sfc></debi>
        </bi>
      </bico>
    </consulta_dnprc>"""

    def xml_fetcher(url: str) -> str:
        called_urls.append(url)
        return sec_xml_20

    res_xml = consultar_referencia_catastral("9872023vh5797s0001wx", fetcher=xml_fetcher)
    assert res_xml["referencia"] == "9872023VH5797S0001WX"
    assert res_xml["valida"] is True
    assert res_xml["tipo"] == "Inmueble (20 caracteres)"
    assert res_xml["encontrado"] is True
    assert res_xml["superficie_m2"] == 138.5
    assert res_xml["uso"] == "Residencial"
    assert res_xml["municipio"] == "SANTACARA"
    assert res_xml["provincia"] == "NAVARRA"
    assert res_xml["fuente"] == "Sede Electrónica del Catastro (SEC)"
    assert len(called_urls) == 1

    # Parcela 14 caracteres con múltiples unidades <bi>
    sec_xml_14 = """<consulta_dnprc>
      <lbi>
        <bi><dt><np>BURGOS</np><nm>ARANDA DE DUERO</nm></dt><debi><luso>Residencial</luso><sfc>75</sfc></debi></bi>
        <bi><dt><np>BURGOS</np><nm>ARANDA DE DUERO</nm></dt><debi><luso>Residencial</luso><sfc>65,5</sfc></debi></bi>
      </lbi>
    </consulta_dnprc>"""
    res_14 = consultar_referencia_catastral("9872023VH5797S", fetcher=lambda _url: sec_xml_14)
    assert res_14["valida"] is True
    assert res_14["tipo"] == "Parcela (14 caracteres)"
    assert res_14["encontrado"] is True
    assert res_14["superficie_m2"] == 140.5
    assert res_14["provincia"] == "BURGOS"

    # Respuesta JSON con httpx.MockTransport
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "encontrado": True,
                "superficie_m2": 112.0,
                "uso": "Vivienda",
                "municipio": "MADRID",
                "provincia": "MADRID",
            },
        )
    )
    res_json = consultar_referencia_catastral("1234567VK4713N0001AB", fetcher=transport)
    assert res_json["encontrado"] is True
    assert res_json["superficie_m2"] == 112.0
    assert res_json["municipio"] == "MADRID"

    # Referencia inválida -> no realiza ninguna llamada de red
    called_urls.clear()
    res_invalid = consultar_referencia_catastral("NO-VALIDA-123", fetcher=xml_fetcher)
    assert res_invalid["valida"] is False
    assert res_invalid["encontrado"] is False
    assert res_invalid["superficie_m2"] is None
    assert called_urls == []


def test_consultar_referencia_catastral_offline_and_not_found_graceful():
    sec_err_xml = """<consulta_dnprc>
      <control><cuerr>1</cuerr></control>
      <lerr><err><cod>43</cod><des>La referencia catastral no existe</des></err></lerr>
    </consulta_dnprc>"""
    res_not_found = consultar_referencia_catastral(
        "9872023VH5797S0001WX",
        fetcher=lambda _url: sec_err_xml,
    )
    assert res_not_found["valida"] is True
    assert res_not_found["encontrado"] is False
    assert res_not_found["superficie_m2"] is None
    assert "no existe" in res_not_found["mensaje"].lower()

    def failing_fetcher(_url: str):
        raise httpx.ConnectError("Sin conexión de red")

    res_offline = consultar_referencia_catastral("9872023VH5797S0001WX", fetcher=failing_fetcher)
    assert res_offline["valida"] is True
    assert res_offline["encontrado"] is False
    assert res_offline["superficie_m2"] is None
    assert "no disponible" in res_offline["mensaje"].lower()


def test_consultar_superficie_navarra_mocked_and_backward_compat(monkeypatch):
    html_ok = """
    <html><body><table>
      <tr><td>Uso principal</td><td>Vivienda</td></tr>
      <tr><td>Superficie Construida Total</td><td>142,35 m²</td></tr>
    </table></body></html>
    """
    res_ok = consultar_superficie_navarra(220, 3, 45, fetcher=lambda _u: html_ok)
    assert res_ok["encontrado"] is True
    assert res_ok["superficie_m2"] == 142.35
    assert res_ok["fuente"] == "Catastro de Navarra (Tracasa)"

    # Verificar compatibilidad de llamada con 3 argumentos posicionales (sin pasar fetcher)
    real_client_cls = httpx.Client

    def fake_client(*_args, **_kwargs):
        transport = httpx.MockTransport(lambda _req: httpx.Response(200, text=html_ok))
        return real_client_cls(transport=transport)

    monkeypatch.setattr("simulador.catastro.httpx.Client", fake_client)
    res_3args = consultar_superficie_navarra(220, 3, 45)
    assert res_3args["encontrado"] is True
    assert res_3args["superficie_m2"] == 142.35

    # Error de red devuelve encontrado=False sin inventar superficie
    def broken_fetcher(_url: str):
        raise httpx.ReadTimeout("Timeout")

    res_err = consultar_superficie_navarra(220, 3, 45, fetcher=broken_fetcher)
    assert res_err["encontrado"] is False
    assert res_err["superficie_m2"] is None
    assert validar_referencia_catastral("9872023VH5797S0001WX")["valida"] is True


def test_assistant_chat_with_sec_ref_updates_surface_and_estimate(client: TestClient):
    sec_xml = """<consulta_dnprc><bico><bi>
      <dt><np>NAVARRA</np><nm>SANTACARA</nm></dt>
      <debi><luso>Residencial</luso><sfc>145,00</sfc></debi>
    </bi></bico></consulta_dnprc>"""

    calls: list[str] = []

    def mock_catastro(url: str) -> str:
        calls.append(url)
        return sec_xml

    app.dependency_overrides[get_catastro_fetcher] = lambda: mock_catastro

    # Una palabra española de 14 letras ("REHABILITACION") NO debe disparar consulta catastral
    r_word = client.post(
        "/api/assistant/message",
        json={"message": "Quiero información sobre REHABILITACION y requisitos"},
    )
    assert r_word.status_code == 200
    assert r_word.json()["catastro_result"] is None
    assert calls == []

    # Mensaje con referencia catastral real + tipo + medidas -> consulta SEC + calcula estimación
    r_ref = client.post(
        "/api/assistant/message",
        json={
            "message": (
                "Calcula ayudas para mi vivienda unifamiliar con referencia catastral "
                "9872023VH5797S0001WX, quiero SATE, ventanas y aerotermia."
            )
        },
    )
    assert r_ref.status_code == 200, r_ref.text
    body = r_ref.json()
    assert len(calls) == 1
    assert body["intent"] == "estimacion_preliminar"
    assert body["needs_more_info"] is False
    assert body["catastro_result"]["encontrado"] is True
    assert body["catastro_result"]["superficie_m2"] == 145.0
    assert body["collected_params"]["superficie_m2"] == 145.0
    assert body["collected_params"]["regimen_territorial"] == "navarra_foral"
    assert body["collected_params"]["zona_climatica"] == "D"

    partidas = build_default_partidas(145.0, "unifamiliar")
    for p in partidas:
        p.activa = p.id in {"envolvente_sate", "ventanas_eficientes", "aerotermia"}
    expected = run_simulation(
        SimulationInput(
            superficie_m2=145.0,
            tipo_vivienda="unifamiliar",
            zona_climatica="D",
            regimen_territorial="navarra_foral",
            referencia_catastral="9872023VH5797S0001WX",
            partidas=partidas,
        )
    )
    est = body["preliminary_estimate"]
    assert est["inversion_total"] == expected.inversion_total
    assert est["ayudas_y_fiscales_total"] == expected.ayudas_y_fiscales_total
    assert est["inversion_neta_propietario"] == expected.inversion_neta_propietario
    assert est["ahorro_epnr_pct"] == expected.ahorro_epnr_pct
    assert est["letra_estimada"] == expected.letra_estimada


def test_assistant_chat_with_navarra_parcel_and_error_fallback(client: TestClient):
    navarra_html = "<table><tr><td>Superficie Construida</td><td>128,40 m²</td></tr></table>"
    app.dependency_overrides[get_catastro_fetcher] = lambda: (lambda _url: navarra_html)

    # Turno 1: Parcela Navarra (sin tipo ni medidas aún)
    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Consulta la parcela municipio 220 polígono 3 parcela 45"},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["intent"] == "consulta_catastro"
    assert b1["catastro_result"]["encontrado"] is True
    assert b1["catastro_result"]["superficie_m2"] == 128.4
    assert b1["collected_params"]["superficie_m2"] == 128.4
    assert b1["collected_params"]["regimen_territorial"] == "navarra_foral"
    assert b1["needs_more_info"] is True
    assert "tipo_vivienda" in b1["missing_fields"]
    assert "medidas" in b1["missing_fields"]

    # Turno 2: completar datos restantes y obtener estimación con la superficie catastral
    r2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": b1["session_id"],
            "message": "Es una casa unifamiliar y quiero SATE y aerotermia",
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["intent"] == "estimacion_preliminar"
    assert b2["needs_more_info"] is False
    assert b2["preliminary_estimate"]["inversion_total"] > 0

    # Registrar usuario + simular pago Stripe para comprobar que el informe desbloqueado incluye catastro
    reg = client.post(
        "/api/auth/register",
        json={"email": "navarra@example.com", "password": "Password123!", "nombre": "Iñaki"},
    )
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    stripe_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "id": "cs_test_cat_1",
                "url": "https://checkout.stripe.test/pay/cs_test_cat_1",
                "payment_intent": "pi_test_cat_1",
                "payment_status": "paid",
                "status": "complete",
            },
        )
    )
    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test",
        transport=stripe_transport,
    )

    chk = client.post("/api/payments/checkout", json={"session_id": b1["session_id"]}, headers=headers)
    assert chk.status_code == 200
    conf = client.post(
        "/api/payments/confirm",
        json={"order_id": chk.json()["order_id"]},
        headers=headers,
    )
    assert conf.status_code == 200

    rep = client.get(f"/api/assistant/sessions/{b1['session_id']}/report", headers=headers)
    assert rep.status_code == 200
    rep_json = rep.json()
    assert rep_json["catastro"]["encontrado"] is True
    assert rep_json["catastro"]["superficie_m2"] == 128.4

    # Fallback ante fallo de red en consulta catastral + recuperación manual
    def raise_connect(_url: str):
        raise httpx.ConnectError("Offline")

    app.dependency_overrides[get_catastro_fetcher] = lambda: raise_connect
    r_err = client.post(
        "/api/assistant/message",
        json={"message": "Mi referencia catastral es 9872023VH5797S0001WX"},
    )
    assert r_err.status_code == 200
    b_err = r_err.json()
    assert b_err["intent"] == "consulta_catastro"
    assert b_err["catastro_result"]["encontrado"] is False
    assert b_err["catastro_result"]["superficie_m2"] is None
    assert "superficie_m2" in b_err["missing_fields"]

    r_manual = client.post(
        "/api/assistant/message",
        json={
            "session_id": b_err["session_id"],
            "message": "Tiene 115 m2, es un piso en Madrid con ventanas y aerotermia",
        },
    )
    assert r_manual.status_code == 200
    b_manual = r_manual.json()
    assert b_manual["intent"] == "estimacion_preliminar"
    assert b_manual["collected_params"]["superficie_m2"] == 115.0
    assert b_manual["preliminary_estimate"]["inversion_total"] > 0


def test_multiturn_catastro_followup_regime_toggles_and_midsession_qa(client: TestClient):
    sec_xml = """<consulta_dnprc><bico><bi>
      <dt><np>VALENCIA</np><nm>VALENCIA</nm></dt>
      <debi><luso>Residencial</luso><sfc>115,00</sfc></debi>
    </bi></bico></consulta_dnprc>"""
    app.dependency_overrides[get_catastro_fetcher] = lambda: (lambda _url: sec_xml)

    # Turno 1: consulta catastral sola
    r1 = client.post(
        "/api/assistant/message",
        json={"message": "Consulta mi referencia catastral 9872023VH5797S0001WX", "usar_ia": False},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    sid = b1["session_id"]
    assert b1["intent"] == "consulta_catastro"
    assert b1["collected_params"]["superficie_m2"] == 115.0
    assert b1["needs_more_info"] is True

    # Turno 2: Q&A genuina a mitad de sesión no debe perder superficie ni redirigirse a simulación
    r_qa_mid = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "¿Qué es el CAE y qué partidas hay?", "usar_ia": False},
    )
    assert r_qa_mid.status_code == 200
    b_qa_mid = r_qa_mid.json()
    assert b_qa_mid["intent"] == "consulta_catalogo"
    assert b_qa_mid["preliminary_estimate"] is None
    assert b_qa_mid["collected_params"]["superficie_m2"] == 115.0

    # Turno 3: seguimiento con "régimen España general" (sin repetir m2) -> debe simular
    r2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Es un piso en zona C letra E régimen España general y quiero ventanas y aerotermia",
            "usar_ia": False,
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["intent"] == "estimacion_preliminar"
    assert b2["needs_more_info"] is False
    assert b2["collected_params"]["superficie_m2"] == 115.0
    assert b2["collected_params"]["regimen_territorial"] == "espana_general"
    assert b2["preliminary_estimate"] is not None

    partidas = build_default_partidas(115.0, "piso")
    for p in partidas:
        p.activa = p.id in {"ventanas_eficientes", "aerotermia"}
    expected_with_irpf = run_simulation(
        SimulationInput(
            superficie_m2=115.0,
            tipo_vivienda="piso",
            zona_climatica="C",
            letra_actual="E",
            regimen_territorial="espana_general",
            referencia_catastral="9872023VH5797S0001WX",
            partidas=partidas,
        )
    )
    assert b2["preliminary_estimate"]["inversion_total"] == expected_with_irpf.inversion_total
    assert b2["preliminary_estimate"]["ayudas_y_fiscales_total"] == expected_with_irpf.ayudas_y_fiscales_total

    # Turno 4: ajuste de IRPF/CAEs ("sin IRPF y con CAEs") -> recalcula en lugar de saltar a Q&A
    r3 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Sin IRPF y con CAEs", "usar_ia": False},
    )
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["intent"] == "estimacion_preliminar"
    assert b3["collected_params"]["aplicar_irpf"] is False
    assert b3["collected_params"]["aplicar_caes"] is True
    assert b3["preliminary_estimate"] is not None
    assert b3["preliminary_estimate"]["ayudas_y_fiscales_total"] < expected_with_irpf.ayudas_y_fiscales_total

    # Turno 5: pregunta explícita posterior sobre regímenes/IRPF sigue yendo a consulta_catalogo
    r_qa_end = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "¿Cómo funcionan los regímenes y la deducción del IRPF?",
            "usar_ia": False,
        },
    )
    assert r_qa_end.status_code == 200
    assert r_qa_end.json()["intent"] == "consulta_catalogo"
    assert r_qa_end.json()["preliminary_estimate"] is None


def test_spaced_bare_ref_and_prose_safety_cadastral_extraction(client: TestClient):
    from simulador.assistant import _extract_cadastral_ref

    sec_xml = """<consulta_dnprc><bico><bi>
      <dt><np>NAVARRA</np><nm>SANTACARA</nm></dt>
      <debi><luso>Residencial</luso><sfc>142,00</sfc></debi>
    </bi></bico></consulta_dnprc>"""

    calls: list[str] = []

    def mock_catastro(url: str) -> str:
        calls.append(url)
        return sec_xml

    app.dependency_overrides[get_catastro_fetcher] = lambda: mock_catastro

    # Bare "ref" con bloques separados por espacios
    r_ref = client.post(
        "/api/assistant/message",
        json={"message": "Consulta ref 9872023 vh5797s 0001wx", "usar_ia": False},
    )
    assert r_ref.status_code == 200
    b_ref = r_ref.json()
    assert b_ref["catastro_result"] is not None
    assert b_ref["catastro_result"]["referencia"] == "9872023VH5797S0001WX"
    assert b_ref["catastro_result"]["valida"] is True
    assert b_ref["catastro_result"]["superficie_m2"] == 142.0
    assert len(calls) == 1

    # Variantes con 4+2, guiones, RC y sin etiqueta
    assert _extract_cadastral_ref("Consulta ref 9872023 vh5797s 0001 wx en Madrid") == "9872023VH5797S0001WX"
    assert _extract_cadastral_ref("Consulta rc: 9872023-vh5797s-0001wx") == "9872023VH5797S0001WX"
    assert _extract_cadastral_ref("Parcela 9872023 vh5797s 0001wx") == "9872023VH5797S0001WX"

    # Seguridad frente a palabras posteriores ("casa de") y prosa ("ref de mi piso de 95 m2")
    assert _extract_cadastral_ref("Consulta ref 9872023 vh5797s casa de 120 m2") == "9872023VH5797S"
    assert _extract_cadastral_ref("Necesito ref de mi piso de 95 m2") is None
    assert _extract_cadastral_ref("Consulta ref 12345678901234") is None

    r_prose = client.post(
        "/api/assistant/message",
        json={"message": "Necesito ref de mi piso de 95 m2", "usar_ia": False},
    )
    assert r_prose.status_code == 200
    assert r_prose.json()["catastro_result"] is None
    assert r_prose.json()["collected_params"]["superficie_m2"] == 95.0
    assert len(calls) == 1

    # Cargo block validation (4-digit cargo on 20-char extension), double connector ES:, and all-digit rejection
    assert _extract_cadastral_ref("Consulta ref 9872023 vh5797s piso 95 m2") == "9872023VH5797S"
    assert _extract_cadastral_ref("ref 9872023 vh5797s casa 12") == "9872023VH5797S"
    assert _extract_cadastral_ref("9872023 vh5797s piso 95") == "9872023VH5797S"
    assert _extract_cadastral_ref("9872023 vh5797s 2024") == "9872023VH5797S"
    assert _extract_cadastral_ref("REF CATASTRAL ES: 9872 023V H579 7S00 01WX") == "9872023VH5797S0001WX"
    assert _extract_cadastral_ref("referencia 12345678901234") is None
    assert _extract_cadastral_ref("catastro 12345678901234") is None
    assert _extract_cadastral_ref("referencia catastral 12345678901234") is None

    r_piso_ref = client.post(
        "/api/assistant/message",
        json={"message": "Consulta ref 9872023 vh5797s piso 95 m2", "usar_ia": False},
    )
    assert r_piso_ref.status_code == 200
    b_piso = r_piso_ref.json()
    assert b_piso["catastro_result"]["referencia"] == "9872023VH5797S"
    assert b_piso["collected_params"]["tipo_vivienda"] == "piso"
    assert len(calls) == 2
