from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.assistant import get_catastro_fetcher
from api.config import get_settings
from api.db import get_payment_order_by_id, init_db
from api.main import app
from api.payments import _validate_redirect_url, get_stripe_client
from simulador.assistant import _extract_cadastral_ref, process_assistant_turn
from simulador.catastro import consultar_referencia_catastral


def _sign_wh(payload: bytes, secret: str = "whsec_tier5_mock") -> str:
    ts = int(time.time())
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "tier5.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.delenv("SIMULADOR_DB_PATH", raising=False)
    monkeypatch.setenv("AUTH_SECRET", "tier5-auth-secret-32bytes-minimum!")
    monkeypatch.setenv("REPORT_PRICE_CENTS", "1900")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_tier5_mock")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_tier5_mock")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    monkeypatch.setenv("APP_BASE_URL", "http://testserver")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    init_db(db_file)
    try:
        yield db_file
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def client(isolated_env):
    with TestClient(app) as c:
        yield c


def _register_and_headers(client: TestClient, email: str) -> dict[str, str]:
    r = client.post(
        "/api/auth/register",
        json={"email": email, "password": "Password123!", "nombre": "Tier5"},
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


# --- NLU & Catastro Tier 5 Probes ---

def test_t5_solo_quiero_and_cambia_without_measure_preserves_medidas():
    t1 = process_assistant_turn("Casa unifamiliar 140 m2 en zona E, letra F, con SATE y ventanas")
    assert set(t1.collected_params["medidas_ids"]) == {"envolvente_sate", "ventanas_eficientes"}

    for msg in (
        "solo quiero cambiar al régimen de Navarra foral",
        "cambia a régimen España general",
        "en su lugar cambia a piso",
        "únicamente cambia a letra G",
    ):
        tx = process_assistant_turn(msg, state={"params": t1.collected_params})
        assert tx.intent == "estimacion_preliminar", msg
        assert tx.needs_more_info is False, msg
        assert set(tx.collected_params["medidas_ids"]) == {"envolvente_sate", "ventanas_eficientes"}, msg


def test_t5_negation_stop_on_keep_retain_verbs():
    base = {
        "params": {
            "superficie_m2": 140.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "E",
            "letra_actual": "F",
            "regimen_territorial": "espana_general",
            "medidas_ids": ["envolvente_sate", "ventanas_eficientes"],
        }
    }
    for msg in (
        "quita el SATE y deja ventanas",
        "quita el SATE y manten ventanas",
        "elimina el SATE y conserva las ventanas",
        "sin SATE y dejar ventanas",
    ):
        tx = process_assistant_turn(msg, state=base)
        assert tx.intent == "estimacion_preliminar", msg
        assert tx.collected_params["medidas_ids"] == ["ventanas_eficientes"], msg


def test_t5_cadastral_ref_colon_before_es_and_year_m2_suffix_safety():
    assert _extract_cadastral_ref("REF CATASTRAL: ES 9872 023V H579 7S00 01WX") == "9872023VH5797S0001WX"
    assert _extract_cadastral_ref("REF. CATASTRAL = ES: 9872 023V H579 7S00 01WX") == "9872023VH5797S0001WX"
    assert _extract_cadastral_ref("Consulta ref 9872023 vh5797s 2024 m2") == "9872023VH5797S"
    assert _extract_cadastral_ref("Consulta ref 9872023 vh5797s 1200 m2") == "9872023VH5797S"
    assert _extract_cadastral_ref("9872023 vh5797s 2024 m2") == "9872023VH5797S"
    assert _extract_cadastral_ref("REF CATASTRAL: ES NO-VALIDA") == "NO-VALIDA"


def test_t5_reordered_regimen_foral_de_navarra_preserves_zona_climatica():
    t1 = process_assistant_turn("Casa 140 m2 en Burgos, letra F, con SATE y aerotermia")
    assert t1.collected_params["zona_climatica"] == "E"
    t2 = process_assistant_turn(
        "¿Cuánto baja si cambio al régimen foral de Navarra?",
        state={"params": t1.collected_params},
    )
    assert t2.intent == "estimacion_preliminar"
    assert t2.collected_params["regimen_territorial"] == "navarra_foral"
    assert t2.collected_params["zona_climatica"] == "E"


def test_t5_letra_actual_ignores_spanish_preposition_a_and_conjunction_e():
    t1 = process_assistant_turn("Tengo a 2 técnicos para piso 90 m2 en Madrid con ventanas y aerotermia")
    assert t1.collected_params["letra_actual"] is None
    t2 = process_assistant_turn("Mi casa de 120 m2 tiene e incluye SATE y aerotermia en Madrid")
    assert t2.collected_params["letra_actual"] is None
    t3 = process_assistant_turn("Mi piso tiene una G y quiero ventanas y aerotermia en Madrid de 90 m2")
    assert t3.collected_params["letra_actual"] == "G"


def test_t5_mid_slot_fill_qa_during_pending_comparar_escenarios():
    t1 = process_assistant_turn("Compara escenarios para un piso de 95 m2")
    assert t1.collected_params["pending_action"] == "comparar_escenarios"
    assert t1.missing_fields == ["zona_climatica"]

    t2 = process_assistant_turn("¿Qué es el CAE y qué zonas climáticas hay?", state={"params": t1.collected_params})
    assert t2.intent == "consulta_catalogo"
    assert t2.needs_more_info is False
    assert "CAE" in t2.reply and "Zona" in t2.reply
    assert t2.collected_params["pending_action"] == "comparar_escenarios"

    t3 = process_assistant_turn("Madrid", state={"params": t2.collected_params})
    assert t3.intent == "comparar_escenarios"
    assert t3.scenario_comparison is not None


def test_t5_sec_json_list_wrapped_lerr():
    payload = json.dumps({"consulta_dnprcResult": {"lerr": {"err": [{"cod": "43", "des": "Error SEC lista"}]}}})
    res = consultar_referencia_catastral("9872023VH5797S0001WX", fetcher=lambda _u: payload)
    assert res["encontrado"] is False
    assert "Error SEC lista" in res["mensaje"]


# --- API, Auth, Payments & Follow-Up Session Tier 5 Probes ---

def test_t5_register_rejects_whitespace_only_password(client: TestClient):
    r = client.post(
        "/api/auth/register",
        json={"email": "ws@example.com", "password": "        ", "nombre": "WS"},
    )
    assert r.status_code == 422


def test_t5_invalid_report_price_cents_and_session_ttl_fall_back_gracefully(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    for bad in ("abc", "0", "-500"):
        monkeypatch.setenv("REPORT_PRICE_CENTS", bad)
        r = client.get("/api/payments/config")
        assert r.status_code == 200
        assert r.json()["price_cents"] == 1900

        monkeypatch.setenv("SESSION_TTL_HOURS", bad)
        assert get_settings().session_ttl_hours == 168


def test_t5_webhook_non_dict_json_returns_400_never_500(client: TestClient):
    for bad_obj in (
        [],
        "hello",
        123,
        None,
        {"type": "checkout.session.completed", "data": "bad"},
        {"type": "checkout.session.completed", "data": {"object": "bad"}},
    ):
        raw = json.dumps(bad_obj).encode("utf-8")
        r = client.post(
            "/api/payments/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": _sign_wh(raw)},
        )
        assert r.status_code == 400

    # Non-dict metadata inside valid object is coerced safely without 500
    weird_meta = json.dumps(
        {"type": "checkout.session.completed", "data": {"object": {"id": "cs_x", "metadata": "bad"}}}
    ).encode("utf-8")
    r_meta = client.post(
        "/api/payments/webhook",
        content=weird_meta,
        headers={"Content-Type": "application/json", "Stripe-Signature": _sign_wh(weird_meta)},
    )
    assert r_meta.status_code == 200
    assert r_meta.json()["unlocked"] is False


def test_t5_checkout_validates_redirect_urls_and_sends_payment_intent_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    headers = _register_and_headers(client, "t5chk@example.com")
    sid = client.post(
        "/api/assistant/message",
        json={"message": "Casa 120 m2 en Madrid, SATE y aerotermia"},
        headers=headers,
    ).json()["session_id"]

    captured_forms: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/checkout/sessions":
            captured_forms.append(parse_qs(req.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={"id": "cs_t5_1", "url": "https://checkout.stripe.test/pay/cs_t5_1", "payment_intent": "pi_t5_1"},
            )
        return httpx.Response(404, json={})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(handler)
    )

    for bad_url in (
        "javascript:alert(1)",
        "https://evil.example/phish",
        "data:text/html,hi",
        "//evil.example/x",
        "https://testserver@evil.example/x",
        "http://testserver/ok\n",
        "",
    ):
        r_bad = client.post("/api/payments/checkout", json={"session_id": sid, "success_url": bad_url}, headers=headers)
        assert r_bad.status_code == 422, bad_url
        r_bad_c = client.post("/api/payments/checkout", json={"session_id": sid, "cancel_url": bad_url}, headers=headers)
        assert r_bad_c.status_code == 422, bad_url

    # Valid redirect URL matching APP_BASE_URL / loopback equivalence succeeds
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:8000")
    r_loop = client.post(
        "/api/payments/checkout",
        json={
            "session_id": sid,
            "success_url": f"http://127.0.0.1:8000/?session_id={sid}&payment=success",
            "cancel_url": f"http://localhost:8000/?session_id={sid}&payment=cancel",
        },
        headers=headers,
    )
    assert r_loop.status_code == 200
    form = captured_forms[-1]
    assert form["payment_intent_data[metadata][order_id]"] == [r_loop.json()["order_id"]]
    assert form["payment_intent_data[metadata][assistant_session_id]"] == [sid]
    assert len(form["payment_intent_data[metadata][user_id]"][0]) > 0


def test_t5_confirm_and_webhook_enforce_paid_status_amount_and_currency(client: TestClient):
    headers = _register_and_headers(client, "t5pay@example.com")
    counter = {"n": 0}
    sessions_state: dict[str, dict] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/checkout/sessions":
            counter["n"] += 1
            cs_id = f"cs_t5_pay_{counter['n']}"
            return httpx.Response(200, json={"id": cs_id, "url": f"https://checkout.stripe.test/pay/{cs_id}"})
        if req.method == "GET" and req.url.path.startswith("/v1/checkout/sessions/"):
            cs_id = req.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=sessions_state[cs_id])
        return httpx.Response(404, json={})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(handler)
    )

    sid = client.post(
        "/api/assistant/message",
        json={"message": "Casa 120 m2 en Madrid, SATE y aerotermia"},
        headers=headers,
    ).json()["session_id"]
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()

    # no_payment_required -> 402
    sessions_state[chk["stripe_session_id"]] = {
        "id": chk["stripe_session_id"],
        "payment_status": "no_payment_required",
        "status": "complete",
        "amount_total": 1900,
        "currency": "eur",
    }
    assert client.post("/api/payments/confirm", json={"order_id": chk["order_id"]}, headers=headers).status_code == 402

    # wrong amount_total -> 402
    sessions_state[chk["stripe_session_id"]] = {
        "id": chk["stripe_session_id"],
        "payment_status": "paid",
        "status": "complete",
        "amount_total": 100,
        "currency": "eur",
    }
    assert client.post("/api/payments/confirm", json={"order_id": chk["order_id"]}, headers=headers).status_code == 402

    # wrong currency -> 402
    sessions_state[chk["stripe_session_id"]] = {
        "id": chk["stripe_session_id"],
        "payment_status": "paid",
        "status": "complete",
        "amount_total": 1900,
        "currency": "usd",
    }
    assert client.post("/api/payments/confirm", json={"order_id": chk["order_id"]}, headers=headers).status_code == 402

    # webhook with no_payment_required or wrong amount/currency does NOT unlock
    for bad_ev in (
        {
            "id": "e1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": chk["stripe_session_id"],
                    "payment_status": "no_payment_required",
                    "amount_total": 1900,
                    "currency": "eur",
                    "metadata": {"order_id": chk["order_id"]},
                }
            },
        },
        {
            "id": "e2",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": chk["stripe_session_id"],
                    "payment_status": "paid",
                    "amount_total": 100,
                    "currency": "eur",
                    "metadata": {"order_id": chk["order_id"]},
                }
            },
        },
        {
            "id": "e2b",
            "type": "checkout.session.async_payment_succeeded",
            "data": {
                "object": {
                    "id": chk["stripe_session_id"],
                    "payment_status": "paid",
                    "amount_total": 1900,
                    "currency": "usd",
                    "metadata": {"order_id": chk["order_id"]},
                }
            },
        },
        {
            "id": "e3",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_x",
                    "status": "processing",
                    "amount_received": 1900,
                    "currency": "eur",
                    "metadata": {"order_id": chk["order_id"]},
                }
            },
        },
        {
            "id": "e4",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_x",
                    "status": "succeeded",
                    "amount_received": 100,
                    "currency": "eur",
                    "metadata": {"order_id": chk["order_id"]},
                }
            },
        },
        {
            "id": "e5",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_x",
                    "status": "succeeded",
                    "amount_received": 1900,
                    "currency": "usd",
                    "metadata": {"order_id": chk["order_id"]},
                }
            },
        },
    ):
        raw = json.dumps(bad_ev).encode("utf-8")
        r_wh = client.post(
            "/api/payments/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": _sign_wh(raw)},
        )
        assert r_wh.status_code == 200
        assert r_wh.json()["unlocked"] is False
    assert client.get(f"/api/payments/status/{sid}", headers=headers).json()["unlocked"] is False


