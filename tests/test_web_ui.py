from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from api.assistant import get_catastro_fetcher
from api.db import init_db
from api.main import app
from api.payments import get_stripe_client
from simulador.assistant import build_simulation_input_from_state
from simulador.engine import run_simulation

BASE_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "web_ui_test.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.delenv("SIMULADOR_DB_PATH", raising=False)
    monkeypatch.setenv("AUTH_SECRET", "test-auth-secret-web-ui-m3")
    monkeypatch.setenv("SESSION_TTL_HOURS", "24")
    monkeypatch.setenv("REPORT_PRICE_CENTS", "1900")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_web_ui_mock")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_web_ui_mock")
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


def _mock_stripe_client(
    *,
    paid: bool = True,
    checkout_session_id: str = "cs_test_webui_001",
    checkout_url: str = "https://checkout.stripe.test/c/pay/cs_test_webui_001",
    captured_checkout_form: dict | None = None,
):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/checkout/sessions":
            if captured_checkout_form is not None:
                parsed = parse_qs(request.content.decode("utf-8"))
                captured_checkout_form.update({k: v[0] if len(v) == 1 else v for k, v in parsed.items()})
            return httpx.Response(
                200,
                json={
                    "id": checkout_session_id,
                    "url": checkout_url,
                    "status": "open",
                    "payment_status": "unpaid",
                },
            )
        if request.method == "GET" and request.url.path == f"/v1/checkout/sessions/{checkout_session_id}":
            return httpx.Response(
                200,
                json={
                    "id": checkout_session_id,
                    "status": "complete" if paid else "open",
                    "payment_status": "paid" if paid else "unpaid",
                    "payment_intent": "pi_test_webui_001" if paid else None,
                    "amount_total": int(captured_checkout_form.get("line_items[0][price_data][unit_amount]", 1900))
                    if captured_checkout_form
                    else 1900,
                    "currency": "eur",
                },
            )
        return httpx.Response(404, json={"error": {"message": "Not found"}})

    def _override():
        with httpx.Client(
            base_url="https://api.stripe.test",
            transport=httpx.MockTransport(handler),
        ) as stripe_http:
            yield stripe_http

    return _override


