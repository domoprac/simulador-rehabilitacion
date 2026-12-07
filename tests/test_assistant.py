from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from api.assistant import get_catastro_fetcher, get_llm_fetcher
from api.db import init_db
from api.main import app
from api.payments import get_stripe_client
from simulador.assistant import _parse_num, build_full_report_payload, process_assistant_turn
from simulador.catalog import build_default_partidas
from simulador.engine import run_simulation
from simulador.models import SimulationInput
from simulador.optimizer import optimize_scenarios


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "assistant_test.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.delenv("SIMULADOR_DB_PATH", raising=False)
    monkeypatch.setenv("AUTH_SECRET", "test-auth-secret-assistant-m2")
    monkeypatch.setenv("SESSION_TTL_HOURS", "24")
    monkeypatch.setenv("REPORT_PRICE_CENTS", "1900")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_mock_secret")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:8000")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    init_db(db_file)
    try:
        yield db_file
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def client(isolated_env):
    with TestClient(app) as test_client:
        yield test_client


def _register_and_headers(client: TestClient, email: str, nombre: str = "Usuario") -> tuple[dict, dict[str, str]]:
    resp = client.post(
        "/api/auth/register",
        json={"email": email, "password": "Password123!", "nombre": nombre},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return data["user"], {"Authorization": f"Bearer {data['access_token']}"}


def test_multiturn_slot_filling_and_engine_parity(client: TestClient):
    # Turno 1: saludo
    r_help = client.post("/api/assistant/message", json={"message": "Hola, ¿qué puedes hacer?"})
    assert r_help.status_code == 200
    assert r_help.json()["intent"] == "ayuda"
    assert r_help.json()["needs_more_info"] is False
    sid = r_help.json()["session_id"]

    # Turno 2: pregunta incompleta -> solicita datos faltantes
    r_t2 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Quiero rehabilitar mi vivienda"},
    )
    assert r_t2.status_code == 200
    b2 = r_t2.json()
    assert b2["intent"] == "consulta_datos"
    assert b2["needs_more_info"] is True
    assert set(b2["missing_fields"]) == {"superficie_m2", "tipo_vivienda", "zona_climatica", "medidas"}
    assert b2["preliminary_estimate"] is None

    # Turno 3: aporta superficie, tipo y ciudad -> solo faltan medidas
    r_t3 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Es un piso de 95 m2 en Valencia"},
    )
    assert r_t3.status_code == 200
    b3 = r_t3.json()
    assert b3["intent"] == "consulta_datos"
    assert b3["needs_more_info"] is True
    assert b3["missing_fields"] == ["medidas"]
    assert b3["collected_params"]["superficie_m2"] == 95.0
    assert b3["collected_params"]["tipo_vivienda"] == "piso"
    assert b3["collected_params"]["zona_climatica"] == "B"
    assert b3["collected_params"]["regimen_territorial"] == "espana_general"

    # Turno 4: aporta medidas y letra -> calcula estimación idéntica al motor
    r_t4 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Quiero cambiar ventanas y poner aerotermia, con letra E"},
    )
    assert r_t4.status_code == 200
    b4 = r_t4.json()
    assert b4["intent"] == "estimacion_preliminar"
    assert b4["needs_more_info"] is False
    assert b4["missing_fields"] == []

    partidas = build_default_partidas(95.0, "piso")
    for p in partidas:
        p.activa = p.id in {"ventanas_eficientes", "aerotermia"}
    expected_sim = run_simulation(
        SimulationInput(
            superficie_m2=95.0,
            tipo_vivienda="piso",
            zona_climatica="B",
            letra_actual="E",
            regimen_territorial="espana_general",
            partidas=partidas,
        )
    )
    est = b4["preliminary_estimate"]
    assert est["inversion_total"] == expected_sim.inversion_total
    assert est["ayudas_y_fiscales_total"] == expected_sim.ayudas_y_fiscales_total
    assert est["inversion_neta_propietario"] == expected_sim.inversion_neta_propietario
    assert est["cobertura_ayudas_pct"] == expected_sim.cobertura_ayudas_pct
    assert est["ahorro_epnr_pct"] == expected_sim.ahorro_epnr_pct
    assert est["ahorro_demanda_pct"] == expected_sim.ahorro_demanda_pct
    assert est["letra_actual"] == expected_sim.letra_actual
    assert est["letra_estimada"] == expected_sim.letra_estimada
    assert est["ahorro_anual_ano1"] == expected_sim.ahorro_anual_ano1
    assert est["payback_simple_con_ayudas"] == expected_sim.payback_simple_con_ayudas

    # Turno 5: negación y ajuste de fotovoltaica
    r_t5 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Mejor sin ventanas y añade fotovoltaica de 3 kWp"},
    )
    assert r_t5.status_code == 200
    b5 = r_t5.json()
    assert b5["intent"] == "estimacion_preliminar"
    assert set(b5["collected_params"]["medidas_ids"]) == {"aerotermia", "fotovoltaica"}
    assert b5["collected_params"]["fotovoltaica_kwp"] == 3.0

    partidas_5 = build_default_partidas(95.0, "piso")
    for p in partidas_5:
        p.activa = p.id in {"aerotermia", "fotovoltaica"}
        if p.id == "fotovoltaica":
            p.cantidad = 3.0
    expected_sim_5 = run_simulation(
        SimulationInput(
            superficie_m2=95.0,
            tipo_vivienda="piso",
            zona_climatica="B",
            letra_actual="E",
            regimen_territorial="espana_general",
            partidas=partidas_5,
        )
    )
    assert b5["preliminary_estimate"]["inversion_total"] == expected_sim_5.inversion_total
    assert b5["preliminary_estimate"]["ayudas_y_fiscales_total"] == expected_sim_5.ayudas_y_fiscales_total

    # GET session detail verifica historial ordenado y estado guardado
    sess_detail = client.get(f"/api/assistant/sessions/{sid}")
    assert sess_detail.status_code == 200
    detail = sess_detail.json()
    assert len(detail["messages"]) == 10
    assert detail["messages"][0]["role"] == "user"
    assert detail["messages"][1]["role"] == "assistant"
    assert detail["preliminary_estimate"]["inversion_total"] == expected_sim_5.inversion_total