def test_t5_followup_catastro_and_slot_tweak_preserve_comparison_and_api_visibility(client: TestClient):
    sec_xml = (
        "<consulta_dnprc><bico><bi><dt><np>MADRID</np><nm>MADRID</nm></dt>"
        "<debi><luso>Residencial</luso><sfc>130,00</sfc></debi></bi></bico></consulta_dnprc>"
    )
    app.dependency_overrides[get_catastro_fetcher] = lambda: (lambda _u: sec_xml)
    headers = _register_and_headers(client, "t5comp@example.com")

    r_comp = client.post(
        "/api/assistant/message",
        json={"message": "Compara escenarios para piso 110 m2 en Madrid"},
        headers=headers,
    )
    assert r_comp.status_code == 200
    b_comp = r_comp.json()
    sid = b_comp["session_id"]
    inv_110 = b_comp["preliminary_estimate"]["inversion_total"]

    # Follow-up consulta_catastro returns non-null refreshed preliminary_estimate and scenario_comparison
    r_cat = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Consulta ref 9872023VH5797S0001WX"},
        headers=headers,
    )
    assert r_cat.status_code == 200
    b_cat = r_cat.json()
    assert b_cat["intent"] == "consulta_catastro"
    assert b_cat["preliminary_estimate"] is not None
    assert b_cat["scenario_comparison"] is not None
    assert b_cat["preliminary_estimate"]["inversion_total"] > inv_110

    # Unprompted slot tweak on comparar_escenarios session with medidas_ids=[] keeps comparison alive
    r_tweak = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Por cierto, tengo letra G"},
        headers=headers,
    )
    assert r_tweak.status_code == 200
    b_tweak = r_tweak.json()
    assert b_tweak["intent"] == "comparar_escenarios"
    assert b_tweak["collected_params"]["letra_actual"] == "G"
    assert b_tweak["preliminary_estimate"] is not None
    assert b_tweak["scenario_comparison"] is not None

    # Paid /report and /report/html work cleanly at 200 after the slot tweak
    def stripe_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={"id": "cs_t5_comp_1", "url": "https://checkout.stripe.test/pay/cs_t5_comp_1"},
            )
        if req.method == "GET" and req.url.path == "/v1/checkout/sessions/cs_t5_comp_1":
            return httpx.Response(
                200,
                json={
                    "id": "cs_t5_comp_1",
                    "payment_status": "paid",
                    "status": "complete",
                    "amount_total": 1900,
                    "currency": "eur",
                },
            )
        return httpx.Response(404, json={})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(stripe_handler)
    )
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()
    conf = client.post("/api/payments/confirm", json={"order_id": chk["order_id"]}, headers=headers)
    assert conf.status_code == 200

    rep = client.get(f"/api/assistant/sessions/{sid}/report", headers=headers)
    assert rep.status_code == 200
    assert rep.json()["input"]["superficie_m2"] == 130.0
    assert rep.json()["input"]["letra_actual"] == "G"
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=headers).status_code == 200


