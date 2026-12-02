from __future__ import annotations

import re
from pathlib import Path

from bs4 import BeautifulSoup
import httpx

from simulador import get_presets
from simulador.catalog import build_default_partidas

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# F1 Edge Cases: Classic Simulator Boundaries (5 tests)
# ---------------------------------------------------------------------------


def test_t2_f1_simulate_invalid_surface_boundaries(client):
    base = get_presets()[0]["input"]
    for bad_surface in (10.0, -5.0, 5000.1):
        payload = {**base, "superficie_m2": bad_surface}
        resp = client.post("/api/simulate", json=payload)
        assert resp.status_code == 422


def test_t2_f1_simulate_zero_active_partidas_graceful(client):
    partidas = [p.model_dump() for p in build_default_partidas(120.0, "unifamiliar")]
    for p in partidas:
        p["activa"] = False
    payload = {**get_presets()[0]["input"], "partidas": partidas}

    resp = client.post("/api/simulate", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["inversion_total"] == 0.0
    assert data["ayudas_y_fiscales_total"] == 0.0
    assert len(data["alertas"]) >= 1


def test_t2_f1_simulate_invalid_enums_rejected(client):
    base = get_presets()[0]["input"]
    for override in (
        {"zona_climatica": "Z"},
        {"letra_actual": "H"},
        {"regimen_territorial": "inexistente"},
    ):
        resp = client.post("/api/simulate", json={**base, **override})
        assert resp.status_code == 422


def test_t2_f1_catastro_navarra_invalid_query_bounds(client):
    for params in (
        {"municipio": 0, "poligono": 1, "parcela": 1},
        {"municipio": 1000, "poligono": 1, "parcela": 1},
        {"municipio": "abc", "poligono": 1, "parcela": 1},
        {"municipio": 220, "poligono": 7, "parcela": -1},
    ):
        resp = client.get("/api/catastro/navarra", params=params)
        assert resp.status_code == 422


def test_t2_f1_report_with_usar_ia_true_and_empty_groq_key_falls_back(client):
    preset_input = get_presets()[0]["input"]
    resp = client.post("/api/report", json={"input": preset_input, "usar_ia": True})
    assert resp.status_code == 200
    data = resp.json()
    assert data["origen_narrativa"] == "determinista"
    assert data["narrativa_ia"] is None


# ---------------------------------------------------------------------------
# F9 Edge Cases: Integrated Web UI Boundaries (5 tests)
# ---------------------------------------------------------------------------


def test_t2_f9_static_nonexistent_file_returns_404(client):
    resp = client.get("/static/nonexistent_asset_xyz.js")
    assert resp.status_code == 404


def test_t2_f9_index_and_static_include_security_headers(client):
    for path in ("/", "/static/app.js"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "SAMEORIGIN"


def test_t2_f9_html_ids_unique_and_valid_utf8_spanish(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "\ufffd" not in resp.text

    soup = BeautifulSoup(resp.text, "html.parser")
    ids = [el["id"] for el in soup.find_all(id=True)]
    duplicates = {el_id for el_id in ids if ids.count(el_id) > 1}
    assert not duplicates, f"Duplicate HTML IDs found: {duplicates}"


def test_t2_f9_price_config_endpoint_matches_ui_configurable_pattern(make_client):
    custom_client = make_client({"REPORT_PRICE_CENTS": "2500"})
    cfg = custom_client.get("/api/payments/config")
    assert cfg.status_code == 200
    assert cfg.json()["price_cents"] == 2500
    assert cfg.json()["price_eur"] == 25.0

    js = custom_client.get("/static/app.js")
    assert js.status_code == 200
    assert "/api/payments/config" in js.text


def test_t2_f9_classic_export_import_and_print_controls_preserved(client):
    resp = client.get("/")
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")
    for sel in ("#btn-export-json", "#input-import-json", "#btn-print", "#btn-report-print"):
        assert soup.select_one(sel) is not None, f"Missing classic control {sel}"


# ---------------------------------------------------------------------------
# F10 Edge Cases: Pricing Valuation & Local Config Boundaries (5 tests)
# ---------------------------------------------------------------------------


def test_t2_f_10_custom_price_cents_boundaries_999_and_4900(make_client):
    client_low = make_client({"REPORT_PRICE_CENTS": "999"})
    r_low = client_low.get("/api/payments/config")
    assert r_low.status_code == 200
    assert r_low.json()["price_cents"] == 999
    assert r_low.json()["price_eur"] == 9.99

    client_high = make_client({"REPORT_PRICE_CENTS": "4900"})
    r_high = client_high.get("/api/payments/config")
    assert r_high.status_code == 200
    assert r_high.json()["price_cents"] == 4900
    assert r_high.json()["price_eur"] == 49.0


def test_t2_f_10_pricing_doc_has_no_unfilled_placeholders():
    doc_path = REPO_ROOT / "docs" / "VALORACION-PRECIOS.md"
    assert doc_path.is_file(), f"Missing {doc_path}"
    text = doc_path.read_text(encoding="utf-8")
    assert not re.search(r"\b(TODO|TBD|FIXME|XXX)\b", text), "Found unfilled TODO/TBD/FIXME marker"
    for forbidden in ("[placeholder]", "lorem ipsum"):
        assert forbidden not in text.lower(), f"Found unfilled marker {forbidden!r}"


def test_t2_f_10_no_real_env_or_sqlite_db_committed_in_repo_root():
    assert not (REPO_ROOT / ".env").exists(), ".env must not be committed in repo root"
    root_dbs = [
        p
        for p in REPO_ROOT.iterdir()
        if p.is_file() and p.suffix.lower() in (".db", ".sqlite", ".sqlite3")
    ]
    assert not root_dbs, f"SQLite DB files found in repo root: {root_dbs}"


def test_t2_f_10_no_railway_deploy_or_push_in_repo_code():
    targets = []
    for folder in ("api", "simulador", "web", "docs"):
        base = REPO_ROOT / folder
        if base.exists():
            targets.extend(
                p for p in base.rglob("*") if p.is_file() and p.suffix in (".py", ".js", ".html", ".css", ".md")
            )
    for path in targets:
        content = path.read_text(encoding="utf-8", errors="ignore")
        assert not re.search(r"subprocess\.[^(]+\([^)]*(git\s+push|railway\s+up)", content, re.IGNORECASE)
        assert "os.system(\"git push" not in content


def test_t2_f_10_app_starts_cleanly_with_only_minimal_env_defaults(make_client):
    minimal_client = make_client(
        {
            "STRIPE_SECRET_KEY": "",
            "STRIPE_WEBHOOK_SECRET": "",
            "GROQ_API_KEY": "",
        }
    )
    r_health = minimal_client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_cfg = minimal_client.get("/api/payments/config")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["stripe_configured"] is False

    preset_input = get_presets()[0]["input"]
    r_sim = minimal_client.post("/api/simulate", json=preset_input)
    assert r_sim.status_code == 200