def test_catalog_and_requirements_qa(client: TestClient):
    r_reg = client.post(
        "/api/assistant/message",
        json={"message": "¿Qué regímenes territoriales y tramos de ayudas existen?"},
    )
    assert r_reg.status_code == 200
    b_reg = r_reg.json()
    assert b_reg["intent"] == "consulta_catalogo"
    assert b_reg["needs_more_info"] is False
    assert "30%" in b_reg["reply"]
    assert "45%" in b_reg["reply"]
    assert "60%" in b_reg["reply"]
    assert "Navarra" in b_reg["reply"]

    r_irpf = client.post(
        "/api/assistant/message",
        json={
            "session_id": b_reg["session_id"],
            "message": "¿Cómo funciona la deducción del IRPF, los CAEs y qué partidas hay en el catálogo?",
        },
    )
    assert r_irpf.status_code == 200
    b_irpf = r_irpf.json()
    assert b_irpf["intent"] == "consulta_catalogo"
    assert "IRPF" in b_irpf["reply"]
    assert "CAEs" in b_irpf["reply"]
    assert "SATE" in b_irpf["reply"]


def test_scenario_comparison_optimizer_parity(client: TestClient):
    r_comp = client.post(
        "/api/assistant/message",
        json={
            "message": (
                "Compara los distintos escenarios de rehabilitación para una casa unifamiliar "
                "de 130 m2 en Burgos con letra G y rehabilitación integral"
            )
        },
    )
    assert r_comp.status_code == 200, r_comp.text
    body = r_comp.json()
    assert body["intent"] == "comparar_escenarios"
    assert body["needs_more_info"] is False

    partidas = build_default_partidas(130.0, "unifamiliar")
    for p in partidas:
        p.activa = p.id in {
            "envolvente_sate",
            "cubierta_aislamiento",
            "ventanas_eficientes",
            "aerotermia",
            "fotovoltaica",
        }
    expected_opt = optimize_scenarios(
        SimulationInput(
            superficie_m2=130.0,
            tipo_vivienda="unifamiliar",
            zona_climatica="E",
            letra_actual="G",
            regimen_territorial="espana_general",
            partidas=partidas,
        )
    )
    comp = body["scenario_comparison"]
    assert len(comp["escenarios"]) == 6
    assert comp["escenario_actual_id"] == expected_opt.escenario_actual_id
    assert comp["optimo_payback_id"] == expected_opt.optimo_payback_id
    assert comp["optimo_van_id"] == expected_opt.optimo_van_id
    assert comp["optimo_cobertura_id"] == expected_opt.optimo_cobertura_id
    assert comp["mejor_payback"]["id"] == expected_opt.optimo_payback_id
    assert comp["mejor_van"]["id"] == expected_opt.optimo_van_id
    assert comp["mayor_cobertura"]["id"] == expected_opt.optimo_cobertura_id
    assert len(comp["escenarios_resumen"]) == 6
    for got, exp in zip(comp["escenarios"], expected_opt.escenarios):
        assert got["id"] == exp.id
        assert got["inversion_neta"] == exp.inversion_neta
        assert got["van_con_ayudas"] == exp.van_con_ayudas


