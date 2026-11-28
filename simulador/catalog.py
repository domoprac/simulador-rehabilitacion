from __future__ import annotations

from copy import deepcopy
from .models import PartidaInput, SimulationInput

# Consumo base orientativo de Energía Primaria No Renovable (kWh/m2·año)
# por letra CEE y factor multiplicador por zona climática CTE.
CONSUMO_BASE_POR_LETRA: dict[str, float] = {
    "G": 295.0,
    "F": 235.0,
    "E": 175.0,
    "D": 120.0,
    "C": 78.0,
    "B": 48.0,
    "A": 25.0,
}

FACTOR_ZONA_CLIMATICA: dict[str, float] = {
    "A": 0.72,
    "B": 0.84,
    "C": 0.96,
    "D": 1.08,
    "E": 1.22,
}

UMBRALES_LETRA_EPNR: list[tuple[str, float]] = [
    ("A", 32.0),
    ("B", 58.0),
    ("C", 92.0),
    ("D", 145.0),
    ("E", 205.0),
    ("F", 265.0),
    ("G", 9999.0),
]

ZONAS_CLIMATICAS_INFO = [
    {"codigo": "A", "nombre": "Zona A (Canarias / litoral cálido)", "factor": 0.72},
    {"codigo": "B", "nombre": "Zona B (Costa mediterránea / sur)", "factor": 0.84},
    {"codigo": "C", "nombre": "Zona C (Costa norte / valle bajo)", "factor": 0.96},
    {"codigo": "D", "nombre": "Zona D (Interior peninsular / meseta)", "factor": 1.08},
    {"codigo": "E", "nombre": "Zona E (Alta meseta / montaña)", "factor": 1.22},
]

REGIMENES_TERRITORIALES = {
    "espana_general": {
        "nombre": "España General (NextGen / PRTR)",
        "descripcion": "Marco estatal general: 40% con salto ≥30% EPNR (tope 3.000€ P4 o hasta 80% / 18.800€ en programas de edificio P3). Simulación conservadora orientativa para vivienda individual.",
        "tramos_epnr": [
            {"min_ahorro_pct": 60.0, "porcentaje": 0.65, "tope_eur": 18800.0},
            {"min_ahorro_pct": 45.0, "porcentaje": 0.50, "tope_eur": 11600.0},
            {"min_ahorro_pct": 30.0, "porcentaje": 0.40, "tope_eur": 3000.0},
        ],
        "bono_fv_por_kwp": 450.0,
        "bono_fv_tope": 2700.0,
        "cae_eur_kwh": 0.11,
    },
    "rural_reto_demografico": {
        "nombre": "Rural / Reto Demográfico (<5.000 hab. · PREE 5000)",
        "descripcion": "Ayudas reforzadas en municipios rurales de reto demográfico: hasta 60-80% con saltos altos de letra y envolvente + aerotermia.",
        "tramos_epnr": [
            {"min_ahorro_pct": 60.0, "porcentaje": 0.80, "tope_eur": 24000.0},
            {"min_ahorro_pct": 45.0, "porcentaje": 0.65, "tope_eur": 16500.0},
            {"min_ahorro_pct": 30.0, "porcentaje": 0.50, "tope_eur": 9000.0},
        ],
        "bono_fv_por_kwp": 600.0,
        "bono_fv_tope": 3600.0,
        "cae_eur_kwh": 0.12,
    },
    "navarra_foral": {
        "nombre": "Régimen Foral Navarra (Rehabilitación Protegida)",
        "descripcion": "Referencia foral orientativa (adaptada del antiguo prototipo municipal): 50%-70% en rehabilitación energética integral con incentivos adicionales a envolvente y renovables.",
        "tramos_epnr": [
            {"min_ahorro_pct": 60.0, "porcentaje": 0.70, "tope_eur": 22000.0},
            {"min_ahorro_pct": 45.0, "porcentaje": 0.55, "tope_eur": 15000.0},
            {"min_ahorro_pct": 30.0, "porcentaje": 0.40, "tope_eur": 8000.0},
        ],
        "bono_fv_por_kwp": 550.0,
        "bono_fv_tope": 3000.0,
        "cae_eur_kwh": 0.11,
    },
    "personalizado": {
        "nombre": "Personalizado (porcentaje y tope manual)",
        "descripcion": "Permite definir manualmente el porcentaje de subvención y el tope máximo en euros para estudiar convocatorias municipales o autonómicas específicas.",
        "tramos_epnr": [],
        "bono_fv_por_kwp": 0.0,
        "bono_fv_tope": 0.0,
        "cae_eur_kwh": 0.10,
    },
}


