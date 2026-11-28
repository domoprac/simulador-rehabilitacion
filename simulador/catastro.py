from __future__ import annotations

import re
import httpx
from bs4 import BeautifulSoup

REF_CATASTRAL_RE = re.compile(r"^[A-Z0-9]{14}([A-Z0-9]{6})?$")


def validar_referencia_catastral(ref: str) -> dict:
    """Valida el formato estándar de la Referencia Catastral española (14 o 20 caracteres)."""
    limpia = re.sub(r"\s+", "", ref.upper())
    valida = bool(REF_CATASTRAL_RE.match(limpia))
    return {
        "referencia": limpia,
        "valida": valida,
        "tipo": "Parcela (14 caracteres)" if len(limpia) == 14 and valida else ("Inmueble (20 caracteres)" if len(limpia) == 20 and valida else "Formato no válido"),
    }


def consultar_superficie_navarra(cod_muni: int, poligono: int, parcela: int) -> dict:
    """
    Consulta opcional al Catastro de Navarra con parámetros numéricos validados.
    Nunca falla silenciosamente devolviendo un número ficticio: indica si encontró dato o no.
    """
    url = (
        "https://catastro.navarra.es/ref_catastral/unidades.aspx"
        f"?C={cod_muni}&PO={poligono}&PA={parcela}&lang=es"
    )
    try:
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            res = client.get(url, headers={"User-Agent": "SimuladorRehabilitacion/1.0"})
            res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        for td in soup.find_all("td"):
            txt = td.get_text(" ", strip=True)
            if "Construida" in txt or "Total" in txt:
                sig = td.find_next("td")
                if sig:
                    raw_val = sig.get_text(" ", strip=True).replace(".", "").replace(",", ".")
                    m = re.search(r"(\d+(?:\.\d+)?)", raw_val)
                    if m:
                        sup = float(m.group(1))
                        if 10.0 <= sup <= 10000.0:
                            return {
                                "encontrado": True,
                                "superficie_m2": round(sup, 2),
                                "fuente": "Catastro de Navarra (Tracasa)",
                                "mensaje": f"Superficie localizada: {sup:.2f} m².",
                            }
        return {
            "encontrado": False,
            "superficie_m2": None,
            "fuente": "Catastro de Navarra (Tracasa)",
            "mensaje": "No se detectó superficie construida en la respuesta; introduce los m² manualmente.",
        }
    except Exception as exc:
        return {
            "encontrado": False,
            "superficie_m2": None,
            "fuente": "Catastro de Navarra (Tracasa)",
            "mensaje": f"Servicio catastral no disponible en este momento ({type(exc).__name__}). Introduce los m² manualmente.",
        }