def test_optional_llm_enrichment_mocked_and_fallback(client: TestClient, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_mock_key")
    captured_auth: list[str] = []

    def ok_llm(endpoint: str, *, headers: dict, json: dict):
        captured_auth.append(headers["Authorization"])
        assert endpoint.endswith("/chat/completions")
        assert json["model"] == "llama-3.3-70b-versatile"
        return {
            "choices": [
                {
                    "message": {
                        "content": "Resumen IA personalizado sin alterar cifras del motor."
                    }
                }
            ]
        }

    app.dependency_overrides[get_llm_fetcher] = lambda: ok_llm

    prompt = "Casa unifamiliar de 120 m2 en Madrid con SATE, ventanas y aerotermia"
    # Sin autenticación no invoca LLM ni consume cuota aunque usar_ia=True
    r_anon = client.post("/api/assistant/message", json={"message": prompt, "usar_ia": True})
    assert r_anon.status_code == 200
    assert captured_auth == []

    _, headers = _register_and_headers(client, "llm-user@example.com")
    r_ia = client.post("/api/assistant/message", json={"message": prompt, "usar_ia": True}, headers=headers)
    assert r_ia.status_code == 200
    b_ia = r_ia.json()
    assert captured_auth == ["Bearer gsk_test_mock_key"]
    assert b_ia["reply"] == "Resumen IA personalizado sin alterar cifras del motor."
    assert b_ia["preliminary_estimate"] is not None

    # La estimación numérica sigue siendo 100% determinista respecto a usar_ia=False
    r_det = client.post("/api/assistant/message", json={"message": prompt, "usar_ia": False}, headers=headers)
    assert r_det.status_code == 200
    assert b_ia["preliminary_estimate"] == r_det.json()["preliminary_estimate"]

    # Fallo de proveedor LLM -> fallback silencioso a respuesta determinista (200)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "llm_test_key")

    def failing_llm(*_args, **_kwargs):
        raise httpx.ConnectError("LLM unreachable")

    app.dependency_overrides[get_llm_fetcher] = lambda: failing_llm
    r_fb = client.post("/api/assistant/message", json={"message": prompt, "usar_ia": True}, headers=headers)
    assert r_fb.status_code == 200
    assert r_fb.json()["reply"] == r_det.json()["reply"]
    assert r_fb.json()["preliminary_estimate"] == r_det.json()["preliminary_estimate"]


def test_configurable_price_and_input_validation(client: TestClient, monkeypatch):
    monkeypatch.setenv("REPORT_PRICE_CENTS", "2900")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")

    r_ok = client.post(
        "/api/assistant/message",
        json={"message": "Tengo un piso de 80 m2 en Sevilla con ventanas"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["report_price_cents"] == 2900
    assert r_ok.json()["report_currency"] == "eur"
    sid = r_ok.json()["session_id"]

    r_sess = client.get(f"/api/assistant/sessions/{sid}")
    assert r_sess.status_code == 200
    assert r_sess.json()["report_price_cents"] == 2900

    # Mensaje vacío o espacios -> 422
    assert client.post("/api/assistant/message", json={"message": "   "}).status_code == 422
    # Sesión inexistente -> 404
    assert client.get("/api/assistant/sessions/no-existe-123").status_code == 404
    assert client.post("/api/assistant/message", json={"session_id": "no-existe-123", "message": "Hola"}).status_code == 404


def test_full_auth_stripe_paywall_report_json_and_html(client: TestClient):
    # 1. Conversación anónima con intento de XSS en nombre_proyecto
    r_chat = client.post(
        "/api/assistant/message",
        json={
            "message": (
                'Casa unifamiliar de 120 m2 en Navarra con SATE, cubierta, ventanas, '
                'aerotermia y fotovoltaica, nombre del proyecto "Casa <script>alert(1)</script>"'
            )
        },
    )
    assert r_chat.status_code == 200
    sid = r_chat.json()["session_id"]
    assert r_chat.json()["report_unlocked"] is False
    assert r_chat.json()["preliminary_estimate"] is not None

    # 2. Usuario no autenticado -> 401 en /report y /report/html
    assert client.get(f"/api/assistant/sessions/{sid}/report").status_code == 401
    assert client.get(f"/api/assistant/sessions/{sid}/report/html").status_code == 401

    # 3. Registrar usuario A y usuario B
    _, headers_a = _register_and_headers(client, "propietario.a@example.com", "Propietario A")
    _, headers_b = _register_and_headers(client, "intruso.b@example.com", "Intruso B")

    # Sin pagar todavía -> 402 en /report y /report/html
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers_a).status_code == 402
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers_a).status_code == 402

    # 4. Usuario A inicia checkout Stripe mockeado (reclama la sesión anónima)
    stripe_paid_state = {"paid": False}

    def stripe_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_m2_999",
                    "url": "https://checkout.stripe.test/pay/cs_test_m2_999",
                    "payment_intent": "pi_test_m2_999",
                    "payment_status": "unpaid",
                    "status": "open",
                },
            )
        if request.method == "GET" and request.url.path == "/v1/checkout/sessions/cs_test_m2_999":
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_m2_999",
                    "payment_intent": "pi_test_m2_999",
                    "payment_status": "paid" if stripe_paid_state["paid"] else "unpaid",
                    "status": "complete" if stripe_paid_state["paid"] else "open",
                },
            )
        return httpx.Response(404, json={"error": "not_found"})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test",
        transport=httpx.MockTransport(stripe_handler),
    )

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers_a)
    assert chk.status_code == 200
    order_id = chk.json()["order_id"]

    # Sesión ya pertenece a A: anónimo (sin cookie ni bearer) -> 401, usuario B -> 403
    client.cookies.clear()
    assert client.get(f"/api/assistant/sessions/{sid}").status_code == 401
    assert client.get(f"/api/assistant/sessions/{sid}", headers=headers_b).status_code == 403
    assert client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Hola"},
        headers=headers_b,
    ).status_code == 403
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers_b).status_code == 403
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers_b).status_code == 403

    # Confirmar antes de pagar -> 402 y sigue bloqueado
    assert client.post("/api/payments/confirm", json={"order_id": order_id}, headers=headers_a).status_code == 402
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers_a).status_code == 402

    # 5. Confirmar pago tras completarse en Stripe -> desbloqueado
    stripe_paid_state["paid"] = True
    conf = client.post("/api/payments/confirm", json={"order_id": order_id}, headers=headers_a)
    assert conf.status_code == 200
    assert conf.json()["unlocked"] is True

    sess_after = client.get(f"/api/assistant/sessions/{sid}", headers=headers_a)
    assert sess_after.status_code == 200
    assert sess_after.json()["report_unlocked"] is True

    # 6. Informe JSON completo -> 200 con exactitud frente al motor
    rep = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers_a)
    assert rep.status_code == 200
    rep_json = rep.json()
    assert rep_json["session_id"] == sid
    assert rep_json["generated_at"].endswith("Z")
    assert rep_json["simulation"]["inversion_total"] == r_chat.json()["preliminary_estimate"]["inversion_total"]
    assert len(rep_json["optimization"]["escenarios"]) == 6
    assert len(rep_json["report"]["checklist_tramites"]) >= 4

    # 7. Informe HTML imprimible -> 200 text/html con escape anti-XSS
    rep_html = client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers_a)
    assert rep_html.status_code == 200
    assert "text/html" in rep_html.headers["content-type"]
    html_text = rep_html.text
    assert "<!DOCTYPE html>" in html_text
    assert '<html lang="es">' in html_text
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "Checklist de Trámites y Documentación" in html_text


