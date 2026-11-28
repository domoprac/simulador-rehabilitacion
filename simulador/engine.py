from __future__ import annotations

from typing import Optional
from .catalog import (
    CONSUMO_BASE_POR_LETRA,
    FACTOR_ZONA_CLIMATICA,
    REGIMENES_TERRITORIALES,
    UMBRALES_LETRA_EPNR,
)
from .models import (
    CashflowYear,
    LetraCEE,
    PartidaBreakdown,
    SimulationInput,
    SimulationResult,
    SubsidyDetail,
)

# Producción FV específica conservadora en España (kWh/kWp·año) y reparto autoconsumo/excedentes
FV_YIELD_KWH_KWP: dict[str, float] = {
    "A": 1580.0,
    "B": 1520.0,
    "C": 1400.0,
    "D": 1360.0,
    "E": 1280.0,
}

FACTOR_EMISION_CO2_KG_KWH = 0.24


def _estimar_letra_cee(consumo_epnr_kwh_m2: float) -> LetraCEE:
    for letra, umbral in UMBRALES_LETRA_EPNR:
        if consumo_epnr_kwh_m2 <= umbral:
            return letra  # type: ignore[return-value]
    return "G"


def _calcular_van(flujos: list[float], tasa_descuento: float) -> float:
    return sum(cf / ((1.0 + tasa_descuento) ** t) for t, cf in enumerate(flujos))


def _calcular_tir_pct(flujos: list[float]) -> Optional[float]:
    """Calcula la TIR anual en % mediante bisección robusta sobre flujo con cambio de signo."""
    if not flujos or len(flujos) < 2:
        return None
    has_pos = any(cf > 1e-6 for cf in flujos)
    has_neg = any(cf < -1e-6 for cf in flujos)
    if not (has_pos and has_neg):
        return None

    low, high = -0.90, 2.00
    f_low = _calcular_van(flujos, low)
    f_high = _calcular_van(flujos, high)
    if f_low * f_high > 0:
        return None

    for _ in range(80):
        mid = 0.5 * (low + high)
        f_mid = _calcular_van(flujos, mid)
        if abs(f_mid) < 1e-5:
            return round(mid * 100.0, 2)
        if f_low * f_mid <= 0:
            high = mid
            f_high = f_mid
        else:
            low = mid
            f_low = f_mid
    return round(0.5 * (low + high) * 100.0, 2)


def _calcular_payback_interpolado(acumulados: list[float]) -> Optional[float]:
    """Devuelve el año fraccionado en que el flujo acumulado pasa a >= 0."""
    if not acumulados:
        return None
    if acumulados[0] >= 0:
        return 0.0
    for t in range(1, len(acumulados)):
        if acumulados[t] >= 0:
            prev = acumulados[t - 1]
            curr = acumulados[t]
            delta = curr - prev
            if delta <= 0:
                return float(t)
            frac = (-prev) / delta
            return round((t - 1) + frac, 2)
    return None


def _cuota_prestamo_frances(principal: float, interes_anual_pct: float, plazo_anos: int) -> float:
    if principal <= 0 or plazo_anos <= 0:
        return 0.0
    r = interes_anual_pct / 100.0
    if r <= 1e-9:
        return principal / plazo_anos
    return principal * (r * (1.0 + r) ** plazo_anos) / (((1.0 + r) ** plazo_anos) - 1.0)