def test_t5_web_app_js_keep_prior_results_includes_consulta_catastro():
    js_path = Path(__file__).resolve().parents[1] / "web" / "app.js"
    js_text = js_path.read_text(encoding="utf-8")
    assert 'intent === "consulta_catastro"' in js_text


def test_t5_checkout_malformed_redirect_ports_return_422(client: TestClient):
    headers = _register_and_headers(client, "t5ports@example.com")
    sid = client.post(
        "/api/assistant/message",
        json={"message": "Casa 120 m2 en Madrid, SATE y aerotermia"},
        headers=headers,
    ).json()["session_id"]

    def handler(_req: httpx.Request) -> httpx.Response:
        raise AssertionError("Stripe should not be called for malformed redirect ports")

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(handler)
    )

    for bad_port_url in (
        "http://testserver:99999/ok",
        "http://testserver:abc/ok",
        "http://localhost:99999/ok",
        "http://testserver:-1/ok",
    ):
        r_succ = client.post(
            "/api/payments/checkout",
            json={"session_id": sid, "success_url": bad_port_url},
            headers=headers,
        )
        assert r_succ.status_code == 422, bad_port_url

        r_canc = client.post(
            "/api/payments/checkout",
            json={"session_id": sid, "cancel_url": bad_port_url},
            headers=headers,
        )
        assert r_canc.status_code == 422, bad_port_url


