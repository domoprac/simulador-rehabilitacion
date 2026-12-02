from simulador.catalog import build_default_partidas, get_presets
from simulador.models import PartidaInput, SimulationInput
from simulador.optimizer import optimize_scenarios


def test_optimizer_genera_ranking_y_optimos():
    inp = SimulationInput(**get_presets()[0]["input"])
    opt = optimize_scenarios(inp)
    assert len(opt.escenarios) == 6
    assert opt.escenario_actual_id == "escenario_actual"
    assert opt.optimo_payback_id is not None
    assert opt.optimo_van_id is not None
    assert opt.optimo_cobertura_id is not None

    ids = {e.id for e in opt.escenarios}
    assert opt.optimo_payback_id in ids
    assert opt.optimo_van_id in ids
    assert opt.optimo_cobertura_id in ids


def test_optimizer_mantiene_habitabilidad_si_estaba_activa():
    inp = SimulationInput(**get_presets()[3]["input"])  # incluye habitabilidad activa
    opt = optimize_scenarios(inp)
    for esc in opt.escenarios:
        assert "habitabilidad_reforma" in esc.partidas_activas_ids


def test_optimizer_tie_prefers_named_package_over_escenario_actual():
    inp_default = SimulationInput(
        superficie_m2=145.0,
        tipo_vivienda="unifamiliar",
        zona_climatica="D",
        letra_actual="F",
        regimen_territorial="navarra_foral",
        partidas=build_default_partidas(145.0, "unifamiliar"),
    )
    opt_default = optimize_scenarios(inp_default)
    assert opt_default.optimo_van_id == "integral_mas_fv"
    actual_default = next(e for e in opt_default.escenarios if e.id == "escenario_actual")
    assert actual_default.etiqueta_optimo == "Actual"

    partidas_fma = build_default_partidas(145.0, "unifamiliar")
    for p in partidas_fma:
        p.activa = p.id in {"envolvente_sate", "ventanas_eficientes", "aerotermia"}
    inp_fma = SimulationInput(
        superficie_m2=145.0,
        tipo_vivienda="unifamiliar",
        zona_climatica="D",
        letra_actual="F",
        regimen_territorial="navarra_foral",
        partidas=partidas_fma,
    )
    opt_fma = optimize_scenarios(inp_fma)
    assert opt_fma.optimo_payback_id == "fachada_mas_aerotermia"
    assert opt_fma.optimo_cobertura_id == "fachada_mas_aerotermia"


def test_optimizer_escenario_actual_wins_when_strictly_superior():
    partidas_custom = build_default_partidas(145.0, "unifamiliar")
    partidas_custom.append(
        PartidaInput(
            id="geotermia_custom",
            nombre="Geotermia alta eficiencia",
            categoria="climatizacion",
            activa=True,
            unidad="global",
            cantidad=1.0,
            coste_unitario=500.0,
            elegible_subvencion=True,
            ahorro_demanda_pct=0.25,
            ahorro_epnr_pct=0.35,
            mantenimiento_anual=0.0,
        )
    )
    inp_custom = SimulationInput(
        superficie_m2=145.0,
        tipo_vivienda="unifamiliar",
        zona_climatica="D",
        letra_actual="F",
        regimen_territorial="navarra_foral",
        partidas=partidas_custom,
    )
    opt_custom = optimize_scenarios(inp_custom)
    assert opt_custom.optimo_van_id == "escenario_actual"
    actual_custom = next(e for e in opt_custom.escenarios if e.id == "escenario_actual")
    assert actual_custom.etiqueta_optimo is not None
    assert "Actual" in actual_custom.etiqueta_optimo
    assert "Mayor VAN" in actual_custom.etiqueta_optimo

    partidas_subset = build_default_partidas(145.0, "unifamiliar")
    for p in partidas_subset:
        p.activa = p.id in {"envolvente_sate", "aerotermia"}
    inp_subset = SimulationInput(
        superficie_m2=145.0,
        tipo_vivienda="unifamiliar",
        zona_climatica="D",
        letra_actual="F",
        regimen_territorial="navarra_foral",
        partidas=partidas_subset,
    )
    opt_subset = optimize_scenarios(inp_subset)
    assert opt_subset.optimo_payback_id == "escenario_actual"
    assert opt_subset.optimo_cobertura_id == "escenario_actual"
    actual_subset = next(e for e in opt_subset.escenarios if e.id == "escenario_actual")
    assert actual_subset.etiqueta_optimo is not None
    assert "Actual" in actual_subset.etiqueta_optimo
    assert "Menor Payback" in actual_subset.etiqueta_optimo
    assert "Máx. Subvención" in actual_subset.etiqueta_optimo