def build_default_partidas(superficie_m2: float = 120.0, tipo_vivienda: str = "unifamiliar") -> list[PartidaInput]:
    """Genera el catálogo paramétrico base ajustado a la superficie de la vivienda."""
    area_fachada = round(superficie_m2 * (1.15 if tipo_vivienda == "unifamiliar" else 0.55), 1)
    area_cubierta = round(superficie_m2 * (0.75 if tipo_vivienda == "unifamiliar" else 0.35), 1)
    area_huecos = round(superficie_m2 * 0.16, 1)

    return [
        PartidaInput(
            id="envolvente_sate",
            nombre="Aislamiento de fachada (SATE / insuflado)",
            categoria="envolvente",
            activa=True,
            unidad="m2",
            cantidad=area_fachada,
            coste_unitario=115.0 if tipo_vivienda == "unifamiliar" else 95.0,
            elegible_subvencion=True,
            ahorro_demanda_pct=0.34,
            ahorro_epnr_pct=0.28,
            mantenimiento_anual=40.0,
            descripcion="Sistema de aislamiento térmico exterior o insuflado en cámara para reducir pérdidas invernales y sobrecalentamiento.",
        ),
        PartidaInput(
            id="cubierta_aislamiento",
            nombre="Aislamiento de cubierta / bajocubierta",
            categoria="envolvente",
            activa=True,
            unidad="m2",
            cantidad=area_cubierta,
            coste_unitario=65.0,
            elegible_subvencion=True,
            ahorro_demanda_pct=0.22,
            ahorro_epnr_pct=0.18,
            mantenimiento_anual=20.0,
            descripcion="Refuerzo de aislamiento térmico e impermeabilización en cubierta o forjado superior.",
        ),
        PartidaInput(
            id="ventanas_eficientes",
            nombre="Sustitución de ventanas (RPT + doble/triple vidrio bajo emisivo)",
            categoria="envolvente",
            activa=True,
            unidad="m2",
            cantidad=area_huecos,
            coste_unitario=490.0,
            elegible_subvencion=True,
            ahorro_demanda_pct=0.18,
            ahorro_epnr_pct=0.15,
            mantenimiento_anual=25.0,
            descripcion="Carpintería con rotura de puente térmico y vidrios de baja transmitancia.",
        ),
        PartidaInput(
            id="aerotermia",
            nombre="Aerotermia alta eficiencia (calefacción + ACS)",
            categoria="climatizacion",
            activa=True,
            unidad="global",
            cantidad=1.0,
            coste_unitario=9800.0 if tipo_vivienda == "unifamiliar" else 7400.0,
            elegible_subvencion=True,
            ahorro_demanda_pct=0.05,
            ahorro_epnr_pct=0.45,
            mantenimiento_anual=120.0,
            descripcion="Bomba de calor aire-agua en sustitución de caldera fósil o resistencia eléctrica.",
        ),
        PartidaInput(
            id="ventilacion_recuperador",
            nombre="Ventilación mecánica con recuperación de calor",
            categoria="climatizacion",
            activa=False,
            unidad="global",
            cantidad=1.0,
            coste_unitario=3600.0,
            elegible_subvencion=True,
            ahorro_demanda_pct=0.12,
            ahorro_epnr_pct=0.10,
            mantenimiento_anual=75.0,
            descripcion="Renovación higiénica continua evitando pérdidas térmicas por apertura de ventanas.",
        ),
        PartidaInput(
            id="fotovoltaica",
            nombre="Instalación solar fotovoltaica + monitorización",
            categoria="renovables",
            activa=True,
            unidad="kWp",
            cantidad=4.0 if tipo_vivienda == "unifamiliar" else 2.0,
            coste_unitario=1350.0,
            elegible_subvencion=True,
            ahorro_demanda_pct=0.0,
            ahorro_epnr_pct=0.26,
            es_fotovoltaica=True,
            mantenimiento_anual=60.0,
            descripcion="Generación eléctrica renovable para autoconsumo de bomba de calor y consumos domésticos.",
        ),
        PartidaInput(
            id="habitabilidad_reforma",
            nombre="Acondicionamiento interior y habitabilidad (no subvencionable)",
            categoria="habitabilidad",
            activa=False,
            unidad="global",
            cantidad=1.0,
            coste_unitario=14000.0,
            elegible_subvencion=False,
            ahorro_demanda_pct=0.0,
            ahorro_epnr_pct=0.0,
            mantenimiento_anual=0.0,
            descripcion="Reforma de baños, fontanería, electricidad o acabados interiores excluidos de ayudas energéticas.",
        ),
    ]