def test_t5_webhook_non_string_scalar_ids_never_500(client: TestClient):
    headers = _register_and_headers(client, "t5nonstring@example.com")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={"id": "cs_t5_nonstring_1", "url": "https://checkout.stripe.test/pay/cs_t5_nonstring_1"},
            )
        return httpx.Response(404, json={})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(handler)
    )

    sid = client.post(
        "/api/assistant/message",
        json={"message": "Casa 120 m2 en Madrid, SATE y aerotermia"},
        headers=headers,
    ).json()["session_id"]
    chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers).json()

    non_string_payloads = []
    for bad_id in ([], {}, 123):
        non_string_payloads.extend(
            [
                {
                    "id": "evt_cs_bad_ids",
                    "type": "checkout.session.completed",
                    "data": {
                        "object": {
                            "id": bad_id,
                            "client_reference_id": bad_id,
                            "payment_status": "paid",
                            "payment_intent": bad_id,
                            "metadata": {"order_id": bad_id},
                        }
                    },
                },
                {
                    "id": "evt_pi_bad_ids",
                    "type": "payment_intent.succeeded",
                    "data": {
                        "object": {
                            "id": bad_id,
                            "status": "succeeded",
                            "metadata": {"order_id": bad_id},
                        }
                    },
                },
            ]
        )

    for ev in non_string_payloads:
        raw = json.dumps(ev).encode("utf-8")
        r = client.post(
            "/api/payments/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": _sign_wh(raw)},
        )
        assert r.status_code in (200, 400), ev
        if r.status_code == 200:
            assert r.json()["unlocked"] is False

    # Valid order_id in metadata with non-string payment_intent must not raise sqlite3.InterfaceError
    ev_valid_order_bad_pi = {
        "id": "evt_cs_valid_order_bad_pi",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": [],
                "payment_status": "paid",
                "payment_intent": {"id": []},
                "amount_total": 1900,
                "currency": "eur",
                "metadata": {"order_id": chk["order_id"]},
            }
        },
    }
    raw_ok = json.dumps(ev_valid_order_bad_pi).encode("utf-8")
    r_ok = client.post(
        "/api/payments/webhook",
        content=raw_ok,
        headers={"Content-Type": "application/json", "Stripe-Signature": _sign_wh(raw_ok)},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["unlocked"] is True


# --- Iteration 2 Challenger Gap Regression Tests ---

def test_t5_redirect_url_blocks_spoofed_host_header_and_scheme_downgrade(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    # 1. Scheme downgrade (https -> http) rejected on matching host and on loopback
    for bad_downgrade, app_base, req_base in (
        ("http://app.example.com/?payment=success", "https://app.example.com", "https://app.example.com"),
        ("http://127.0.0.1:8000/?payment=success", "https://localhost:8000", "https://localhost:8000"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            _validate_redirect_url(
                bad_downgrade,
                field_name="success_url",
                app_base_url=app_base,
                request_base_url=req_base,
            )
        assert exc_info.value.status_code == 422

    # Same-scheme match continues to work
    assert (
        _validate_redirect_url(
            "https://app.example.com/?payment=success",
            field_name="success_url",
            app_base_url="https://app.example.com",
            request_base_url="https://app.example.com",
        )
        == "https://app.example.com/?payment=success"
    )

    # 2. Spoofed Host header on /api/payments/checkout must NOT authorize external redirect
    headers = _register_and_headers(client, "t5host@example.com")
    sid = client.post(
        "/api/assistant/message",
        json={"message": "Casa 120 m2 en Madrid, SATE y aerotermia"},
        headers=headers,
    ).json()["session_id"]

    def stripe_ok(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={"id": "cs_t5_host_ok", "url": "https://checkout.stripe.test/pay/cs_t5_host_ok"},
            )
        return httpx.Response(404, json={})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(stripe_ok)
    )

    for app_base in ("http://testserver", "https://app.example.com"):
        monkeypatch.setenv("APP_BASE_URL", app_base)
        r_evil = client.post(
            "/api/payments/checkout",
            json={"session_id": sid, "success_url": "https://evil.example/steal"},
            headers={**headers, "Host": "evil.example"},
        )
        assert r_evil.status_code == 422, (app_base, r_evil.text)

        r_evil_http = client.post(
            "/api/payments/checkout",
            json={"session_id": sid, "cancel_url": "http://evil.example/steal"},
            headers={**headers, "Host": "evil.example"},
        )
        assert r_evil_http.status_code == 422, (app_base, r_evil_http.text)

    # TestClient default host (testserver) & configured APP_BASE_URL still succeed
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:8000")
    r_testserver = client.post(
        "/api/payments/checkout",
        json={"session_id": sid, "success_url": "http://testserver/?payment=success"},
        headers=headers,
    )
    assert r_testserver.status_code == 200


def test_t5_stripe_malformed_json_and_expanded_payment_intent_safety(client: TestClient):
    headers = _register_and_headers(client, "t5stripeparse@example.com")
    sid = client.post(
        "/api/assistant/message",
        json={"message": "Casa 120 m2 en Madrid, SATE y aerotermia"},
        headers=headers,
    ).json()["session_id"]

    # 1. checkout malformed responses -> 502 (never 500)
    bad_checkout_responses = [
        httpx.Response(200, text="<html>bad gateway</html>", headers={"Content-Type": "text/html"}),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"id": ["cs_list"], "url": "https://checkout.stripe.test/pay/1"}),
        httpx.Response(200, json={"id": "cs_ok", "url": {"bad": "url"}}),
        httpx.Response(200, json={"id": "   ", "url": "https://checkout.stripe.test/pay/1"}),
    ]
    for resp_obj in bad_checkout_responses:
        app.dependency_overrides[get_stripe_client] = lambda r=resp_obj: httpx.Client(
            base_url="https://api.stripe.test", transport=httpx.MockTransport(lambda _req, _r=r: _r)
        )
        r = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
        assert r.status_code == 502, r.text

    # 2. checkout with expanded payment_intent dict extracts id safely into SQLite
    confirm_response_mode = {"mode": "invalid_json"}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={
                    "id": "cs_dict_pi",
                    "url": "https://checkout.stripe.test/pay/cs_dict_pi",
                    "payment_intent": {"id": "pi_expanded_1"},
                },
            )
        if req.method == "GET" and req.url.path == "/v1/checkout/sessions/cs_dict_pi":
            if confirm_response_mode["mode"] == "invalid_json":
                return httpx.Response(200, text="not-json")
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={})

    app.dependency_overrides[get_stripe_client] = lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(handler)
    )

    r_ok = client.post("/api/payments/checkout", json={"session_id": sid}, headers=headers)
    assert r_ok.status_code == 200
    order = get_payment_order_by_id(r_ok.json()["order_id"])
    assert order is not None
    assert order["stripe_payment_intent_id"] == "pi_expanded_1"

    # 3. confirm with invalid JSON or non-dict JSON -> 502 (never 500)
    r_conf_bad_json = client.post(
        "/api/payments/confirm",
        json={"order_id": r_ok.json()["order_id"]},
        headers=headers,
    )
    assert r_conf_bad_json.status_code == 502

    confirm_response_mode["mode"] = "list_json"
    r_conf_list = client.post(
        "/api/payments/confirm",
        json={"order_id": r_ok.json()["order_id"]},
        headers=headers,
    )
    assert r_conf_list.status_code == 502