def _calcular_deduccion_irpf(
    ahorro_epnr_pct: float,
    ahorro_demanda_pct: float,
    base_deducible: float,
    letra_estimada: str,
) -> tuple[float, float, str]:
    """
    Deducciones estatales IRPF por mejora de eficiencia energética en vivienda:
    - 60% hasta 15.000€ acumulados (base max 5.000€/año o 15.000€ plurianual) si ahorro >=30% EPNR o letra A/B.
    - 40% sobre base max 7.500€ si ahorro >=30% en EPNR.
    - 20% sobre base max 5.000€ si ahorro >=7% en demanda calefacción/refrigeración.
    Nota: la base deducible excluye las subvenciones públicas percibidas.
    """
    if base_deducible <= 0:
        return 0.0, 0.0, "Sin base deducible tras descontar subvenciones."

    if ahorro_epnr_pct >= 30.0 and (letra_estimada in ("A", "B") or ahorro_epnr_pct >= 55.0):
        base_tope = min(base_deducible, 15000.0)
        return round(base_tope * 0.60, 2), 0.60, "Tramo 60% (mejora global / alcance clase A o B)"
    if ahorro_epnr_pct >= 30.0:
        base_tope = min(base_deducible, 7500.0)
        return round(base_tope * 0.40, 2), 0.40, "Tramo 40% (reducción ≥30% de energía primaria no renovable)"
    if ahorro_demanda_pct >= 7.0:
        base_tope = min(base_deducible, 5000.0)
        return round(base_tope * 0.20, 2), 0.20, "Tramo 20% (reducción ≥7% de demanda térmica)"
    return 0.0, 0.0, "No alcanza umbral mínimo (7% demanda o 30% EPNR)."