def test_spanish_thousands_and_decimal_number_parsing():
    assert _parse_num("1.200") == 1200.0
    assert _parse_num("12.000") == 12000.0
    assert _parse_num("1.200,50") == 1200.5
    assert _parse_num("120,50") == 120.5
    assert _parse_num("120.5") == 120.5

    t1 = process_assistant_turn("Tengo una nave residencial de 1.200 m² en Burgos con aerotermia")
    assert t1.collected_params["superficie_m2"] == 1200.0

    t2 = process_assistant_turn("Casa de 1.200,50 m2 en Burgos con aerotermia")
    assert t2.collected_params["superficie_m2"] == 1200.5
    assert t2.intent == "estimacion_preliminar"
    assert t2.preliminary_estimate is not None

    t3 = process_assistant_turn("Casa de 120 m2 en Burgos con habitabilidad de 15.000 euros")
    assert t3.collected_params["habitabilidad_coste"] == 15000.0
    assert "habitabilidad_reforma" in t3.collected_params["medidas_ids"]

    t4 = process_assistant_turn(
        "Casa de 120 m2 en Madrid con regimen personalizado 40% tope 12.000 con SATE"
    )
    assert t4.collected_params["regimen_territorial"] == "personalizado"
    assert t4.collected_params["subvencion_personalizada_pct"] == 40.0
    assert t4.collected_params["tope_personalizado_eur"] == 12000.0

    # Respuesta corta con separador de miles cuando el turno anterior pidió superficie_m2
    t5 = process_assistant_turn(
        "1.200 m2",
        state={"params": {"last_missing_fields": ["superficie_m2"], "tipo_vivienda": "unifamiliar"}},
    )
    assert t5.collected_params["superficie_m2"] == 1200.0


