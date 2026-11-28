from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field

PartidaCategoria = Literal["envolvente", "climatizacion", "renovables", "habitabilidad"]
PartidaUnidad = Literal["m2", "kWp", "ud", "global"]
ZonaClimatica = Literal["A", "B", "C", "D", "E"]
TipoVivienda = Literal["unifamiliar", "piso"]
LetraCEE = Literal["G", "F", "E", "D", "C", "B", "A"]
RegimenTerritorial = Literal[
    "espana_general",
    "rural_reto_demografico",
    "navarra_foral",
    "personalizado",
]


class PartidaInput(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    nombre: str = Field(..., min_length=1, max_length=120)
    categoria: PartidaCategoria
    activa: bool = True
    unidad: PartidaUnidad = "m2"
    cantidad: float = Field(default=1.0, ge=0.0, le=10000.0)
    coste_unitario: float = Field(default=0.0, ge=0.0, le=500000.0)
    elegible_subvencion: bool = True
    ahorro_demanda_pct: float = Field(default=0.0, ge=0.0, le=0.85)
    ahorro_epnr_pct: float = Field(default=0.0, ge=0.0, le=0.95)
    es_fotovoltaica: bool = False
    mantenimiento_anual: float = Field(default=0.0, ge=0.0, le=10000.0)
    descripcion: str = ""


class SimulationInput(BaseModel):
    nombre_proyecto: str = Field(default="Vivienda en rehabilitación", min_length=1, max_length=140)
    superficie_m2: float = Field(default=120.0, gt=10.0, le=5000.0)
    zona_climatica: ZonaClimatica = "D"
    tipo_vivienda: TipoVivienda = "unifamiliar"
    letra_actual: LetraCEE = "F"
    regimen_territorial: RegimenTerritorial = "rural_reto_demografico"
    precio_kwh_termico: float = Field(default=0.11, gt=0.01, le=2.0)
    precio_kwh_electrico: float = Field(default=0.20, gt=0.01, le=2.0)
    inflacion_energia_pct: float = Field(default=3.0, ge=0.0, le=20.0)
    tasa_descuento_pct: float = Field(default=3.5, ge=0.0, le=20.0)
    horizonte_anos: int = Field(default=25, ge=5, le=40)
    financiado_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    interes_prestamo_pct: float = Field(default=4.2, ge=0.0, le=25.0)
    plazo_prestamo_anos: int = Field(default=10, ge=1, le=30)
    meses_cobro_subvencion: int = Field(default=15, ge=1, le=36)
    aplicar_irpf: bool = True
    aplicar_caes: bool = True
    bonificacion_ibi_pct: float = Field(default=50.0, ge=0.0, le=100.0)
    anos_bonificacion_ibi: int = Field(default=3, ge=0, le=10)
    ibi_anual_actual: float = Field(default=450.0, ge=0.0, le=15000.0)
    bonificacion_icio_pct: float = Field(default=50.0, ge=0.0, le=95.0)
    tipo_icio_pct: float = Field(default=4.0, ge=0.0, le=6.0)
    subvencion_personalizada_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    tope_personalizado_eur: Optional[float] = Field(default=None, ge=0.0, le=250000.0)
    referencia_catastral: Optional[str] = Field(default=None, max_length=32)
    partidas: list[PartidaInput] = Field(default_factory=list)


class PartidaBreakdown(BaseModel):
    id: str
    nombre: str
    categoria: PartidaCategoria
    activa: bool
    elegible_subvencion: bool
    subtotal: float
    peso_pct: float
    ahorro_epnr_pct: float


class SubsidyDetail(BaseModel):
    nombre: str
    concepto: str
    monto: float
    porcentaje_efectivo: float
    anio_cobro: int
    plazo_orientativo: str
    tramite: str
    requisitos: str


class CashflowYear(BaseModel):
    anio: int
    ahorro_energetico: float
    bonificacion_fiscal: float
    subvencion_cobrada: float
    cuota_prestamo: float
    mantenimiento_y_reposicion: float
    flujo_neto_anual: float
    flujo_acumulado_con_ayudas: float
    flujo_acumulado_sin_ayudas: float
    capital_vivo_prestamo: float


class SimulationResult(BaseModel):
    nombre_proyecto: str
    inversion_partidas: float
    inversion_elegible: float
    inversion_habitabilidad: float
    icio_bruto: float
    ahorro_icio: float
    icio_neto: float
    inversion_total: float
    subvencion_principal: float
    bono_autoconsumo: float
    ingresos_caes: float
    subvenciones_energeticas_total: float
    base_deducible_irpf: float
    deduccion_irpf: float
    bonificacion_ibi_total: float
    ayudas_y_fiscales_total: float
    inversion_neta_propietario: float
    cobertura_ayudas_pct: float
    importe_financiado: float
    capital_propio_inicial: float
    liquidez_puente_requerida: float
    cuota_anual_prestamo: float
    intereses_totales_prestamo: float
    consumo_base_epnr_kwh_m2: float
    consumo_final_epnr_kwh_m2: float
    ahorro_epnr_pct: float
    ahorro_demanda_pct: float
    letra_actual: LetraCEE
    letra_estimada: LetraCEE
    ahorro_anual_ano1: float
    co2_evitado_kg_ano: float
    payback_simple_con_ayudas: Optional[float]
    payback_descontado_con_ayudas: Optional[float]
    payback_simple_sin_ayudas: Optional[float]
    van_con_ayudas: float
    van_sin_ayudas: float
    tir_con_ayudas_pct: Optional[float]
    tir_sin_ayudas_pct: Optional[float]
    desglose_partidas: list[PartidaBreakdown]
    desglose_ayudas: list[SubsidyDetail]
    flujo_caja: list[CashflowYear]
    alertas: list[str]


class ScenarioComparison(BaseModel):
    id: str
    nombre: str
    descripcion: str
    etiqueta_optimo: Optional[str] = None
    inversion_total: float
    subvenciones_total: float
    inversion_neta: float
    ahorro_epnr_pct: float
    letra_estimada: LetraCEE
    ahorro_anual_ano1: float
    payback_simple_con_ayudas: Optional[float]
    van_con_ayudas: float
    tir_con_ayudas_pct: Optional[float]
    cobertura_ayudas_pct: float
    liquidez_puente_requerida: float
    partidas_activas_ids: list[str]


class OptimizeResponse(BaseModel):
    escenario_actual_id: str
    optimo_payback_id: Optional[str]
    optimo_van_id: Optional[str]
    optimo_cobertura_id: Optional[str]
    escenarios: list[ScenarioComparison]


class ChecklistItem(BaseModel):
    fase: str
    hito: str
    responsable: str
    criticidad: Literal["Alta", "Media", "Informativa"]
    detalle: str


class ReportOutput(BaseModel):
    titulo: str
    resumen_ejecutivo: str
    diagnostico_financiero: str
    alertas_liquidez: list[str]
    checklist_tramites: list[ChecklistItem]
    narrativa_ia: Optional[str] = None
    origen_narrativa: Literal["determinista", "groq"] = "determinista"
