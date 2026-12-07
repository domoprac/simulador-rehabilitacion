from __future__ import annotations

import re
from pathlib import Path

from bs4 import BeautifulSoup

from simulador import get_catalog, get_presets, optimize_scenarios, run_simulation
from simulador.models import SimulationInput

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# F1: Classic Simulator & Report Preservation (5 tests)
# ---------------------------------------------------------------------------


def test_t1_f1_health_and_root_serve_classic_ui(client):
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert r_root.headers.get("x-content-type-options") == "nosniff"
    assert r_root.headers.get("x-frame-options") == "SAMEORIGIN"
    assert "Simulador de Rehabilitación" in r_root.text

    soup = BeautifulSoup(r_root.text, "html.parser")
    tabs = {btn.get("data-tab") for btn in soup.select("button.tab-btn[data-tab]")}
    assert {"partidas", "flujo", "optimizador", "informe", "cps"}.issubset(tabs)


def test_t1_f1_catalog_and_presets_public_contract(client):
    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    cat = r_cat.json()
    expected_cat = get_catalog()
    assert len(cat["partidas_default"]) >= 7
    assert [z["codigo"] for z in cat["zonas_climaticas"]] == ["A", "B", "C", "D", "E"]
    assert {r["id"] for r in cat["regimenes_territoriales"]} == {
        "espana_general",
        "rural_reto_demografico",
        "navarra_foral",
        "personalizado",
    }
    assert cat["letras_cee"] == expected_cat["letras_cee"]

    r_pre = client.get("/api/presets")
    assert r_pre.status_code == 200
    presets = r_pre.json()["presets"]
    assert len(presets) == 4
    for preset in presets:
        assert preset["id"]
        assert "input" in preset


def test_t1_f1_simulate_all_presets_without_auth(client):
    presets = get_presets()
    assert len(presets) == 4

    for preset in presets:
        payload = preset["input"]
        resp = client.post("/api/simulate", json=payload)
        assert resp.status_code == 200
        data = resp.json()

        expected = run_simulation(SimulationInput(**payload))
        assert data["inversion_total"] > 0
        assert len(data["flujo_caja"]) == payload["horizonte_anos"] + 1
        assert abs(data["inversion_total"] - expected.inversion_total) <= 0.01
        assert abs(data["ayudas_y_fiscales_total"] - expected.ayudas_y_fiscales_total) <= 0.01
        assert abs(data["van_con_ayudas"] - expected.van_con_ayudas) <= 0.01


def test_t1_f1_optimize_and_report_without_auth(client):
    preset_input = get_presets()[0]["input"]

    r_opt = client.post("/api/optimize", json=preset_input)
    assert r_opt.status_code == 200
    opt = r_opt.json()
    expected_opt = optimize_scenarios(SimulationInput(**preset_input))
    assert len(opt["escenarios"]) == 6
    scenario_ids = {s["id"] for s in opt["escenarios"]}
    assert opt["optimo_payback_id"] in scenario_ids
    assert opt["optimo_van_id"] in scenario_ids
    assert opt["optimo_cobertura_id"] in scenario_ids
    assert opt["optimo_van_id"] == expected_opt.optimo_van_id

    r_rep = client.post("/api/report", json={"input": preset_input, "usar_ia": False})
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert rep["origen_narrativa"] == "determinista"
    assert 1 <= len(rep["checklist_tramites"]) <= 3
    assert len(rep["resumen_ejecutivo"].strip()) > 20
    assert len(rep["diagnostico_financiero"].strip()) > 20


def test_t1_f1_classic_catastro_endpoints_without_auth(client, mock_catastro):
    r_val = client.get("/api/catastro/validar", params={"referencia": "9872023VH5797S0001WX"})
    assert r_val.status_code == 200
    val_data = r_val.json()
    assert val_data["valida"] is True
    assert val_data["tipo"] == "Inmueble (20 caracteres)"

    mock_catastro.set_navarra(220, 7, 1097, superficie_str="135,50 m²")
    r_nav = client.get(
        "/api/catastro/navarra",
        params={"municipio": 220, "poligono": 7, "parcela": 1097},
    )
    assert r_nav.status_code == 200
    nav_data = r_nav.json()
    assert nav_data["encontrado"] is True
    assert nav_data["superficie_m2"] == 135.5