def test_concurrent_same_session_messages_preserve_all_slots(client: TestClient):
    init_resp = client.post("/api/assistant/message", json={"message": "Hola"})
    assert init_resp.status_code == 200
    sid = init_resp.json()["session_id"]

    messages = [
        "Tengo una casa unifamiliar",
        "La superficie es de 145 m2",
        "Está en Zaragoza",
        "Quiero SATE y aerotermia",
    ]

    def send_msg(msg: str) -> int:
        resp = client.post("/api/assistant/message", json={"session_id": sid, "message": msg})
        return resp.status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(send_msg, messages))

    assert statuses == [200, 200, 200, 200]

    detail_resp = client.get(f"/api/assistant/sessions/{sid}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert len(detail["messages"]) == 10
    params = detail["collected_params"]
    assert params["tipo_vivienda"] == "unifamiliar"
    assert params["superficie_m2"] == 145.0
    assert params["ubicacion"] == "Zaragoza"
    assert params["zona_climatica"] == "D"
    assert set(params["medidas_ids"]) == {"envolvente_sate", "aerotermia"}


def test_nlu_alias_compound_negations_and_solo_replacement():
    base_state = {
        "params": {
            "superficie_m2": 120.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "D",
            "medidas_ids": ["envolvente_sate", "aerotermia", "fotovoltaica"],
        }
    }

    t_alias_neg = process_assistant_turn("No quiero bomba de calor", state=base_state)
    assert set(t_alias_neg.collected_params["medidas_ids"]) == {"envolvente_sate", "fotovoltaica"}

    t_comp_neg = process_assistant_turn("No quiero placas ni aerotermia", state=base_state)
    assert t_comp_neg.collected_params["medidas_ids"] == ["envolvente_sate"]

    t_sin_ni = process_assistant_turn(
        "sin aerotermia ni ventanas",
        state={
            "params": {
                **base_state["params"],
                "medidas_ids": ["envolvente_sate", "aerotermia", "ventanas_eficientes"],
            }
        },
    )
    assert t_sin_ni.collected_params["medidas_ids"] == ["envolvente_sate"]

    t_quita = process_assistant_turn(
        "quita la fotovoltaica",
        state={
            "params": {
                **base_state["params"],
                "medidas_ids": ["envolvente_sate", "fotovoltaica"],
            }
        },
    )
    assert t_quita.collected_params["medidas_ids"] == ["envolvente_sate"]

    # Negación y alta positiva en la misma frase + modismo positivo "quitar caldera"
    t_mixed = process_assistant_turn(
        "Casa de 120 m2 en Madrid sin bomba de calor pero con SATE y ventanas"
    )
    assert set(t_mixed.collected_params["medidas_ids"]) == {"envolvente_sate", "ventanas_eficientes"}

    t_boiler = process_assistant_turn("Casa de 120 m2 en Madrid para quitar caldera")
    assert "aerotermia" in t_boiler.collected_params["medidas_ids"]

    # Reemplazo con "solo <medida>"
    t_solo_aero = process_assistant_turn("Solo aerotermia", state=base_state)
    assert t_solo_aero.collected_params["medidas_ids"] == ["aerotermia"]

    t_solo_fv = process_assistant_turn("solo placas solares", state=base_state)
    assert t_solo_fv.collected_params["medidas_ids"] == ["fotovoltaica"]

    t_solo_env = process_assistant_turn("solo envolvente", state=base_state)
    assert set(t_solo_env.collected_params["medidas_ids"]) == {
        "envolvente_sate",
        "cubierta_aislamiento",
        "ventanas_eficientes",
    }

    # "no solo X" no debe activar reemplazo excluyente
    t_not_solo = process_assistant_turn(
        "no solo aerotermia sino también ventanas",
        state={
            "params": {
                **base_state["params"],
                "medidas_ids": ["envolvente_sate", "aerotermia"],
            }
        },
    )
    assert set(t_not_solo.collected_params["medidas_ids"]) == {
        "envolvente_sate",
        "aerotermia",
        "ventanas_eficientes",
    }


def test_pueblo_and_province_regime_priority():
    t_val_pueblo = process_assistant_turn(
        "Casa de 120 m2 en un pueblo de Valencia con SATE y aerotermia"
    )
    assert t_val_pueblo.collected_params["zona_climatica"] == "B"
    assert t_val_pueblo.collected_params["regimen_territorial"] == "rural_reto_demografico"

    t_nav_pueblo = process_assistant_turn(
        "Casa de 120 m2 en un pueblo de Navarra con SATE y aerotermia"
    )
    assert t_nav_pueblo.collected_params["zona_climatica"] == "D"
    assert t_nav_pueblo.collected_params["regimen_territorial"] == "navarra_foral"

    t_explicit_gen = process_assistant_turn(
        "Casa de 120 m2 en un pueblo de Valencia con regimen espana general y SATE"
    )
    assert t_explicit_gen.collected_params["zona_climatica"] == "B"
    assert t_explicit_gen.collected_params["regimen_territorial"] == "espana_general"

    t_explicit_pers = process_assistant_turn(
        "Casa de 120 m2 en un pueblo con regimen personalizado 40% tope 12.000 y SATE"
    )
    assert t_explicit_pers.collected_params["regimen_territorial"] == "personalizado"
    assert t_explicit_pers.collected_params["tope_personalizado_eur"] == 12000.0


def test_cadastral_ref_conceptual_prose_not_treated_as_invalid_ref(client: TestClient):
    cat_calls: list[str] = []
    app.dependency_overrides[get_catastro_fetcher] = lambda: (lambda u: cat_calls.append(u) or "")

    r_prose = client.post(
        "/api/assistant/message",
        json={"message": "¿Cómo funciona la referencia catastral exactamente?"},
    )
    assert r_prose.status_code == 200
    b_prose = r_prose.json()
    assert b_prose["intent"] != "consulta_catastro"
    assert b_prose["catastro_result"] is None
    assert b_prose["collected_params"]["referencia_catastral"] is None
    assert cat_calls == []

    # Pero una referencia inválida con dígito o delimitador explícito sí produce diagnóstico limpio
    r_inv_num = client.post(
        "/api/assistant/message",
        json={"message": "Mi referencia catastral es 12345"},
    )
    assert r_inv_num.status_code == 200
    assert r_inv_num.json()["intent"] == "consulta_catastro"
    assert r_inv_num.json()["catastro_result"]["valida"] is False
    assert r_inv_num.json()["catastro_result"]["referencia"] == "12345"

    r_inv_delim = client.post(
        "/api/assistant/message",
        json={"message": "Mi referencia catastral: INVALIDA"},
    )
    assert r_inv_delim.status_code == 200
    assert r_inv_delim.json()["intent"] == "consulta_catastro"
    assert r_inv_delim.json()["catastro_result"]["valida"] is False
    assert r_inv_delim.json()["catastro_result"]["referencia"] == "INVALIDA"


def test_build_full_report_payload_isolates_injected_llm_fetcher(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_isolation_key")

    def fail_direct_groq(*_args, **_kwargs):
        raise AssertionError("generate_report no debe llamar directamente a Groq cuando hay llm_fetcher")

    monkeypatch.setattr("simulador.report._llamar_groq_opcional", fail_direct_groq)

    llm_calls: list[dict] = []

    def mock_llm(endpoint: str, *, headers: dict, json: dict):
        llm_calls.append({"endpoint": endpoint, "auth": headers["Authorization"], "json": json})
        return {"choices": [{"message": {"content": "Narrativa generada por llm_fetcher aislado."}}]}

    payload = build_full_report_payload(
        session_id="sess-llm-iso",
        params={
            "superficie_m2": 120.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "D",
            "medidas_ids": ["envolvente_sate", "aerotermia"],
        },
        usar_ia=True,
        llm_fetcher=mock_llm,
    )
    assert len(llm_calls) == 1
    assert llm_calls[0]["auth"] == "Bearer gsk_test_isolation_key"
    assert payload["report"].narrativa_ia == "Narrativa generada por llm_fetcher aislado."
    assert payload["report"].origen_narrativa == "groq"


def test_greeting_vs_incomplete_inquiry_and_unlocked_incomplete_report_422(client: TestClient):
    r_hola = client.post("/api/assistant/message", json={"message": "Hola", "usar_ia": False})
    assert r_hola.status_code == 200
    assert r_hola.json()["intent"] == "ayuda"
    assert r_hola.json()["needs_more_info"] is False

    r_help = client.post("/api/assistant/message", json={"message": "Hola, ¿qué puedes hacer?", "usar_ia": False})
    assert r_help.status_code == 200
    assert r_help.json()["intent"] == "ayuda"
    assert r_help.json()["needs_more_info"] is False

    _, headers = _register_and_headers(client, "incomplete.guard@example.com", "Guard")
    client.cookies.clear()

    r_inc = client.post(
        "/api/assistant/message",
        json={"message": "Hola, quiero información general", "usar_ia": False},
        headers=headers,
    )
    assert r_inc.status_code == 200
    b_inc = r_inc.json()
    assert b_inc["intent"] == "consulta_datos"
    assert b_inc["needs_more_info"] is True
    sid = b_inc["session_id"]

    # Sin pago todavía -> 402 tiene prioridad sobre 422
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).status_code == 402
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers).status_code == 402

    # Tras checkout + confirm sobre sesión incompleta -> /report y /report/html devuelven 422
    def stripe_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_inc_422",
                    "url": "https://checkout.stripe.test/pay/cs_test_inc_422",
                    "payment_intent": "pi_test_inc_422",
                },
            )
        if request.method == "GET" and request.url.path == "/v1/checkout/sessions/cs_test_inc_422":
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_inc_422",
                    "payment_intent": "pi_test_inc_422",
                    "payment_status": "paid",
                    "status": "complete",
                },
            )
        return httpx.Response(404, json={"error": "not_found"})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test",
        transport=httpx.MockTransport(stripe_handler),
    )

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert chk.status_code == 200
    conf = client.post("/api/payments/confirm", json={"order_id": chk.json()["order_id"]}, headers=headers)
    assert conf.status_code == 200

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).status_code == 422
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers).status_code == 422


