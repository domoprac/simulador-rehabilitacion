from __future__ import annotations

from copy import deepcopy
from .engine import run_simulation
from .models import OptimizeResponse, ScenarioComparison, SimulationInput

PAQUETES_OPTIMIZACION = [
    {
        "id": "solo_envolvente",
        "nombre": "1. Solo Envolvente Térmica",
        "descripcion": "SATE/fachada + cubierta + ventanas. Reduce demanda pasiva sin sustituir equipos.",
        "activas": {"envolvente_sate", "cubierta_aislamiento", "ventanas_eficientes"},
    },
    {
        "id": "fachada_mas_aerotermia",
        "nombre": "2. Envolvente Parcial + Aerotermia",
        "descripcion": "Equilibrio coste-eficiencia: aislamiento de fachada + ventanas + bomba de calor para alcanzar salto alto EPNR.",
        "activas": {"envolvente_sate", "ventanas_eficientes", "aerotermia"},
    },
    {
        "id": "integral_energetica",
        "nombre": "3. Integral Energética (sin FV)",
        "descripcion": "Toda la envolvente + aerotermia. Maximiza reducción térmica cuando no hay cubierta para solar.",
        "activas": {"envolvente_sate", "cubierta_aislamiento", "ventanas_eficientes", "aerotermia"},
    },
    {
        "id": "integral_mas_fv",
        "nombre": "4. Integral Energética + Fotovoltaica",
        "descripcion": "Envolvente completa + aerotermia + generación solar FV. Desbloquea bonos combinados.",
        "activas": {"envolvente_sate", "cubierta_aislamiento", "ventanas_eficientes", "aerotermia", "fotovoltaica"},
    },
    {
        "id": "maxima_eficiencia_vrc",
        "nombre": "5. Estándar Alta Eficiencia (+ Recuperador)",
        "descripcion": "Paquete completo incluyendo ventilación con recuperación de calor.",
        "activas": {
            "envolvente_sate",
            "cubierta_aislamiento",
            "ventanas_eficientes",
            "aerotermia",
            "ventilacion_recuperador",
            "fotovoltaica",
        },
    },
]


def _construir_comparacion(
    esc_id: str,
    nombre: str,
    descripcion: str,
    sim_input: SimulationInput,
) -> ScenarioComparison:
    res = run_simulation(sim_input)
    activas_ids = [p.id for p in sim_input.partidas if p.activa]
    return ScenarioComparison(
        id=esc_id,
        nombre=nombre,
        descripcion=descripcion,
        inversion_total=res.inversion_total,
        subvenciones_total=res.ayudas_y_fiscales_total,
        inversion_neta=res.inversion_neta_propietario,
        ahorro_epnr_pct=res.ahorro_epnr_pct,
        letra_estimada=res.letra_estimada,
        ahorro_anual_ano1=res.ahorro_anual_ano1,
        payback_simple_con_ayudas=res.payback_simple_con_ayudas,
        van_con_ayudas=res.van_con_ayudas,
        tir_con_ayudas_pct=res.tir_con_ayudas_pct,
        cobertura_ayudas_pct=res.cobertura_ayudas_pct,
        liquidez_puente_requerida=res.liquidez_puente_requerida,
        partidas_activas_ids=activas_ids,
    )


def optimize_scenarios(base_input: SimulationInput) -> OptimizeResponse:
    """Evalúa la configuración actual frente a paquetes estándar manteniendo las constantes económicas del usuario."""
    escenarios: list[ScenarioComparison] = []

    esc_actual = _construir_comparacion(
        "escenario_actual",
        "Configuración Actual",
        "Combinación de partidas que tienes seleccionada ahora mismo.",
        base_input,
    )
    escenarios.append(esc_actual)

    habitabilidad_activa = {p.id for p in base_input.partidas if p.activa and not p.elegible_subvencion}

    for pkg in PAQUETES_OPTIMIZACION:
        mod_input = deepcopy(base_input)
        activas_objetivo = set(pkg["activas"]) | habitabilidad_activa
        for p in mod_input.partidas:
            p.activa = p.id in activas_objetivo
        comp = _construir_comparacion(pkg["id"], pkg["nombre"], pkg["descripcion"], mod_input)
        escenarios.append(comp)

    con_payback = [e for e in escenarios if e.payback_simple_con_ayudas is not None and e.inversion_total > 0]
    opt_payback = (
        min(
            con_payback,
            key=lambda e: (
                e.payback_simple_con_ayudas if e.payback_simple_con_ayudas is not None else 999.0,
                -e.van_con_ayudas,
                e.id == "escenario_actual",
            ),
        )
        if con_payback
        else None
    )
    opt_van = (
        max(escenarios, key=lambda e: (e.van_con_ayudas, e.id != "escenario_actual"))
        if escenarios
        else None
    )
    opt_cob = (
        max(
            escenarios,
            key=lambda e: (e.cobertura_ayudas_pct, e.ahorro_epnr_pct, e.id != "escenario_actual"),
        )
        if escenarios
        else None
    )

    for esc in escenarios:
        etiquetas: list[str] = []
        if esc.id == "escenario_actual":
            etiquetas.append("Actual")
        if opt_payback and esc.id == opt_payback.id:
            etiquetas.append("Menor Payback")
        if opt_van and esc.id == opt_van.id:
            etiquetas.append("Mayor VAN")
        if opt_cob and esc.id == opt_cob.id:
            etiquetas.append("Máx. Subvención")
        if etiquetas:
            esc.etiqueta_optimo = " · ".join(etiquetas)

    return OptimizeResponse(
        escenario_actual_id="escenario_actual",
        optimo_payback_id=opt_payback.id if opt_payback else None,
        optimo_van_id=opt_van.id if opt_van else None,
        optimo_cobertura_id=opt_cob.id if opt_cob else None,
        escenarios=escenarios,
    )