# ---------------------------------------------------------------------------
# F9: Integrated Web UI for Assistant & Paywall (5 tests)
# ---------------------------------------------------------------------------


def test_t1_f9_index_renders_assistant_auth_paywall_and_classic_tabs(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    soup = BeautifulSoup(html, "html.parser")

    tabs = {btn.get("data-tab") for btn in soup.select("button.tab-btn[data-tab]")}
    assert {"partidas", "flujo", "optimizador", "informe", "cps"}.issubset(tabs)

    # Conversational assistant form/controls (opaque-box: text input/textarea + submit/send button)
    forms_and_inputs = soup.select("form, textarea, input[type='text'], input[type='search']")
    assert len(forms_and_inputs) >= 2
    lower_html = html.lower()
    assert any(kw in lower_html for kw in ("asistente", "consulta", "chat", "conversacional"))
    assert any(
        btn.get("type") in (None, "submit", "button")
        and any(w in btn.get_text(" ", strip=True).lower() for w in ("enviar", "preguntar", "consultar"))
        for btn in soup.select("button")
    )

    # Auth controls (email + password inputs and register/login labels/buttons)
    assert soup.select("input[type='email']") or "email" in lower_html
    assert len(soup.select("input[type='password']")) >= 1
    assert any(kw in lower_html for kw in ("iniciar sesión", "acceder", "login", "entrar"))
    assert any(kw in lower_html for kw in ("crear cuenta", "registr", "alta"))

    # Paywall / Stripe unlock controls
    assert any(kw in lower_html for kw in ("stripe", "desbloquear", "informe completo", "pagar"))


def test_t1_f9_static_js_and_css_served_and_wired_to_new_endpoints(client):
    r_js = client.get("/static/app.js")
    r_css = client.get("/static/styles.css")
    assert r_js.status_code == 200
    assert r_css.status_code == 200
    assert len(r_css.text.strip()) > 200

    js = r_js.text
    for endpoint in (
        "/api/assistant/message",
        "/api/auth/register",
        "/api/auth/login",
        "/api/payments/config",
        "/api/payments/checkout",
        "/api/payments/confirm",
        "/report",
    ):
        assert endpoint in js, f"Expected frontend app.js to wire {endpoint}"


def test_t1_f9_browser_like_cookie_flow_from_chat_to_report_ui_endpoints(client, mock_stripe_server):
    assert client.get("/").status_code == 200
    r_cfg = client.get("/api/payments/config")
    assert r_cfg.status_code == 200

    r_chat = client.post(
        "/api/assistant/message",
        json={
            "message": (
                "Tengo una casa unifamiliar de 120 m2 en zona climática D, "
                "letra F, régimen rural reto demográfico, quiero SATE, ventanas y aerotermia."
            ),
            "usar_ia": False,
        },
    )
    assert r_chat.status_code == 200
    chat_data = r_chat.json()
    sid = chat_data["session_id"]
    assert chat_data["preliminary_estimate"] is not None

    r_reg = client.post(
        "/api/auth/register",
        json={
            "email": "web.cookie.user@example.com",
            "password": "CookiePass123!",
            "nombre": "Usuario Web",
        },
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
    assert r_conf.status_code == 200
    assert r_conf.json()["unlocked"] is True

    r_html = client.get(f"/api/assistant/sessions/{sid}/report/html")
    assert r_html.status_code == 200
    assert "text/html" in r_html.headers.get("content-type", "")


def test_t1_f9_web_assets_contain_no_hardcoded_secrets(client):
    for path in ("/", "/static/app.js", "/static/styles.css"):
        resp = client.get(path)
        assert resp.status_code == 200
        body = resp.text
        for secret_prefix in ("sk_live_", "sk_test_", "whsec_", "gsk_"):
            assert secret_prefix not in body, f"Secret prefix {secret_prefix} leaked in {path}"
        assert "e2e-test-auth-secret" not in body


def test_t1_f9_classic_ui_preset_and_report_still_usable_without_auth_elements_blocking(client):
    resp = client.get("/")
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")

    for selector in ("#preset-select", "#superficie-m2", "#btn-print", "#tab-partidas", "#tab-informe"):
        el = soup.select_one(selector)
        assert el is not None, f"Classic element {selector} missing from /"

    shell = soup.select_one(".app-shell")
    assert shell is not None
    assert not shell.has_attr("hidden")
    tab_partidas = soup.select_one("#tab-partidas")
    assert tab_partidas is not None
    assert not tab_partidas.has_attr("hidden")


# ---------------------------------------------------------------------------
# F10: Pricing Valuation Document & Local Config (5 tests)
# ---------------------------------------------------------------------------


def test_t1_f_10_pricing_doc_exists_and_matches_default_19_eur():
    doc_path = REPO_ROOT / "docs" / "VALORACION-PRECIOS.md"
    assert doc_path.is_file(), f"Missing pricing valuation document at {doc_path}"
    text = doc_path.read_text(encoding="utf-8")
    assert len(text) >= 1500
    assert re.search(r"\b19(?:[.,]00)?\s*€|\b19\s*EUR\b", text, re.IGNORECASE)
    lower = text.lower()
    assert any(term in lower for term in ("propuesta", "valoración", "precio", "tarifa"))
    assert any(term in lower for term in ("justific", "coste", "valor", "margen", "competit"))


def test_t1_f_10_pricing_doc_covers_tiers_and_modalities():
    doc_path = REPO_ROOT / "docs" / "VALORACION-PRECIOS.md"
    assert doc_path.is_file(), f"Missing pricing valuation document at {doc_path}"
    lower = doc_path.read_text(encoding="utf-8").lower()
    assert any(term in lower for term in ("gratuit", "freemium", "preliminar"))
    assert any(term in lower for term in ("tramo", "modalidad", "plan", "pack", "suscripci"))
    assert any(term in lower for term in ("profesional", "técnico", "arquitect", "b2b", "pack"))


def test_t1_f_10_env_example_documents_all_new_settings_without_secrets():
    env_example = REPO_ROOT / ".env.example"
    assert env_example.is_file(), f"Missing {env_example}"
    content = env_example.read_text(encoding="utf-8")
    for var_name in (
        "REPORT_PRICE_CENTS",
        "REPORT_CURRENCY",
        "AUTH_SECRET",
        "STRIPE_SECRET_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "DATABASE_PATH",
        "GROQ_API_KEY",
    ):
        assert var_name in content, f"{var_name} must be documented in .env.example"
    assert re.search(r"REPORT_PRICE_CENTS\s*=\s*1900\b", content)
    assert re.search(r"REPORT_CURRENCY\s*=\s*eur\b", content, re.IGNORECASE)
    assert not re.search(r"sk_live_[A-Za-z0-9]{10,}", content)
    assert not re.search(r"gsk_[A-Za-z0-9]{10,}", content)
    assert not re.search(r"whsec_[A-Za-z0-9]{16,}", content)


def test_t1_f_10_gitignore_excludes_db_and_env_artifacts():
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in gitignore.splitlines() if line.strip() and not line.strip().startswith("#")}
    assert ".env" in lines
    assert ".venv/" in lines
    assert "__pycache__/" in lines
    assert any(pat in lines for pat in ("*.db", "*.sqlite", "*.sqlite3", "data/"))


def test_t1_f_10_dockerfile_compatible_with_new_modules():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"FROM\s+python:3\.1[2-9]", dockerfile)
    for folder in ("simulador", "api", "web", "docs"):
        assert folder in dockerfile
    assert "EXPOSE 8000" in dockerfile
    assert "uvicorn api.main:app" in dockerfile
    assert "COPY .env" not in dockerfile