def test_served_static_assets_dom_hooks_and_js_syntax(client: TestClient):
    r_html = client.get("/")
    assert r_html.status_code == 200
    assert "text/html" in r_html.headers.get("content-type", "")
    html = r_html.text

    # Classic F1 preservation checks
    assert "Simulador de Rehabilitación" in html
    assert 'id="classic-view"' in html
    for classic_id in (
        "preset-select",
        "btn-export-json",
        "input-import-json",
        "btn-print",
        "nombre-proyecto",
        "superficie-m2",
        "tipo-vivienda",
        "zona-climatica",
        "letra-actual",
        "regimen-territorial",
        "partidas-tbody",
        "cashflow-tbody",
        "optimizer-tbody",
        "checklist-tbody",
    ):
        assert f'id="{classic_id}"' in html

    # Exactly 5 classic .tab-btn and 5 .tab-panel elements (no collisions with F9 UI)
    tab_btns = re.findall(r'class="tab-btn(?:\s+[^"]*)?"', html)
    tab_panels = re.findall(r'class="tab-panel(?:\s+[^"]*)?"', html)
    assert len(tab_btns) == 5
    assert len(tab_panels) == 5
    for tab_name in ("partidas", "flujo", "optimizador", "informe", "cps"):
        assert f'data-tab="{tab_name}"' in html
        assert f'id="tab-{tab_name}"' in html

    # F9 Assistant, Auth, Paywall & Report DOM hooks
    for f9_id in (
        "btn-mode-classic",
        "btn-mode-assistant",
        "btn-banner-open-assistant",
        "btn-open-auth",
        "auth-user-chip",
        "auth-user-email",
        "btn-logout",
        "assistant-view",
        "assistant-messages",
        "assistant-form",
        "assistant-input",
        "btn-assistant-send",
        "assistant-usar-ia",
        "btn-new-session",
        "assistant-missing-box",
        "assistant-catastro-card",
        "assistant-estimate-card",
        "btn-apply-to-classic",
        "assistant-comparison-card",
        "assistant-comparison-tbody",
        "assistant-paywall-card",
        "paywall-price-label",
        "paywall-locked-box",
        "paywall-unlocked-box",
        "btn-paywall-auth",
        "btn-paywall-checkout",
        "btn-report-html-link",
        "btn-print-assistant-report",
        "assistant-full-report-container",
        "auth-modal",
        "auth-tab-login",
        "auth-tab-register",
        "auth-nombre",
        "auth-email",
        "auth-password",
        "auth-error",
        "btn-auth-submit",
    ):
        assert f'id="{f9_id}"' in html

    # Served JS & API bindings + XSS protections
    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    js = r_js.text
    for expected_js in (
        "function escapeHtml",
        'typeof Chart === "undefined"',
        'credentials: "same-origin"',
        'storageRemove("cps_auth_token")',
        "cps_assistant_session_id",
        "cps_pending_order_id",
        "{CHECKOUT_SESSION_ID}",
        "/api/auth/login",
        "/api/auth/register",
        "/api/auth/me",
        "/api/auth/logout",
        "/api/payments/config",
        "/api/payments/checkout",
        "/api/payments/confirm",
        "/api/assistant/message",
        "/api/assistant/sessions/",
        "/report/html",
        "history.replaceState",
        "function clearAssistantSessionDisplay",
        "new Map((inp.partidas || [])",
        ".filter((p) => p.activa)",
        "orig ? orig.cantidad : 0",
        'orig ? orig.unidad : ""',
        "if (!state.assistant.fullReport)",
    ):
        assert expected_js in js

    # Served CSS & [hidden] / print / responsive guards
    r_css = client.get("/static/styles.css")
    assert r_css.status_code == 200
    css = r_css.text
    assert "@media print" in css
    base_css, print_css = css.split("@media print", 1)
    assert re.search(r"(?:^|\n)\s*\[hidden\]\s*\{[^}]*display:\s*none\s*!important\s*;", base_css)
    for component_cls in (
        ".btn",
        ".field",
        ".field-grid-2",
        ".alerts-container",
        ".assistant-missing-box",
        ".params-chips",
    ):
        assert component_cls in base_css
    assert "#classic-view[hidden]" in css
    assert "#assistant-view[hidden]" in css
    assert ".modal-backdrop" in css
    assert ".assistant-shell" in css
    assert re.search(
        r"#classic-view\[hidden\],\s*#assistant-view\[hidden\],\s*\.modal-backdrop\s*\{[^}]*display:\s*none\s*!important\s*;",
        print_css,
    )
    assert re.search(r"\.tab-panel\[hidden\]\s*\{[^}]*display:\s*block\s*!important\s*;", print_css)

    # Node syntax check if available
    node_bin = shutil.which("node")
    if node_bin:
        proc = subprocess.run(
            [node_bin, "--check", str(BASE_DIR / "web" / "app.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_classic_simulator_f1_anonymous_preservation(client: TestClient):
    assert client.get("/").status_code == 200
    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    assert len(r_cat.json()["partidas_default"]) >= 7

    r_pre = client.get("/api/presets")
    assert r_pre.status_code == 200
    preset_input = r_pre.json()["presets"][0]["input"]

    r_sim = client.post("/api/simulate", json=preset_input)
    assert r_sim.status_code == 200
    assert r_sim.json()["inversion_total"] > 0

    r_opt = client.post("/api/optimize", json=preset_input)
    assert r_opt.status_code == 200
    assert len(r_opt.json()["escenarios"]) == 6

    r_rep = client.post("/api/report", json={"input": preset_input, "usar_ia": False})
    assert r_rep.status_code == 200
    assert r_rep.json()["origen_narrativa"] == "determinista"

    r_val = client.get("/api/catastro/validar", params={"referencia": "9872023VH5797S0001WX"})
    assert r_val.status_code == 200
    assert r_val.json()["valida"] is True


def test_multiturn_assistant_flow_engine_parity_and_recovery(client: TestClient):
    # Turn 1: incomplete query triggers missing_fields
    r_t1 = client.post(
        "/api/assistant/message",
        json={"message": "Quiero rehabilitar mi vivienda y cambiar las ventanas", "usar_ia": False},
    )
    assert r_t1.status_code == 200
    t1 = r_t1.json()
    sid = t1["session_id"]
    assert t1["intent"] == "consulta_datos"
    assert t1["needs_more_info"] is True
    assert "superficie_m2" in t1["missing_fields"]
    assert "zona_climatica" in t1["missing_fields"]
    assert t1["preliminary_estimate"] is None

    # Turn 2: complete slots -> preliminary_estimate matches run_simulation()
    r_t2 = client.post(
        "/api/assistant/message",
        json={
            "session_id": sid,
            "message": "Es una casa unifamiliar de 140 m2 en Navarra y quiero SATE y aerotermia",
            "usar_ia": False,
        },
    )
    assert r_t2.status_code == 200
    t2 = r_t2.json()
    assert t2["needs_more_info"] is False
    assert t2["missing_fields"] == []
    assert t2["preliminary_estimate"] is not None

    expected_sim = run_simulation(
        build_simulation_input_from_state(t2["collected_params"], t2["catastro_result"])
    )
    est = t2["preliminary_estimate"]
    assert est["inversion_total"] == pytest.approx(expected_sim.inversion_total)
    assert est["ayudas_y_fiscales_total"] == pytest.approx(expected_sim.ayudas_y_fiscales_total)
    assert est["inversion_neta_propietario"] == pytest.approx(expected_sim.inversion_neta_propietario)
    assert est["letra_estimada"] == expected_sim.letra_estimada

    # Turn 3: follow-up catalog Q&A
    r_t3 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "¿Qué requisitos tiene la deducción de IRPF?", "usar_ia": False},
    )
    assert r_t3.status_code == 200
    assert r_t3.json()["intent"] == "consulta_catalogo"

    # Turn 4: scenario comparison
    r_t4 = client.post(
        "/api/assistant/message",
        json={"session_id": sid, "message": "Compara los escenarios para esta vivienda", "usar_ia": False},
    )
    assert r_t4.status_code == 200
    t4 = r_t4.json()
    assert t4["intent"] == "comparar_escenarios"
    assert t4["scenario_comparison"] is not None
    assert len(t4["scenario_comparison"]["escenarios"]) == 6
    assert "mejor_payback" in t4["scenario_comparison"]
    assert "mejor_van" in t4["scenario_comparison"]
    assert "mayor_cobertura" in t4["scenario_comparison"]

    # Session detail recovery (simulating browser reload)
    r_rec = client.get(f"/api/assistant/sessions/{sid}")
    assert r_rec.status_code == 200
    rec = r_rec.json()
    assert len(rec["messages"]) == 8  # 4 user + 4 assistant
    assert rec["preliminary_estimate"] is not None
    assert rec["scenario_comparison"] is not None


def test_assistant_catastro_sec_and_navarra_offline_mocked(client: TestClient):
    def fake_catastro_fetcher(url: str):
        if "catastro.meh.es" in url:
            return """<?xml version="1.0" encoding="utf-8"?>
            <consulta_dnprc xmlns="http://www.catastro.meh.es/">
              <bico>
                <bi>
                  <dt><np>ZARAGOZA</np><nm>ZARAGOZA</nm></dt>
                  <debi><luso>Residencial</luso><sfc>115,00</sfc></debi>
                </bi>
              </bico>
            </consulta_dnprc>"""
        if "tracasa" in url or "navarra" in url:
            return "<table><tr><td>Superficie Construida</td><td>148,50 m²</td></tr></table>"
        raise AssertionError(f"Unexpected URL: {url}")

    app.dependency_overrides[get_catastro_fetcher] = lambda: fake_catastro_fetcher

    r_sec = client.post(
        "/api/assistant/message",
        json={
            "message": "Consulta la referencia catastral 9872023VH5797S0001WX para un piso con ventanas y aerotermia en Zaragoza",
            "usar_ia": False,
        },
    )
    assert r_sec.status_code == 200
    sec_data = r_sec.json()
    assert sec_data["catastro_result"]["encontrado"] is True
    assert sec_data["catastro_result"]["referencia"] == "9872023VH5797S0001WX"
    assert sec_data["catastro_result"]["superficie_m2"] == 115.0
    assert sec_data["catastro_result"]["municipio"] == "ZARAGOZA"
    assert sec_data["collected_params"]["superficie_m2"] == 115.0
    assert sec_data["preliminary_estimate"] is not None

    r_nav = client.post(
        "/api/assistant/message",
        json={
            "message": "Parcela de Navarra municipio 220 poligono 7 parcela 1097 casa unifamiliar con SATE",
            "usar_ia": False,
        },
    )
    assert r_nav.status_code == 200
    nav_data = r_nav.json()
    assert nav_data["catastro_result"]["encontrado"] is True
    assert nav_data["catastro_result"]["parcela_navarra"] == {"cod_muni": 220, "poligono": 7, "parcela": 1097}
    assert nav_data["catastro_result"]["superficie_m2"] == 148.5
    assert nav_data["preliminary_estimate"] is not None


def test_auth_paywall_gating_stripe_checkout_configurable_price_and_xss_safe_report(
    client: TestClient,
    monkeypatch,
):
    monkeypatch.setenv("REPORT_PRICE_CENTS", "2500")
    monkeypatch.setenv("REPORT_CURRENCY", "eur")

    r_cfg = client.get("/api/payments/config")
    assert r_cfg.status_code == 200
    cfg = r_cfg.json()
    assert cfg["price_cents"] == 2500
    assert cfg["price_eur"] == 25.0
    assert cfg["currency"] == "eur"
    assert cfg["stripe_configured"] is True

    # Anonymous user creates an assistant session with XSS-like string
    xss_probe = "<script>alert('xss')</script>"
    r_msg = client.post(
        "/api/assistant/message",
        json={
            "message": f"Tengo un piso de 95 m2 en Madrid y quiero ventanas y aerotermia {xss_probe}",
            "usar_ia": False,
        },
    )
    assert r_msg.status_code == 200
    sid = r_msg.json()["session_id"]
    assert r_msg.json()["report_price_cents"] == 2500

    # Gated when unauthenticated -> 401
    assert client.get(f"/api/assistant/sessions/{sid}/report").status_code == 401
    assert client.get(f"/api/assistant/sessions/{sid}/report/html").status_code == 401

    # Register user (sets cookie + returns access_token)
    r_reg = client.post(
        "/api/auth/register",
        json={"email": "propietario@example.com", "password": "Password123!", "nombre": f"Ana {xss_probe}"},
    )
    assert r_reg.status_code == 201
    token = r_reg.json()["access_token"]
    bearer = {"Authorization": f"Bearer {token}"}

    # Verify /me via cookie AND Bearer
    assert client.get("/api/auth/me").status_code == 200
    assert client.get("/api/auth/me", headers=bearer).status_code == 200

    # Authenticated but unpaid -> 402
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=bearer).status_code == 402
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=bearer).status_code == 402

    # Logout revokes token & clears cookie -> 401, then login restores access
    assert client.post("/api/auth/logout", headers=bearer).status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers=bearer).status_code == 401

    r_login = client.post(
        "/api/auth/login",
        json={"email": "propietario@example.com", "password": "Password123!"},
    )
    assert r_login.status_code == 200
    token = r_login.json()["access_token"]
    bearer = {"Authorization": f"Bearer {token}"}

    # Stripe unconfigured -> 503
    monkeypatch.setenv("STRIPE_SECRET_KEY", "")
    assert client.get("/api/payments/config").json()["stripe_configured"] is False
    r_503 = client.post("/api/payments/checkout", json={"session_id": sid}, headers=bearer)
    assert r_503.status_code == 503

    # Re-enable Stripe mock with unpaid session first -> confirm returns 402
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_web_ui_mock")
    captured_form: dict = {}
    app.dependency_overrides[get_stripe_client] = _mock_stripe_client(
        paid=False,
        checkout_session_id="cs_test_webui_2500",
        captured_checkout_form=captured_form,
    )

    success_url = (
        f"http://localhost:8000/?session_id={sid}&payment=success&stripe_session_id={{CHECKOUT_SESSION_ID}}"
    )
    cancel_url = f"http://localhost:8000/?session_id={sid}&payment=cancel"
    r_chk = client.post(
        "/api/payments/checkout",
        json={"session_id": sid, "success_url": success_url, "cancel_url": cancel_url},
        headers=bearer,
    )
    assert r_chk.status_code == 200
    chk = r_chk.json()
    assert chk["amount_cents"] == 2500
    assert captured_form["line_items[0][price_data][unit_amount]"] == "2500"
    assert "{CHECKOUT_SESSION_ID}" in captured_form["success_url"]

    # Confirm before payment completes -> 402
    r_unpaid = client.post(
        "/api/payments/confirm",
        json={"stripe_session_id": "cs_test_webui_2500"},
        headers=bearer,
    )
    assert r_unpaid.status_code == 402

    # Cross-user isolation -> 403
    client.cookies.clear()
    r_other = client.post(
        "/api/auth/register",
        json={"email": "otro@example.com", "password": "Password123!", "nombre": "Otro"},
    )
    assert r_other.status_code == 201
    other_bearer = {"Authorization": f"Bearer {r_other.json()['access_token']}"}
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=other_bearer).status_code == 403
    assert client.post("/api/payments/checkout", json={"session_id": sid}, headers=other_bearer).status_code == 403

    # Paid confirmation -> 200 & unlocked JSON + XSS-escaped HTML report
    app.dependency_overrides[get_stripe_client] = _mock_stripe_client(
        paid=True,
        checkout_session_id="cs_test_webui_2500",
        captured_checkout_form=captured_form,
    )
    r_paid = client.post(
        "/api/payments/confirm",
        json={"stripe_session_id": "cs_test_webui_2500"},
        headers=bearer,
    )
    assert r_paid.status_code == 200
    assert r_paid.json()["unlocked"] is True

    r_rep_json = client.get(f"/api/assistant/sessions/{sid}/report", headers=bearer)
    assert r_rep_json.status_code == 200
    rep_json = r_rep_json.json()
    for key in ("session_id", "generated_at", "input", "simulation", "optimization", "report"):
        assert key in rep_json

    input_partidas = rep_json["input"]["partidas"]
    desglose_partidas = rep_json["simulation"]["desglose_partidas"]
    assert len(input_partidas) > 0
    assert len(desglose_partidas) > 0
    input_map = {p["id"]: p for p in input_partidas}
    for ip in input_partidas:
        assert "cantidad" in ip
        assert "unidad" in ip
    active_partidas = [p for p in desglose_partidas if p.get("activa")]
    assert len(active_partidas) > 0
    for ap in active_partidas:
        assert ap["id"] in input_map
        assert "subtotal" in ap

    r_rep_html = client.get(f"/api/assistant/sessions/{sid}/report/html", headers=bearer)
    assert r_rep_html.status_code == 200
    assert "text/html" in r_rep_html.headers.get("content-type", "")
    assert xss_probe not in r_rep_html.text