def get_presets() -> list[dict]:
    """Devuelve 4 escenarios listos para usar en el simulador."""
    rural_partidas = build_default_partidas(120.0, "unifamiliar")

    piso_partidas = build_default_partidas(85.0, "piso")
    for p in piso_partidas:
        if p.id in ("envolvente_sate", "cubierta_aislamiento", "fotovoltaica"):
            p.activa = False
        if p.id == "ventanas_eficientes":
            p.activa = True
        if p.id == "aerotermia":
            p.activa = True

    solar_partidas = build_default_partidas(150.0, "unifamiliar")
    for p in solar_partidas:
        if p.id == "fotovoltaica":
            p.cantidad = 5.5
        if p.id == "ventilacion_recuperador":
            p.activa = True

    integral_partidas = build_default_partidas(110.0, "unifamiliar")
    for p in integral_partidas:
        if p.id == "habitabilidad_reforma":
            p.activa = True
            p.coste_unitario = 16000.0

    presets = [
        {
            "id": "rural_unifamiliar",
            "nombre": "Vivienda Rural Unifamiliar (120 m²)",
            "resumen": "Casa de pueblo con envolvente + aerotermia + FV bajo programa Reto Demográfico.",
            "input": SimulationInput(
                nombre_proyecto="Vivienda Rural Unifamiliar (120 m²)",
                superficie_m2=120.0,
                zona_climatica="D",
                tipo_vivienda="unifamiliar",
                letra_actual="F",
                regimen_territorial="rural_reto_demografico",
                financiado_pct=40.0,
                interes_prestamo_pct=4.0,
                plazo_prestamo_anos=10,
                meses_cobro_subvencion=15,
                partidas=rural_partidas,
            ).model_dump(),
        },
        {
            "id": "piso_urbano",
            "nombre": "Piso Urbano en Bloque (85 m²)",
            "resumen": "Sustitución de ventanas + aerotermia compacta con régimen estatal general.",
            "input": SimulationInput(
                nombre_proyecto="Piso Urbano en Bloque (85 m²)",
                superficie_m2=85.0,
                zona_climatica="C",
                tipo_vivienda="piso",
                letra_actual="E",
                regimen_territorial="espana_general",
                financiado_pct=0.0,
                meses_cobro_subvencion=12,
                partidas=piso_partidas,
            ).model_dump(),
        },
        {
            "id": "unifamiliar_solar_pro",
            "nombre": "Unifamiliar Eficiente + FV 5,5 kWp (150 m²)",
            "resumen": "Paquete completo de máxima eficiencia y recuperación de calor en clima severo (Zona E).",
            "input": SimulationInput(
                nombre_proyecto="Unifamiliar Eficiente + FV 5,5 kWp (150 m²)",
                superficie_m2=150.0,
                zona_climatica="E",
                tipo_vivienda="unifamiliar",
                letra_actual="G",
                regimen_territorial="espana_general",
                financiado_pct=60.0,
                interes_prestamo_pct=3.8,
                plazo_prestamo_anos=12,
                meses_cobro_subvencion=16,
                partidas=solar_partidas,
            ).model_dump(),
        },
        {
            "id": "reforma_integral_habitabilidad",
            "nombre": "Reforma Integral + Habitabilidad (110 m²)",
            "resumen": "Combina mejora energética subvencionable con reforma interior no elegible para visualizar la brecha financiera.",
            "input": SimulationInput(
                nombre_proyecto="Reforma Integral + Habitabilidad (110 m²)",
                superficie_m2=110.0,
                zona_climatica="D",
                tipo_vivienda="unifamiliar",
                letra_actual="F",
                regimen_territorial="navarra_foral",
                financiado_pct=50.0,
                interes_prestamo_pct=4.5,
                plazo_prestamo_anos=10,
                meses_cobro_subvencion=18,
                partidas=integral_partidas,
            ).model_dump(),
        },
    ]
    return deepcopy(presets)


def get_catalog() -> dict:
    """Devuelve catálogo de partidas por defecto, zonas climáticas y regímenes."""
    return {
        "partidas_default": [p.model_dump() for p in build_default_partidas(120.0, "unifamiliar")],
        "zonas_climaticas": ZONAS_CLIMATICAS_INFO,
        "regimenes_territoriales": [
            {
                "id": key,
                "nombre": val["nombre"],
                "descripcion": val["descripcion"],
                "tramos_epnr": val["tramos_epnr"],
                "bono_fv_por_kwp": val["bono_fv_por_kwp"],
                "bono_fv_tope": val["bono_fv_tope"],
                "cae_eur_kwh": val["cae_eur_kwh"],
            }
            for key, val in REGIMENES_TERRITORIALES.items()
        ],
        "letras_cee": ["G", "F", "E", "D", "C", "B", "A"],
    }
