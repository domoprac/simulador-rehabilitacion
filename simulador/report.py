from __future__ import annotations

import os
import httpx

from .catalog import REGIMENES_TERRITORIALES
from .engine import run_simulation
from .models import ChecklistItem, ReportOutput, SimulationInput


def _construir_checklist(data: SimulationInput, tiene_fv: bool, tiene_subvencion: bool, tiene_irpf: bool) -> list[ChecklistItem]:
    items = [
        ChecklistItem(
            fase="1. Previo a la obra",
            hito="Certificado de Eficiencia Energética (CEE) inicial registrado",
            responsable="Técnico certificador competente",
            criticidad="Alta",
            detalle="Imprescindible antes de iniciar obras para acreditar el consumo EPNR de partida y la mejora posterior.",
        ),
        ChecklistItem(
            fase="1. Previo a la obra",
            hito="Licencia urbanística / declaración responsable y bonificación ICIO",
            responsable="Promotor / Ayuntamiento",
            criticidad="Alta",
            detalle=f"Solicitar bonificación del ICIO ({data.bonificacion_icio_pct:.0f}% configurada) junto al proyecto o memoria técnica.",
        ),
    ]
    if data.aplicar_caes:
        items.append(
            ChecklistItem(
                fase="1. Previo a la obra",
                hito="Acuerdo previo de cesión de CAEs",
                responsable="Promotor / Sujeto delegado CAE",
                criticidad="Media",
                detalle="Firmar convenio antes de contratar/ejecutar si la actuación requiere fecha posterior a la adhesión.",
            )
        )
    items.append(
        ChecklistItem(
            fase="2. Ejecución y pagos",
            hito="Pagos trazables por transferencia o tarjeta nominativa",
            responsable="Promotor",
            criticidad="Alta",
            detalle="Hacienda y los programas de subvención rechazan pagos en metálico. Conservar facturas detalladas por partida.",
        )
    )
    if tiene_fv:
        items.append(
            ChecklistItem(
                fase="3. Cierre técnico",
                hito="Boletín eléctrico (CIE) y legalización de autoconsumo",
                responsable="Instalador autorizado",
                criticidad="Alta",
                detalle="Necesario para compensación de excedentes con comercializadora y cobro del bono fotovoltaico.",
            )
        )
    if tiene_subvencion:
        items.append(
            ChecklistItem(
                fase="3. Cierre técnico",
                hito="CEE final registrado y justificación de subvención",
                responsable="Técnico / Agente rehabilitador",
                criticidad="Alta",
                detalle=f"Presentar cuenta justificativa dentro de plazo (cobro estimado en mes {data.meses_cobro_subvencion}).",
            )
        )
    if tiene_irpf:
        items.append(
            ChecklistItem(
                fase="4. Fiscalidad anual",
                hito="Declaración de deducción IRPF en Renta",
                responsable="Promotor / Asesor fiscal",
                criticidad="Alta",
                detalle="Aplicar porcentaje sobre la base pagada menos las subvenciones percibidas (sin doble cómputo).",
            )
        )
    if data.anos_bonificacion_ibi > 0:
        items.append(
            ChecklistItem(
                fase="4. Fiscalidad anual",
                hito="Solicitud de bonificación de IBI",
                responsable="Promotor / Ayuntamiento",
                criticidad="Informativa",
                detalle=f"Presentar CEE final para activar la bonificación de {data.bonificacion_ibi_pct:.0f}% durante {data.anos_bonificacion_ibi} años.",
            )
        )
    return items


def _llamar_groq_opcional(resumen_prompt: str) -> str | None:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": "llama-3.3-70b-versatile",
                    "messages": [{"role": "user", "content": resumen_prompt}],
                    "temperature": 0.3,
                    "max_tokens": 500,
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return None
    return None