def test_from_simulation_bridge_preserves_exact_classic_input_and_unlocks_paid_html_report(client: TestClient):
    presets = client.get("/api/presets").json()["presets"]
    custom_input = dict(presets[0]["input"])
    custom_input["nombre_proyecto"] = "Reforma Personalizada <script>alert(1)</script>"
    custom_input["superficie_m2"] = 138.0
    custom_input["financiado_pct"] = 55.0
    custom_partidas = list(custom_input["partidas"])
    for p in custom_partidas:
        if p["id"] == "envolvente_sate":
            p["activa"] = True
            p["coste_unitario"] = 132.5
        elif p["id"] == "ventanas_eficientes":
            p["activa"] = True
            p["cantidad"] = 28.0
        else:
            p["activa"] = False
    custom_input["partidas"] = custom_partidas

    expected_sim = client.post("/api/simulate", json=custom_input).json()

    r_bridge = client.post("/api/assistant/sessions/from-simulation", json={"input": custom_input})
    assert r_bridge.status_code == 200
    b_data = r_bridge.json()
    sid = b_data["session_id"]
    assert b_data["report_unlocked"] is False
    assert b_data["report_price_cents"] == 1900
    assert b_data["preliminary_estimate"]["inversion_total"] == pytest.approx(expected_sim["inversion_total"])

    # Strictly gated before auth (401) and payment (402)
    assert client.get(f"/api/assistant/sessions/{sid}/report").status_code == 401
    assert client.get(f"/api/assistant/sessions/{sid}/report/html").status_code == 401

    r_reg = client.post(
        "/api/auth/register",
        json={"email": "clasico@example.com", "password": "Password123!", "nombre": "Clara"},
    )
    assert r_reg.status_code == 201
    bearer = {"Authorization": f"Bearer {r_reg.json()['access_token']}"}
    assert client.get(f"/api/assistant/sessions/{sid}/report", headers=bearer).status_code == 402
    assert client.get(f"/api/assistant/sessions/{sid}/report/html", headers=bearer).status_code == 402

    captured_form: dict = {}
    app.dependency_overrides[get_stripe_client] = _mock_stripe_client(
        paid=True,
        checkout_session_id="cs_test_classic_bridge_001",
        captured_checkout_form=captured_form,
    )
    r_chk = client.post("/api/payments/checkout", json={"session_id": sid}, headers=bearer)
    assert r_chk.status_code == 200
    r_conf = client.post(
        "/api/payments/confirm",
        json={"stripe_session_id": "cs_test_classic_bridge_001"},
        headers=bearer,
    )
    assert r_conf.status_code == 200
    assert r_conf.json()["unlocked"] is True

    r_rep = client.get(f"/api/assistant/sessions/{sid}/report", headers=bearer)
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert rep["input"]["financiado_pct"] == 55.0
    assert rep["simulation"]["inversion_total"] == pytest.approx(expected_sim["inversion_total"])
    assert rep["simulation"]["inversion_neta_propietario"] == pytest.approx(
        expected_sim["inversion_neta_propietario"]
    )

    r_html = client.get(f"/api/assistant/sessions/{sid}/report/html", headers=bearer)
    assert r_html.status_code == 200
    html_text = r_html.text
    assert "#faf7f2" in html_text
    assert "#b84a27" in html_text
    assert "Flujo de Caja Anual" in html_text
    assert "<script>alert(1)</script>" not in html_text


def test_ui_onboarding_guide_assistant_spotlight_and_classic_paywall_hooks(client: TestClient):
    r_html = client.get("/")
    assert r_html.status_code == 200
    html = r_html.text

    for expected_hook in (
        "/static/styles.css?v=5",
        "/static/app.js?v=5",
        'integrity="sha384-',
        'crossorigin="anonymous"',
        'id="onboarding-guide"',
        'id="btn-toggle-guide"',
        'id="btn-dismiss-guide"',
        'id="spotlight-assistant-form"',
        'id="spotlight-assistant-input"',
        'id="btn-floating-assistant"',
        'id="details-fiscal"',
        'id="details-finance"',
        'id="assistant-stepper"',
        'id="classic-paywall-card"',
        'id="btn-classic-checkout"',
        'id="btn-classic-open-html"',
    ):
        assert expected_hook in html, f"Missing UX/paywall hook: {expected_hook}"

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "/api/assistant/sessions/from-simulation" in r_js.text