def test_t5_negations_with_infinitives_and_no_solo_quiero_preserve_measures():
    base_state = {
        "params": {
            "superficie_m2": 120.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "D",
            "letra_actual": "F",
            "regimen_territorial": "espana_general",
            "medidas_ids": ["envolvente_sate", "aerotermia", "fotovoltaica"],
        }
    }

    t_inf_1 = process_assistant_turn("no quiero poner ventanas ni placas", state=base_state)
    assert set(t_inf_1.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia"}

    t_inf_2 = process_assistant_turn("no quiero incluir aerotermia", state=base_state)
    assert set(t_inf_2.collected_params["medidas_ids"]) == {"envolvente_sate", "fotovoltaica"}

    t_inf_3 = process_assistant_turn("no quiero añadir SATE", state=base_state)
    assert set(t_inf_3.collected_params["medidas_ids"]) == {"aerotermia", "fotovoltaica"}

    t_inf_4 = process_assistant_turn("no necesito meter placas", state=base_state)
    assert set(t_inf_4.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia"}

    t_inf_5 = process_assistant_turn("no quiero instalar aerotermia pero añade ventanas", state=base_state)
    assert set(t_inf_5.collected_params["medidas_ids"]) == {
        "envolvente_sate",
        "fotovoltaica",
        "ventanas_eficientes",
    }

    # "No solo quiero SATE, añade ventanas" must preserve existing measures
    t_no_solo = process_assistant_turn("No solo quiero SATE, añade ventanas", state=base_state)
    assert set(t_no_solo.collected_params["medidas_ids"]) == {
        "envolvente_sate",
        "aerotermia",
        "fotovoltaica",
        "ventanas_eficientes",
    }

    # Positive "solo quiero SATE" still replaces
    t_solo = process_assistant_turn("solo quiero SATE", state=base_state)
    assert t_solo.collected_params["medidas_ids"] == ["envolvente_sate"]


def test_t5_nlu_target_letra_midsession_regime_navarra_pueblo_and_personalizado_pct():
    # 1. Target CEE letter must not be captured as letra_actual
    for goal_phrase in (
        "Casa 120 m2 en Madrid con SATE para llegar a letra B",
        "Casa 120 m2 en Madrid con SATE para alcanzar letra A",
        "Casa 120 m2 en Madrid con SATE para subir a letra B",
        "Casa 120 m2 en Madrid con SATE, objetivo letra B",
        "Casa 120 m2 en Madrid con SATE para conseguir letra B",
    ):
        tx = process_assistant_turn(goal_phrase)
        assert tx.collected_params["letra_actual"] is None, goal_phrase

    t_both = process_assistant_turn("Casa 120 m2 en Madrid con letra F y SATE para llegar a letra B")
    assert t_both.collected_params["letra_actual"] == "F"

    # 2. Mid-session regime change question recalculates while definitional/eligibility Q&A stays consulta_catalogo
    t_madrid = process_assistant_turn("Casa 120 m2 en Madrid con SATE y aerotermia")
    assert t_madrid.collected_params["regimen_territorial"] == "espana_general"

    t_foral_q = process_assistant_turn("¿Y cuánto sale en régimen foral?", state={"params": t_madrid.collected_params})
    assert t_foral_q.intent == "estimacion_preliminar"
    assert t_foral_q.collected_params["regimen_territorial"] == "navarra_foral"
    assert t_foral_q.preliminary_estimate is not None

    for qa_q in (
        "¿Qué es el régimen foral?",
        "¿Cuáles son los requisitos del régimen foral?",
    ):
        t_qa = process_assistant_turn(qa_q, state={"params": t_madrid.collected_params})
        assert t_qa.intent == "consulta_catalogo", qa_q
        assert t_qa.collected_params["regimen_territorial"] == "espana_general", qa_q

    # 3. Follow-up "Está en un pueblo" preserves navarra_foral, while upgrading espana_general -> rural
    t_nav = process_assistant_turn("Casa 120 m2 en Navarra con SATE y aerotermia")
    assert t_nav.collected_params["regimen_territorial"] == "navarra_foral"
    t_nav_pueblo = process_assistant_turn("Está en un pueblo", state={"params": t_nav.collected_params})
    assert t_nav_pueblo.collected_params["regimen_territorial"] == "navarra_foral"

    t_mad_pueblo = process_assistant_turn("Está en un pueblo", state={"params": t_madrid.collected_params})
    assert t_mad_pueblo.collected_params["regimen_territorial"] == "rural_reto_demografico"

    # 4. Personalizado % anchors near personalizado rather than picking earlier financing %
    t_pers = process_assistant_turn(
        "Casa 120 m2 en Madrid con financiacion del 50%, regimen personalizado 40% tope 12.000 y SATE"
    )
    assert t_pers.collected_params["regimen_territorial"] == "personalizado"
    assert t_pers.collected_params["financiado_pct"] == 50.0
    assert t_pers.collected_params["subvencion_personalizada_pct"] == 40.0
    assert t_pers.collected_params["tope_personalizado_eur"] == 12000.0


def test_t5_catastro_json_rejects_boolean_sfc():
    payload_multi = json.dumps(
        {
            "consulta_dnprcResult": {
                "bico": {
                    "bi": [{"debi": {"sfc": True, "luso": "Residencial"}} for _ in range(12)]
                }
            }
        }
    )
    res_multi = consultar_referencia_catastral("9872023VH5797S0001WX", fetcher=lambda _u: payload_multi)
    assert res_multi["encontrado"] is False
    assert res_multi["superficie_m2"] is None

    payload_flat = json.dumps({"consulta_dnprcResult": {"superficie_m2": True, "sfc": True}})
    res_flat = consultar_referencia_catastral("9872023VH5797S0001WX", fetcher=lambda _u: payload_flat)
    assert res_flat["encontrado"] is False
    assert res_flat["superficie_m2"] is None


# --- Iteration 3 Challenger Gap Regression Tests ---

def test_t5_sin_with_infinitive_negations_exclude_measures():
    base_state = {
        "params": {
            "superficie_m2": 120.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "D",
            "letra_actual": "F",
            "regimen_territorial": "espana_general",
            "medidas_ids": ["envolvente_sate", "aerotermia", "fotovoltaica"],
        }
    }
    base_no_fv = {
        "params": {
            **base_state["params"],
            "medidas_ids": ["envolvente_sate", "aerotermia"],
        }
    }

    t1 = process_assistant_turn("sin poner ventanas", state=base_state)
    assert set(t1.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia", "fotovoltaica"}

    t2 = process_assistant_turn("sin instalar aerotermia", state=base_state)
    assert set(t2.collected_params["medidas_ids"]) == {"envolvente_sate", "fotovoltaica"}

    t3 = process_assistant_turn("sin incluir placas", state=base_state)
    assert set(t3.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia"}

    t3b = process_assistant_turn("sin incluir placas", state=base_no_fv)
    assert set(t3b.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia"}

    t4 = process_assistant_turn("sin meter cubierta ni poner ventanas", state=base_state)
    assert set(t4.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia", "fotovoltaica"}

    t5 = process_assistant_turn("sin añadir SATE", state=base_state)
    assert set(t5.collected_params["medidas_ids"]) == {"aerotermia", "fotovoltaica"}

    t6 = process_assistant_turn("sin tener que poner ventanas ni aplicar fotovoltaica", state=base_state)
    assert set(t6.collected_params["medidas_ids"]) == {"envolvente_sate", "aerotermia"}

    t7 = process_assistant_turn("sin instalar aerotermia, añade ventanas", state=base_state)
    assert set(t7.collected_params["medidas_ids"]) == {
        "envolvente_sate",
        "fotovoltaica",
        "ventanas_eficientes",
    }


def test_t5_no_quiero_solo_and_unicamente_preserve_measures():
    base_state = {
        "params": {
            "superficie_m2": 120.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "D",
            "letra_actual": "F",
            "regimen_territorial": "espana_general",
            "medidas_ids": ["envolvente_sate", "aerotermia", "fotovoltaica"],
        }
    }

    expected_preserved_plus_win = {
        "envolvente_sate",
        "aerotermia",
        "fotovoltaica",
        "ventanas_eficientes",
    }

    for msg in (
        "No quiero solo SATE, añade ventanas",
        "No necesito solo SATE, añade ventanas",
        "No deseo solo SATE, añade ventanas",
        "No busco solo SATE, añade ventanas",
        "No me interesa solo SATE, añade ventanas",
        "No quiero únicamente SATE, añade ventanas",
        "No necesito únicamente SATE, añade ventanas",
        "No únicamente quiero SATE, añade ventanas",
    ):
        tx = process_assistant_turn(msg, state=base_state)
        assert set(tx.collected_params["medidas_ids"]) == expected_preserved_plus_win, msg

    t_no_solo_env = process_assistant_turn("No solo envolvente, también cubierta", state=base_state)
    assert set(t_no_solo_env.collected_params["medidas_ids"]) == {
        "envolvente_sate",
        "cubierta_aislamiento",
        "ventanas_eficientes",
        "aerotermia",
        "fotovoltaica",
    }

    # Positive exclusive phrasing still replaces measures
    for replace_msg in (
        "solo SATE",
        "solo quiero SATE",
        "únicamente SATE",
        "no quiero aerotermia, solo SATE",
    ):
        tx = process_assistant_turn(replace_msg, state=base_state)
        assert tx.collected_params["medidas_ids"] == ["envolvente_sate"], replace_msg


def test_t5_desire_target_cee_letter_does_not_overwrite_letra_actual():
    for msg, expected in (
        ("Casa 120 m2 en Madrid, tengo una F y quiero una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid, tengo una F y me gustaria una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid, mi vivienda es letra F y necesito sacar una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid, ahora tiene una F y aspiro a una calificacion energetica B con SATE", "F"),
        ("Casa 120 m2 en Madrid, quiero una letra B y tengo una F con SATE", "F"),
        ("Casa 120 m2 en Madrid con SATE y quiero una letra B", None),
        ("Casa 120 m2 en Madrid con SATE, quisiera lograr una etiqueta A", None),
        ("Casa 120 m2 en Madrid con SATE, busco obtener una clase energetica B", None),
        ("Casa 120 m2 en Madrid, tengo una F con SATE", "F"),
        ("Casa 120 m2 en Madrid, mi vivienda es letra F con SATE", "F"),
        ("Casa 120 m2 en Madrid, ahora tiene una F con SATE", "F"),
    ):
        tx = process_assistant_turn(msg)
        assert tx.collected_params["letra_actual"] == expected, msg


# --- Iteration 4 Challenger Gap Regression Tests ---

def test_t5_negated_solo_and_unicamente_with_infinitives_and_imperatives_preserve_measures():
    base_state = {
        "params": {
            "superficie_m2": 120.0,
            "tipo_vivienda": "unifamiliar",
            "zona_climatica": "D",
            "letra_actual": "F",
            "regimen_territorial": "espana_general",
            "medidas_ids": ["envolvente_sate", "aerotermia", "fotovoltaica"],
        }
    }

    expected_preserved_plus_win = {
        "envolvente_sate",
        "aerotermia",
        "fotovoltaica",
        "ventanas_eficientes",
    }

    for msg in (
        "No quiero poner solo SATE, añade ventanas",
        "No pongas solo SATE, añade ventanas",
        "No me pongas solo SATE, pon también ventanas",
        "No quiero tener que poner solo SATE, añade ventanas",
        "No quiero poner únicamente SATE, añade ventanas",
        "No pongas únicamente SATE, añade ventanas",
        "No me pongas únicamente SATE, pon también ventanas",
        "No quiero tener que poner únicamente SATE, añade ventanas",
        "Tampoco pongas solo SATE, añade ventanas",
        "Ni pongas solo SATE, añade ventanas",
        "Tampoco quiero tener que poner solo SATE, añade ventanas",
        "No prefiero poner solo SATE, añade ventanas",
        "No pretendo poner solo SATE, añade ventanas",
    ):
        tx = process_assistant_turn(msg, state=base_state)
        assert set(tx.collected_params["medidas_ids"]) == expected_preserved_plus_win, msg

    expected_env_plus_prior = {
        "envolvente_sate",
        "cubierta_aislamiento",
        "ventanas_eficientes",
        "aerotermia",
        "fotovoltaica",
    }
    for env_msg in (
        "No pongas solo envolvente, pon también aerotermia",
        "No quiero poner solo envolvente, añade aerotermia",
    ):
        tx_env = process_assistant_turn(env_msg, state=base_state)
        assert set(tx_env.collected_params["medidas_ids"]) == expected_env_plus_prior, env_msg

    # Positive exclusive phrasing still replaces measures
    for replace_msg in (
        "solo SATE",
        "solo quiero SATE",
        "solo quiero poner SATE",
        "únicamente SATE",
        "no quiero aerotermia, solo SATE",
        "no pongas aerotermia, solo SATE",
    ):
        tx_rep = process_assistant_turn(replace_msg, state=base_state)
        assert tx_rep.collected_params["medidas_ids"] == ["envolvente_sate"], replace_msg


def test_t5_desire_verbs_and_actualmente_tengo_f_con_sate():
    for msg, expected in (
        ("Casa 120 m2 en Madrid, tengo una F y me interesa una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid, tengo una F y prefiero una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid, tengo una F y pretendo una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid, tengo una F y espero una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid, tengo una F y querría una letra B con SATE", "F"),
        ("Casa 120 m2 en Madrid con SATE y me interesa una letra B", None),
        ("Casa 120 m2 en Madrid con SATE, prefiero alcanzar una etiqueta B", None),
        ("Casa 120 m2 en Madrid con SATE, pretendo lograr una calificación B", None),
        ("Casa 120 m2 en Madrid, quiero una letra B y actualmente tengo F con SATE", "F"),
        ("Casa 120 m2 en Madrid, actualmente tengo F con SATE", "F"),
        ("Casa 120 m2 en Madrid, actualmente tiene F con SATE", "F"),
        ("Casa 120 m2 en Madrid, tengo F con SATE", "F"),
        ("Casa 120 m2 en Madrid, tiene F con SATE", "F"),
        ("Tengo a 2 técnicos para piso 90 m2 en Madrid con ventanas", None),
        ("Mi casa de 120 m2 tiene e incluye SATE en Madrid", None),
        ("Actualmente tengo a 2 operarios en casa 120 m2 en Madrid con SATE", None),
    ):
        tx = process_assistant_turn(msg)
        assert tx.collected_params["letra_actual"] == expected, msg

