from simulador.catalog import get_presets
from simulador.models import SimulationInput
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