def test_midsession_catalog_qa_no_pollution_vs_whatif_navarra_foral(client: TestClient):
    t1 = client.post(
        "/api/assistant/message",
        json={
            "message": "Tengo una casa unifamiliar de 140 m2 en zona E, letra F, régimen España general, solo SATE",
            "usar_ia": False,
        },
    )
    assert t1.status_code == 200
    d1 = t1.json()
    sid = d1["session_id"]
    assert d1["collected_params"]["zona_climatica"] == "E"
    assert d1["collected_params"]["regimen_territorial"] == "espana_general"
    assert d1["collected_params"]["medidas_ids"] == ["envolvente_sate"]

    # Q&A mid-session: no debe contaminar regimen_territorial, zona_climatica ni medidas_ids
    for qa_msg, expected_term in (
        ("¿Cómo funciona el régimen foral?", "Navarra"),
        ("¿Cuánto cuesta el SATE?", "SATE"),
        ("¿Qué es la aerotermia?", "Aerotermia"),
    ):
        r_qa = client.post(
            "/api/assistant/message",
            json={"session_id": sid, "message": qa_msg, "usar_ia": False},
        )
        assert r_qa.status_code == 200
        b_qa = r_qa.json()
        assert b_qa["intent"] == "consulta_catalogo"
        assert b_qa["needs_more_info"] is False
        assert expected_term in b_qa["reply"]
        assert b_qa["collected_params"]["regimen_territorial"] == "espana_general"
        assert b_qa["collected_params"]["zona_climatica"] == "E"
        assert b_qa["collected_params"]["medidas_ids"] == ["envolvente_sate"]

    # Cambio what-if explícito a régimen de Navarra foral -> recalcula preservando zona E
    r_whatif = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "¿Cuánto baja si cambio al régimen de Navarra foral?",
            "usar_ia": False,
        },
    )
    assert r_whatif.status_code == 200
    b_whatif = r_whatif.json()
    assert b_whatif["intent"] == "estimacion_preliminar"
    assert b_whatif["collected_params"]["regimen_territorial"] == "navarra_foral"
    assert b_whatif["collected_params"]["zona_climatica"] == "E"
    assert b_whatif["preliminary_estimate"] is not None


