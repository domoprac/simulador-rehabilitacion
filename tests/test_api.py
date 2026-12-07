from fastapi.testclient import TestClient
from api.main import app

client = TestClient(app)


def test_health_and_root():
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "Simulador de Rehabilitación" in r_root.text


def test_catalog_and_presets():
    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    cat = r_cat.json()
    assert len(cat["partidas_default"]) >= 7
    assert len(cat["regimenes_territoriales"]) == 4

    r_pre = client.get("/api/presets")
    assert r_pre.status_code == 200
    presets = r_pre.json()["presets"]
    assert len(presets) == 4


def test_simulate_optimize_and_report_endpoints():
    preset_input = client.get("/api/presets").json()["presets"][0]["input"]

    r_sim = client.post("/api/simulate", json=preset_input)
    assert r_sim.status_code == 200
    sim = r_sim.json()
    assert sim["inversion_total"] > 0
    assert len(sim["flujo_caja"]) == preset_input["horizonte_anos"] + 1

    r_opt = client.post("/api/optimize", json=preset_input)
    assert r_opt.status_code == 200
    assert len(r_opt.json()["escenarios"]) == 6

    r_rep = client.post("/api/report", json={"input": preset_input, "usar_ia": False})
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert rep["origen_narrativa"] == "determinista"
    assert 1 <= len(rep["checklist_tramites"]) <= 3


def test_validacion_inputs_y_catastro():
    r_bad = client.post("/api/simulate", json={"superficie_m2": -10})
    assert r_bad.status_code == 422

    r_ref_ok = client.get("/api/catastro/validar", params={"referencia": "9872023VH5797S0001WX"})
    assert r_ref_ok.status_code == 200
    assert r_ref_ok.json()["valida"] is True

    r_ref_bad = client.get("/api/catastro/validar", params={"referencia": "INVALIDA"})
    assert r_ref_bad.status_code == 200
    assert r_ref_bad.json()["valida"] is False

    r_nav_bad = client.get("/api/catastro/navarra", params={"municipio": "abc", "poligono": 1, "parcela": 1})
    assert r_nav_bad.status_code == 422