def run_simulation(data: SimulationInput) -> SimulationResult:
    """Ejecuta el cálculo completo financiero, energético, fiscal y plurianual."""
    partidas_activas = [p for p in data.partidas if p.activa and p.cantidad > 0 and p.coste_unitario >= 0]

    # 1. Presupuesto por partidas y separación elegible vs habitabilidad
    subtotales: dict[str, float] = {}
    inversion_partidas = 0.0
    inversion_elegible = 0.0
    inversion_habitabilidad = 0.0
    mantenimiento_base_anual = 0.0
    kwp_fv = 0.0

    for p in data.partidas:
        sub = round(p.cantidad * p.coste_unitario, 2) if p.activa else 0.0
        subtotales[p.id] = sub
        if p.activa:
            inversion_partidas += sub
            if p.elegible_subvencion:
                inversion_elegible += sub
            else:
                inversion_habitabilidad += sub
            mantenimiento_base_anual += p.mantenimiento_anual
            if p.es_fotovoltaica:
                kwp_fv += p.cantidad

    inversion_partidas = round(inversion_partidas, 2)
    inversion_elegible = round(inversion_elegible, 2)
    inversion_habitabilidad = round(inversion_habitabilidad, 2)

    # ICIO municipal (impuesto sobre construcciones) con bonificación opcional
    icio_bruto = round(inversion_partidas * (data.tipo_icio_pct / 100.0), 2)
    ahorro_icio = round(icio_bruto * (data.bonificacion_icio_pct / 100.0), 2)
    icio_neto = round(icio_bruto - ahorro_icio, 2)
    inversion_total = round(inversion_partidas + icio_neto, 2)

    desglose_partidas = [
        PartidaBreakdown(
            id=p.id,
            nombre=p.nombre,
            categoria=p.categoria,
            activa=p.activa,
            elegible_subvencion=p.elegible_subvencion,
            subtotal=subtotales[p.id],
            peso_pct=round((subtotales[p.id] / inversion_partidas * 100.0), 1) if inversion_partidas > 0 else 0.0,
            ahorro_epnr_pct=round(p.ahorro_epnr_pct * 100.0, 1) if p.activa else 0.0,
        )
        for p in data.partidas
    ]

    # 2. Modelo energético multiplicativo (evita superar 100% de ahorro)
    factor_zona = FACTOR_ZONA_CLIMATICA[data.zona_climatica]
    consumo_base_kwh_m2 = round(CONSUMO_BASE_POR_LETRA[data.letra_actual] * factor_zona, 2)
    consumo_base_total_kwh = consumo_base_kwh_m2 * data.superficie_m2

    residual_demanda = 1.0
    residual_epnr = 1.0
    for p in partidas_activas:
        residual_demanda *= max(0.0, 1.0 - p.ahorro_demanda_pct)
        residual_epnr *= max(0.0, 1.0 - p.ahorro_epnr_pct)

    ahorro_demanda_pct = round((1.0 - residual_demanda) * 100.0, 2)
    ahorro_epnr_pct = round((1.0 - residual_epnr) * 100.0, 2)

    consumo_final_kwh_m2 = round(consumo_base_kwh_m2 * residual_epnr, 2)
    consumo_final_total_kwh = consumo_final_kwh_m2 * data.superficie_m2
    kwh_ahorrados_epnr = max(0.0, consumo_base_total_kwh - consumo_final_total_kwh)

    letra_estimada = _estimar_letra_cee(consumo_final_kwh_m2)

    # Ahorro económico Año 1:
    # - El ahorro no-FV valora energía evitada al precio mixto térmico/eléctrico según presencia de aerotermia.
    # - La FV genera kWh valorados entre autoconsumo directo (precio eléctrico) y excedentes (45% precio).
    tiene_aerotermia = any(p.id == "aerotermia" for p in partidas_activas)
    precio_medio_ahorro = (
        0.55 * data.precio_kwh_termico + 0.45 * data.precio_kwh_electrico
        if tiene_aerotermia
        else 0.80 * data.precio_kwh_termico + 0.20 * data.precio_kwh_electrico
    )
    # Separar contribución de partidas no-FV vs generación FV para evitar doble conteo
    residual_epnr_sin_fv = 1.0
    for p in partidas_activas:
        if not p.es_fotovoltaica:
            residual_epnr_sin_fv *= max(0.0, 1.0 - p.ahorro_epnr_pct)
    kwh_ahorrados_sin_fv = max(0.0, consumo_base_total_kwh * (1.0 - residual_epnr_sin_fv))
    ahorro_no_fv_ano1 = kwh_ahorrados_sin_fv * precio_medio_ahorro

    produccion_fv_kwh = kwp_fv * FV_YIELD_KWH_KWP[data.zona_climatica]
    # 62% autoconsumo directo al precio eléctrico, 38% compensación excedentes al 45% del precio
    ahorro_fv_ano1 = produccion_fv_kwh * (0.62 * data.precio_kwh_electrico + 0.38 * data.precio_kwh_electrico * 0.45)

    ahorro_anual_ano1 = round(ahorro_no_fv_ano1 + ahorro_fv_ano1, 2)
    co2_evitado_kg_ano = round((kwh_ahorrados_sin_fv + produccion_fv_kwh) * FACTOR_EMISION_CO2_KG_KWH, 1)

    # 3. Subvenciones públicas e incentivos fiscales
    regimen = REGIMENES_TERRITORIALES[data.regimen_territorial]
    anio_cobro_subv = 1 if data.meses_cobro_subvencion <= 12 else 2

    subvencion_principal = 0.0
    regla_principal = "No alcanza el 30% de ahorro EPNR requerido."
    porc_aplicado = 0.0

    # Base elegible para subvención energética excluyendo fotovoltaica si tiene bono específico (o total elegible en personalizado)
    coste_fv = sum(subtotales[p.id] for p in partidas_activas if p.es_fotovoltaica)
    base_subv_principal = max(0.0, inversion_elegible - (coste_fv if data.regimen_territorial != "personalizado" else 0.0))

    if data.regimen_territorial == "personalizado":
        porc_manual = (data.subvencion_personalizada_pct if data.subvencion_personalizada_pct is not None else 40.0) / 100.0
        tope_manual = data.tope_personalizado_eur if data.tope_personalizado_eur is not None else 15000.0
        if inversion_elegible > 0 and ahorro_epnr_pct > 0:
            subvencion_principal = min(inversion_elegible * porc_manual, tope_manual)
            porc_aplicado = porc_manual
            regla_principal = f"Régimen personalizado ({porc_manual*100:.0f}% con tope {tope_manual:,.0f}€)"
    else:
        for tramo in regimen["tramos_epnr"]:
            if ahorro_epnr_pct >= tramo["min_ahorro_pct"]:
                porc_aplicado = tramo["porcentaje"]
                subvencion_principal = min(base_subv_principal * porc_aplicado, tramo["tope_eur"])
                regla_principal = (
                    f"Tramo ≥{tramo['min_ahorro_pct']:.0f}% ahorro EPNR "
                    f"({porc_aplicado*100:.0f}%, tope {tramo['tope_eur']:,.0f}€)"
                )
                break

    subvencion_principal = round(subvencion_principal, 2)

    bono_autoconsumo = 0.0
    if kwp_fv > 0 and regimen["bono_fv_por_kwp"] > 0:
        bono_autoconsumo = round(min(kwp_fv * regimen["bono_fv_por_kwp"], regimen["bono_fv_tope"], coste_fv * 0.65), 2)

    ingresos_caes = 0.0
    if data.aplicar_caes and kwh_ahorrados_sin_fv > 0:
        ingresos_caes = round(min(kwh_ahorrados_sin_fv * regimen["cae_eur_kwh"], inversion_elegible * 0.15), 2)

    subvenciones_energeticas_total = round(subvencion_principal + bono_autoconsumo + ingresos_caes, 2)
    # Tope de seguridad: las subvenciones directas no pueden superar el 90% de la inversión elegible
    if inversion_elegible > 0 and subvenciones_energeticas_total > inversion_elegible * 0.90:
        factor_ajuste = (inversion_elegible * 0.90) / subvenciones_energeticas_total
        subvencion_principal = round(subvencion_principal * factor_ajuste, 2)
        bono_autoconsumo = round(bono_autoconsumo * factor_ajuste, 2)
        ingresos_caes = round(ingresos_caes * factor_ajuste, 2)
        subvenciones_energeticas_total = round(subvencion_principal + bono_autoconsumo + ingresos_caes, 2)

    # Regla real de IRPF: se deduce sobre la inversión elegible pagada descontando subvenciones percibidas
    base_deducible_irpf = round(max(0.0, inversion_elegible - subvenciones_energeticas_total), 2)
    deduccion_irpf = 0.0
    irpf_porc = 0.0
    irpf_razon = "Deducción IRPF desactivada por el usuario."
    if data.aplicar_irpf:
        deduccion_irpf, irpf_porc, irpf_razon = _calcular_deduccion_irpf(
            ahorro_epnr_pct, ahorro_demanda_pct, base_deducible_irpf, letra_estimada
        )

    bonificacion_ibi_anual = round(data.ibi_anual_actual * (data.bonificacion_ibi_pct / 100.0), 2)
    bonificacion_ibi_total = round(bonificacion_ibi_anual * data.anos_bonificacion_ibi, 2) if inversion_elegible > 0 else 0.0

    ayudas_y_fiscales_total = round(
        subvenciones_energeticas_total + deduccion_irpf + bonificacion_ibi_total, 2
    )
    inversion_neta_propietario = round(max(0.0, inversion_total - ayudas_y_fiscales_total), 2)
    cobertura_ayudas_pct = round(
        (ayudas_y_fiscales_total / inversion_total * 100.0) if inversion_total > 0 else 0.0, 1
    )

    desglose_ayudas: list[SubsidyDetail] = []
    if subvencion_principal > 0:
        desglose_ayudas.append(
            SubsidyDetail(
                nombre="Subvención Eficiencia Energética",
                concepto=f"{regimen['nombre']} · {regla_principal}",
                monto=subvencion_principal,
                porcentaje_efectivo=round(subvencion_principal / inversion_total * 100.0, 1) if inversion_total else 0.0,
                anio_cobro=anio_cobro_subv,
                plazo_orientativo=f"Mes {data.meses_cobro_subvencion} tras justificación",
                tramite="CEE inicial + CEE final registrado + facturas y justificantes bancarios",
                requisitos=f"Ahorro EPNR alcanzado: {ahorro_epnr_pct:.1f}% (salto {data.letra_actual} → {letra_estimada})",
            )
        )
    if bono_autoconsumo > 0:
        desglose_ayudas.append(
            SubsidyDetail(
                nombre="Incentivo Autoconsumo Fotovoltaico",
                concepto=f"Instalación de {kwp_fv:.1f} kWp vinculada a rehabilitación",
                monto=bono_autoconsumo,
                porcentaje_efectivo=round(bono_autoconsumo / inversion_total * 100.0, 1) if inversion_total else 0.0,
                anio_cobro=anio_cobro_subv,
                plazo_orientativo=f"Mes {data.meses_cobro_subvencion}",
                tramite="Boletín eléctrico (CIE), registro de autoconsumo y memoria técnica",
                requisitos="Potencia instalada registrada y contrato de compensación de excedentes",
            )
        )
    if ingresos_caes > 0:
        desglose_ayudas.append(
            SubsidyDetail(
                nombre="Monetización de CAEs",
                concepto="Certificados de Ahorro Energético por kWh final ahorrado",
                monto=ingresos_caes,
                porcentaje_efectivo=round(ingresos_caes / inversion_total * 100.0, 1) if inversion_total else 0.0,
                anio_cobro=1,
                plazo_orientativo="3-6 meses tras fin de obra",
                tramite="Cesión a sujeto obligado o delegado CAE con ficha estandarizada",
                requisitos="Actuación no iniciada antes de convenio CAE o ficha validada",
            )
        )
    if deduccion_irpf > 0:
        desglose_ayudas.append(
            SubsidyDetail(
                nombre="Deducción Fiscal IRPF",
                concepto=f"{irpf_razon} sobre base neta de {base_deducible_irpf:,.0f}€",
                monto=deduccion_irpf,
                porcentaje_efectivo=round(deduccion_irpf / inversion_total * 100.0, 1) if inversion_total else 0.0,
                anio_cobro=1,
                plazo_orientativo="Campaña Renta siguiente (Año 1)",
                tramite="CEE previo y posterior inscritos en registro autonómico + pago nominativo no en efectivo",
                requisitos="Base deducible = inversión elegible menos subvenciones directas percibidas",
            )
        )
    if bonificacion_ibi_total > 0:
        desglose_ayudas.append(
            SubsidyDetail(
                nombre="Bonificación Municipal IBI",
                concepto=f"{data.bonificacion_ibi_pct:.0f}% durante {data.anos_bonificacion_ibi} años ({bonificacion_ibi_anual:,.0f}€/año)",
                monto=bonificacion_ibi_total,
                porcentaje_efectivo=round(bonificacion_ibi_total / inversion_total * 100.0, 1) if inversion_total else 0.0,
                anio_cobro=1,
                plazo_orientativo=f"Años 1 a {data.anos_bonificacion_ibi}",
                tramite="Solicitud ante Ayuntamiento adjuntando CEE final / licencia de obra",
                requisitos="Sujeto a ordenanza fiscal municipal vigente",
            )
        )

    # 4. Financiación y liquidez puente
    importe_financiado = round(inversion_total * (data.financiado_pct / 100.0), 2)
    capital_propio_inicial = round(inversion_total - importe_financiado, 2)
    cuota_anual_prestamo = round(
        _cuota_prestamo_frances(importe_financiado, data.interes_prestamo_pct, data.plazo_prestamo_anos), 2
    )
    intereses_totales_prestamo = round(
        max(0.0, cuota_anual_prestamo * data.plazo_prestamo_anos - importe_financiado), 2
    )

    # 5. Flujo de caja anual (t = 0..horizonte_anos)
    tasa_inf = data.inflacion_energia_pct / 100.0
    tasa_desc = data.tasa_descuento_pct / 100.0
    r_prestamo = data.interes_prestamo_pct / 100.0

    flujo_caja: list[CashflowYear] = []
    flujos_con_ayudas: list[float] = []
    flujos_sin_ayudas: list[float] = []
    acum_con = 0.0
    acum_sin = 0.0
    acum_desc_con = 0.0
    flujos_desc_con: list[float] = []
    capital_vivo = importe_financiado

    # Año 0: desembolso de obra (capital propio)
    cf0_con = -capital_propio_inicial
    cf0_sin = -capital_propio_inicial
    acum_con += cf0_con
    acum_sin += cf0_sin
    acum_desc_con += cf0_con
    flujos_con_ayudas.append(cf0_con)
    flujos_sin_ayudas.append(cf0_sin)
    flujos_desc_con.append(acum_desc_con)

    flujo_caja.append(
        CashflowYear(
            anio=0,
            ahorro_energetico=0.0,
            bonificacion_fiscal=0.0,
            subvencion_cobrada=0.0,
            cuota_prestamo=0.0,
            mantenimiento_y_reposicion=0.0,
            flujo_neto_anual=round(cf0_con, 2),
            flujo_acumulado_con_ayudas=round(acum_con, 2),
            flujo_acumulado_sin_ayudas=round(acum_sin, 2),
            capital_vivo_prestamo=round(capital_vivo, 2),
        )
    )

    min_acum_con = acum_con
    coste_inversor_fv = round(kwp_fv * 240.0, 2) if kwp_fv > 0 else 0.0

    for t in range(1, data.horizonte_anos + 1):
        ahorro_t = round(ahorro_anual_ano1 * ((1.0 + tasa_inf) ** (t - 1)), 2)

        subv_t = 0.0
        if t == anio_cobro_subv:
            subv_t += subvencion_principal + bono_autoconsumo
        if t == 1:
            subv_t += ingresos_caes
        subv_t = round(subv_t, 2)

        fiscal_t = 0.0
        if t == 1:
            fiscal_t += deduccion_irpf
        if 1 <= t <= data.anos_bonificacion_ibi and inversion_elegible > 0:
            fiscal_t += bonificacion_ibi_anual
        fiscal_t = round(fiscal_t, 2)

        cuota_t = cuota_anual_prestamo if (importe_financiado > 0 and t <= data.plazo_prestamo_anos) else 0.0
        if capital_vivo > 0 and cuota_t > 0:
            interes_t = capital_vivo * r_prestamo
            amort_t = max(0.0, cuota_t - interes_t)
            capital_vivo = max(0.0, capital_vivo - amort_t)
        elif t > data.plazo_prestamo_anos:
            capital_vivo = 0.0

        mant_t = mantenimiento_base_anual
        if t == 12 and coste_inversor_fv > 0:
            mant_t += coste_inversor_fv
        mant_t = round(mant_t, 2)

        cf_con = round(ahorro_t + subv_t + fiscal_t - cuota_t - mant_t, 2)
        cf_sin = round(ahorro_t - cuota_t - mant_t, 2)

        acum_con = round(acum_con + cf_con, 2)
        acum_sin = round(acum_sin + cf_sin, 2)
        acum_desc_con = round(acum_desc_con + cf_con / ((1.0 + tasa_desc) ** t), 2)

        min_acum_con = min(min_acum_con, acum_con)
        flujos_con_ayudas.append(cf_con)
        flujos_sin_ayudas.append(cf_sin)
        flujos_desc_con.append(acum_desc_con)

        flujo_caja.append(
            CashflowYear(
                anio=t,
                ahorro_energetico=ahorro_t,
                bonificacion_fiscal=fiscal_t,
                subvencion_cobrada=subv_t,
                cuota_prestamo=round(cuota_t, 2),
                mantenimiento_y_reposicion=mant_t,
                flujo_neto_anual=cf_con,
                flujo_acumulado_con_ayudas=acum_con,
                flujo_acumulado_sin_ayudas=acum_sin,
                capital_vivo_prestamo=round(capital_vivo, 2),
            )
        )

    liquidez_puente_requerida = round(abs(min_acum_con), 2) if min_acum_con < 0 else 0.0

    acum_list_con = [row.flujo_acumulado_con_ayudas for row in flujo_caja]
    acum_list_sin = [row.flujo_acumulado_sin_ayudas for row in flujo_caja]

    payback_simple_con = _calcular_payback_interpolado(acum_list_con)
    payback_desc_con = _calcular_payback_interpolado(flujos_desc_con)
    payback_simple_sin = _calcular_payback_interpolado(acum_list_sin)

    van_con = round(_calcular_van(flujos_con_ayudas, tasa_desc), 2)
    van_sin = round(_calcular_van(flujos_sin_ayudas, tasa_desc), 2)
    tir_con = _calcular_tir_pct(flujos_con_ayudas)
    tir_sin = _calcular_tir_pct(flujos_sin_ayudas)

    # 6. Alertas sistémicas inteligentes
    alertas: list[str] = []
    if inversion_partidas == 0:
        alertas.append("No hay partidas activas seleccionadas. Activa al menos una partida para simular.")
    if 0 < ahorro_epnr_pct < 30.0:
        falta = round(30.0 - ahorro_epnr_pct, 1)
        alertas.append(
            f"El ahorro EPNR actual ({ahorro_epnr_pct:.1f}%) no alcanza el umbral del 30% (faltan {falta} puntos porcentuales) para desbloquear subvenciones principales e IRPF 40%."
        )
    if liquidez_puente_requerida > capital_propio_inicial + 100.0:
        alertas.append(
            f"Atención a liquidez puente: la exposición acumulada máxima alcanza {liquidez_puente_requerida:,.0f}€ antes de cobrar ayudas (mes {data.meses_cobro_subvencion})."
        )
    elif subvenciones_energeticas_total > 0 and data.financiado_pct == 0:
        if data.meses_cobro_subvencion == 12:
            plazo_cobro_txt = "en torno al mes 12"
        elif data.meses_cobro_subvencion < 12:
            plazo_cobro_txt = f"entre el mes {data.meses_cobro_subvencion} y el mes 12"
        else:
            plazo_cobro_txt = f"entre el mes 12 y el mes {data.meses_cobro_subvencion}"
        alertas.append(
            f"Brecha temporal: debes adelantar {inversion_total:,.0f}€ al ejecutar la obra y recuperarás {subvenciones_energeticas_total + deduccion_irpf:,.0f}€ {plazo_cobro_txt}."
        )
    if inversion_habitabilidad > 0:
        alertas.append(
            f"Incluye {inversion_habitabilidad:,.0f}€ de obra de habitabilidad no subvencionable ni deducible en IRPF."
        )

    return SimulationResult(
        nombre_proyecto=data.nombre_proyecto,
        inversion_partidas=inversion_partidas,
        inversion_elegible=inversion_elegible,
        inversion_habitabilidad=inversion_habitabilidad,
        icio_bruto=icio_bruto,
        ahorro_icio=ahorro_icio,
        icio_neto=icio_neto,
        inversion_total=inversion_total,
        subvencion_principal=subvencion_principal,
        bono_autoconsumo=bono_autoconsumo,
        ingresos_caes=ingresos_caes,
        subvenciones_energeticas_total=subvenciones_energeticas_total,
        base_deducible_irpf=base_deducible_irpf,
        deduccion_irpf=deduccion_irpf,
        bonificacion_ibi_total=bonificacion_ibi_total,
        ayudas_y_fiscales_total=ayudas_y_fiscales_total,
        inversion_neta_propietario=inversion_neta_propietario,
        cobertura_ayudas_pct=cobertura_ayudas_pct,
        importe_financiado=importe_financiado,
        capital_propio_inicial=capital_propio_inicial,
        liquidez_puente_requerida=liquidez_puente_requerida,
        cuota_anual_prestamo=cuota_anual_prestamo,
        intereses_totales_prestamo=intereses_totales_prestamo,
        consumo_base_epnr_kwh_m2=consumo_base_kwh_m2,
        consumo_final_epnr_kwh_m2=consumo_final_kwh_m2,
        ahorro_epnr_pct=ahorro_epnr_pct,
        ahorro_demanda_pct=ahorro_demanda_pct,
        letra_actual=data.letra_actual,
        letra_estimada=letra_estimada,
        ahorro_anual_ano1=ahorro_anual_ano1,
        co2_evitado_kg_ano=co2_evitado_kg_ano,
        payback_simple_con_ayudas=payback_simple_con,
        payback_descontado_con_ayudas=payback_desc_con,
        payback_simple_sin_ayudas=payback_simple_sin,
        van_con_ayudas=van_con,
        van_sin_ayudas=van_sin,
        tir_con_ayudas_pct=tir_con,
        tir_sin_ayudas_pct=tir_sin,
        desglose_partidas=desglose_partidas,
        desglose_ayudas=desglose_ayudas,
        flujo_caja=flujo_caja,
        alertas=alertas,
    )