def test_ayuda_with_domain_intent_routes_to_slot_collection(client: TestClient):
    for msg in (
        "Buenos días, necesito ayuda para rehabilitar",
        "Quiero ayuda para rehabilitar",
        "Hola, necesito ayuda para calcular subvenciones",
        "Hola, quiero información general",
    ):
        resp = client.post("/api/assistant/message", json={"message": msg, "usar_ia": False})
        assert resp.status_code == 200
        body = resp.json()
        assert body["intent"] == "consulta_datos", f"{msg} -> {body}"
        assert body["needs_more_info"] is True
        assert len(body["missing_fields"]) == 4

    for help_msg in (
        "Hola",
        "Buenos días",
        "Hola, ¿qué puedes hacer?",
        "Buenos días, ¿cómo funciona esto?",
        "Ayuda",
        "Hola, ayuda",
    ):
        resp = client.post("/api/assistant/message", json={"message": help_msg, "usar_ia": False})
        assert resp.status_code == 200
        body = resp.json()
        assert body["intent"] == "ayuda", f"{help_msg} -> {body}"
        assert body["needs_more_info"] is False


def test_first_person_measure_removal_verbs():
    t1 = process_assistant_turn("Tengo una casa de 140 m2 en zona E, letra F, régimen general con SATE")
    assert t1.collected_params["medidas_ids"] == ["envolvente_sate"]

    t_quito_only = process_assistant_turn("¿Qué pasa si quito el SATE?", state={"params": t1.collected_params})
    assert t_quito_only.intent == "consulta_datos"
    assert t_quito_only.needs_more_info is True
    assert t_quito_only.missing_fields == ["medidas"]
    assert t_quito_only.collected_params["medidas_ids"] == []

    base_two = {
        "params": {
            "superficie_m2": 140.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "E",
            "letra_actual": "F",
            "regimen_territorial": "espana_general",
            "medidas_ids": ["envolvente_sate", "ventanas_eficientes"],
        }
    }
    t_quito_one = process_assistant_turn("¿Qué pasa si quito el SATE?", state=base_two)
    assert t_quito_one.intent == "estimacion_preliminar"
    assert t_quito_one.collected_params["medidas_ids"] == ["ventanas_eficientes"]

    t_elimino_y_pongo = process_assistant_turn("Elimino las ventanas y pongo aerotermia", state=base_two)
    assert t_elimino_y_pongo.intent == "estimacion_preliminar"
    assert set(t_elimino_y_pongo.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia"}

    for verb in ("descarto", "excluyo", "suprimo", "retiro"):
        t_v = process_assistant_turn(f"{verb} el SATE", state=base_two)
        assert t_v.collected_params["medidas_ids"] == ["ventanas_eficientes"], verb


def test_unlocked_comparar_escenarios_report_survives_followup_catastro(client: TestClient):
    sec_xml = """<consulta_dnprc><bico><bi>
      <dt><np>MADRID</np><nm>MADRID</nm></dt>
      <debi><luso>Residencial</luso><sfc>142,00</sfc></debi>
    </bi></bico></consulta_dnprc>"""
    app.dependency_overrides[get_catastro_fetcher] = lambda: (lambda _url: sec_xml)

    _, headers = _register_and_headers(client, "comp.catastro@example.com", "Comparador")
    client.cookies.clear()

    r_comp = client.post(
        "/api/assistant/message",
        json={"message": "Compara escenarios para piso 110 m2 en Madrid", "usar_ia": False},
        headers=headers,
    )
    assert r_comp.status_code == 200
    b_comp = r_comp.json()
    assert b_comp["intent"] == "comparar_escenarios"
    sid = b_comp["session_id"]

    def stripe_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={"id": "cs_comp_cat_1", "url": "https://checkout.stripe.test/pay/cs_comp_cat_1", "payment_intent": "pi_comp_1"},
            )
        if request.method == "GET" and request.url.path == "/v1/checkout/sessions/cs_comp_cat_1":
            return httpx.Response(
                200,
                json={"id": "cs_comp_cat_1", "payment_intent": "pi_comp_1", "payment_status": "paid", "status": "complete"},
            )
        return httpx.Response(404, json={"error": "not_found"})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test",
        transport=httpx.MockTransport(stripe_handler),
    )

    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert chk.status_code == 200
    conf = client.post("/api/payments/confirm", json={"order_id": chk.json()["order_id"]}, headers=headers)
    assert conf.status_code == 200

    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=headers).status_code == 200

    # Follow-up consulta_catastro without naming measures must NOT break unlocked report
    r_cat = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Consulta ref 9872023VH5797S0001WX", "usar_ia": False},
        headers=headers,
    )
    assert r_cat.status_code == 200
    b_cat = r_cat.json()
    assert b_cat["intent"] == "consulta_catastro"
    assert b_cat["needs_more_info"] is True
    assert b_cat["missing_fields"] == ["medidas"]

    rep_after = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers)
    assert rep_after.status_code == 200
    assert rep_after.json()["input"]["superficie_m2"] == 142.0
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers).status_code == 200

    sess_detail = client.get(f"/api/assistant/sessions/{sid}", headers=headers)
    assert sess_detail.status_code == 200
    assert sess_detail.json()["preliminary_estimate"] is not None
    assert sess_detail.json()["scenario_comparison"] is not None