def generate_report(data: SimulationInput, usar_ia: bool = False) -> ReportOutput:
    """Genera informe ejecutivo financiero y checklist administrativo completo."""
    res = run_simulation(data)
    regimen = REGIMENES_TERRITORIALES[data.regimen_territorial]["nombre"]
    tiene_fv = any(p.activa and p.es_fotovoltaica and p.cantidad > 0 for p in data.partidas)

    payback_txt = (
        f"{res.payback_simple_con_ayudas:.1f} años (descontado: {res.payback_descontado_con_ayudas:.1f} años)"
        if res.payback_simple_con_ayudas is not None
        else f"superior al horizonte de {data.horizonte_anos} años"
    )
    tir_txt = f"{res.tir_con_ayudas_pct:.2f}%" if res.tir_con_ayudas_pct is not None else "no definida"

    resumen_ejecutivo = (
        f"Proyecto '{data.nombre_proyecto}' ({data.superficie_m2:.0f} m², zona climática {data.zona_climatica}, "
        f"régimen {regimen}). Inversión total de {res.inversion_total:,.2f}€ "
        f"({res.inversion_elegible:,.2f}€ elegibles y {res.inversion_habitabilidad:,.2f}€ de habitabilidad, "
        f"más {res.icio_neto:,.2f}€ de ICIO neto). Con un ahorro estimado del {res.ahorro_epnr_pct:.1f}% en EPNR "
        f"(salto de letra {res.letra_actual} a {res.letra_estimada}), las ayudas directas y fiscales suman "
        f"{res.ayudas_y_fiscales_total:,.2f}€ ({res.cobertura_ayudas_pct:.1f}% de cobertura), dejando una "
        f"inversión neta de {res.inversion_neta_propietario:,.2f}€."
    )

    diagnostico_financiero = (
        f"El ahorro energético en el Año 1 se estima en {res.ahorro_anual_ano1:,.2f}€/año "
        f"(evitando {res.co2_evitado_kg_ano:,.0f} kg CO₂/año). El retorno simple con ayudas es {payback_txt}, "
        f"frente a {res.payback_simple_sin_ayudas:.1f} años sin ayudas"
        if res.payback_simple_sin_ayudas is not None
        else f"El ahorro energético en el Año 1 se estima en {res.ahorro_anual_ano1:,.2f}€/año "
        f"(evitando {res.co2_evitado_kg_ano:,.0f} kg CO₂/año). El retorno simple con ayudas es {payback_txt}, "
        f"mientras que sin ayudas no amortiza dentro del horizonte."
    )
    diagnostico_financiero += (
        f". El VAN a {data.horizonte_anos} años (tasa {data.tasa_descuento_pct:.1f}%) es de "
        f"{res.van_con_ayudas:,.2f}€ y la TIR alcanza el {tir_txt}."
    )

    checklist = _construir_checklist(
        data,
        tiene_fv=tiene_fv,
        tiene_subvencion=res.subvenciones_energeticas_total > 0,
        tiene_irpf=res.deduccion_irpf > 0,
    )

    narrativa_ia = None
    origen: str = "determinista"
    if usar_ia:
        prompt = (
            "Redacta una recomendación ejecutiva breve (máximo 150 palabras, español claro y técnico) "
            "para un propietario que evalúa esta rehabilitación:\n"
            f"{resumen_ejecutivo}\n{diagnostico_financiero}\n"
            f"Liquidez puente máxima requerida: {res.liquidez_puente_requerida:,.2f}€."
        )
        narrativa_ia = _llamar_groq_opcional(prompt)
        if narrativa_ia:
            origen = "groq"

    return ReportOutput(
        titulo=f"Informe Financiero de Rehabilitación — {data.nombre_proyecto}",
        resumen_ejecutivo=resumen_ejecutivo,
        diagnostico_financiero=diagnostico_financiero,
        alertas_liquidez=res.alertas,
        checklist_tramites=checklist,
        narrativa_ia=narrativa_ia,
        origen_narrativa=origen,  # type: ignore[arg-type]
    )
