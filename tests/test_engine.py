from copy import deepcopy
from simulador.catalog import build_default_partidas, get_presets
from simulador.engine import run_simulation
from simulador.models import SimulationInput


def _base_input() -> SimulationInput:
    return SimulationInput(**get_presets()[0]["input"])


def test_presupuesto_separa_elegible_y_habitabilidad():
    inp = _base_input()
    for p in inp.partidas:
        if p.id == "habitabilidad_reforma":
            p.activa = True
            p.coste_unitario = 10000.0
            p.cantidad = 1.0
    res = run_simulation(inp)
    assert res.inversion_habitabilidad == 10000.0
    assert res.inversion_partidas == res.inversion_elegible + res.inversion_habitabilidad
    # La habitabilidad no debe incrementar la subvención directa ni la base IRPF
    inp_sin_hab = deepcopy(inp)
    for p in inp_sin_hab.partidas:
        if p.id == "habitabilidad_reforma":
            p.activa = False
    res_sin_hab = run_simulation(inp_sin_hab)
    assert res.subvenciones_energeticas_total == res_sin_hab.subvenciones_energeticas_total
    assert res.base_deducible_irpf == res_sin_hab.base_deducible_irpf


def test_ahorro_multiplicativo_nunca_supera_100_por_ciento():
    inp = _base_input()
    for p in inp.partidas:
        p.activa = True
    res = run_simulation(inp)
    assert 0.0 < res.ahorro_epnr_pct < 100.0
    assert 0.0 < res.ahorro_demanda_pct < 100.0
    assert res.consumo_final_epnr_kwh_m2 < res.consumo_base_epnr_kwh_m2


def test_regla_irpf_descuenta_subvenciones_de_la_base():
    inp = _base_input()
    res = run_simulation(inp)
    esperado_base = max(0.0, res.inversion_elegible - res.subvenciones_energeticas_total)
    assert abs(res.base_deducible_irpf - esperado_base) < 0.05
    if esperado_base == 0:
        assert res.deduccion_irpf == 0.0
    else:
        assert res.deduccion_irpf <= esperado_base * 0.60 + 0.01


def test_regimen_personalizado_respeta_porcentaje_y_tope():
    inp = _base_input()
    inp.regimen_territorial = "personalizado"
    inp.subvencion_personalizada_pct = 50.0
    inp.tope_personalizado_eur = 4000.0
    res = run_simulation(inp)
    assert res.subvencion_principal <= 4000.0


def test_financiacion_sistema_frances_y_liquidez_puente():
    inp_cash = _base_input()
    inp_cash.financiado_pct = 0.0
    res_cash = run_simulation(inp_cash)
    assert res_cash.importe_financiado == 0.0
    assert res_cash.cuota_anual_prestamo == 0.0
    assert res_cash.capital_propio_inicial == res_cash.inversion_total

    inp_loan = _base_input()
    inp_loan.financiado_pct = 60.0
    inp_loan.interes_prestamo_pct = 4.5
    inp_loan.plazo_prestamo_anos = 10
    res_loan = run_simulation(inp_loan)
    assert res_loan.importe_financiado > 0
    assert res_loan.cuota_anual_prestamo > 0
    assert res_loan.intereses_totales_prestamo > 0
    assert res_loan.flujo_caja[-1].capital_vivo_prestamo == 0.0
    assert res_loan.liquidez_puente_requerida < res_cash.liquidez_puente_requerida


def test_payback_van_tir_consistentes_con_y_sin_ayudas():
    inp = _base_input()
    res = run_simulation(inp)
    assert res.van_con_ayudas > res.van_sin_ayudas
    assert res.payback_simple_con_ayudas is not None
    if res.payback_simple_sin_ayudas is not None:
        assert res.payback_simple_con_ayudas < res.payback_simple_sin_ayudas
    assert res.tir_con_ayudas_pct is not None and res.tir_con_ayudas_pct > 0


def test_edge_case_cero_partidas_activas():
    partidas = build_default_partidas(100.0, "piso")
    for p in partidas:
        p.activa = False
    inp = SimulationInput(superficie_m2=100.0, partidas=partidas)
    res = run_simulation(inp)
    assert res.inversion_total == 0.0
    assert res.ayudas_y_fiscales_total == 0.0
    assert res.ahorro_anual_ano1 == 0.0
    assert res.van_con_ayudas == 0.0
    assert len(res.alertas) >= 1
