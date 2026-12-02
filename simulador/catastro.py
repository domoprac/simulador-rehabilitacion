from __future__ import annotations

import json
import math
import re
import warnings
from typing import Any

import httpx
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

REF_CATASTRAL_RE = re.compile(r"^[A-Z0-9]{14}([A-Z0-9]{6})?$")
SEC_CONSULTA_DNPRC_URL = (
    "https://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCallejero.asmx/Consulta_DNPRC"
)
_USER_AGENT = "SimuladorRehabilitacion/1.0"


def _fetch_text(url: str, fetcher: Any = None, timeout: float = 8.0) -> str:
    """Obtiene texto remoto usando httpx o un fetcher inyectable para pruebas offline."""
    headers = {"User-Agent": _USER_AGENT}
    if fetcher is None:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            res = client.get(url, headers=headers)
            res.raise_for_status()
            return res.text
    if isinstance(fetcher, httpx.Client):
        res = fetcher.get(url, headers=headers)
        res.raise_for_status()
        return res.text
    if isinstance(fetcher, httpx.BaseTransport):
        with httpx.Client(transport=fetcher, timeout=timeout, follow_redirects=True) as client:
            res = client.get(url, headers=headers)
            res.raise_for_status()
            return res.text
    if callable(fetcher):
        res = fetcher(url)
        if isinstance(res, str):
            return res
        if isinstance(res, bytes):
            return res.decode("utf-8", errors="replace")
        if isinstance(res, dict):
            return json.dumps(res)
        if hasattr(res, "raise_for_status"):
            res.raise_for_status()
        if hasattr(res, "text"):
            return str(res.text)
        return str(res)
    raise TypeError("Tipo de fetcher no soportado para consulta catastral.")


def _parse_spanish_float(raw: str) -> float | None:
    """Convierte importes o superficies en formato español ('1.240,50 m²', '120,5', '120.5') a float."""
    if not raw:
        return None
    m = re.search(r"\d+(?:[.,]\d+)*", raw.strip())
    if not m:
        return None
    token = m.group(0)
    if "," in token and "." in token:
        # Formato español con separador de miles '.' y decimal ','
        normalized = token.replace(".", "").replace(",", ".")
    elif "," in token:
        normalized = token.replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", token):
        normalized = token.replace(".", "")
    else:
        normalized = token
    try:
        return float(normalized)
    except ValueError:
        return None


def validar_referencia_catastral(ref: str) -> dict:
    """Valida el formato estándar de la Referencia Catastral española (14 o 20 caracteres)."""
    limpia = re.sub(r"\s+", "", (ref or "").upper())
    valida = bool(REF_CATASTRAL_RE.match(limpia))
    return {
        "referencia": limpia,
        "valida": valida,
        "tipo": (
            "Parcela (14 caracteres)"
            if len(limpia) == 14 and valida
            else ("Inmueble (20 caracteres)" if len(limpia) == 20 and valida else "Formato no válido")
        ),
    }


def consultar_superficie_navarra(
    cod_muni: int,
    poligono: int,
    parcela: int,
    fetcher: Any = None,
) -> dict:
    """
    Consulta opcional al Catastro de Navarra con parámetros numéricos validados.
    Nunca falla silenciosamente devolviendo un número ficticio: indica si encontró dato o no.
    """
    url = (
        "https://catastro.navarra.es/ref_catastral/unidades.aspx"
        f"?C={cod_muni}&PO={poligono}&PA={parcela}&lang=es"
    )
    try:
        raw_html = _fetch_text(url, fetcher=fetcher, timeout=8.0)
        soup = BeautifulSoup(raw_html, "html.parser")
        for td in soup.find_all("td"):
            txt = td.get_text(" ", strip=True)
            if "Construida" in txt or "Total" in txt:
                sig = td.find_next("td")
                if sig:
                    sup = _parse_spanish_float(sig.get_text(" ", strip=True))
                    if sup is not None and 10.0 <= sup <= 10000.0:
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


def _first_nonempty(values: list[Any]) -> str | None:
    for v in values:
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _parse_sfc_value(raw_sfc: Any) -> float | None:
    if raw_sfc is None or isinstance(raw_sfc, bool):
        return None
    if isinstance(raw_sfc, (int, float)):
        val = float(raw_sfc)
        return val if math.isfinite(val) else None
    return _parse_spanish_float(str(raw_sfc))


def _parse_sec_json(raw_json: str, val: dict) -> dict:
    payload = json.loads(raw_json)
    root = payload.get("consulta_dnprcResult", payload) if isinstance(payload, dict) else {}
    if not isinstance(root, dict):
        root = {}

    if root.get("encontrado") is False:
        return {
            "referencia": val["referencia"],
            "valida": True,
            "tipo": val["tipo"],
            "encontrado": False,
            "superficie_m2": None,
            "uso": None,
            "municipio": None,
            "provincia": None,
            "fuente": "Sede Electrónica del Catastro (SEC)",
            "mensaje": str(root.get("mensaje") or "No se encontraron datos para la referencia catastral."),
        }

    # Revisar bloques de error SEC en JSON
    lerr = root.get("lerr")
    if isinstance(lerr, dict):
        raw_err = lerr.get("err")
        if isinstance(raw_err, dict):
            err_des = raw_err.get("des")
        elif isinstance(raw_err, list) and raw_err:
            err_des = _first_nonempty([e.get("des") for e in raw_err if isinstance(e, dict)])
            if not err_des and not isinstance(raw_err[0], dict):
                err_des = str(raw_err[0])
        else:
            err_des = lerr.get("des")
        if err_des and not root.get("bico") and not root.get("lbi"):
            return {
                "referencia": val["referencia"],
                "valida": True,
                "tipo": val["tipo"],
                "encontrado": False,
                "superficie_m2": None,
                "uso": None,
                "municipio": None,
                "provincia": None,
                "fuente": "Sede Electrónica del Catastro (SEC)",
                "mensaje": f"Catastro SEC: {err_des}",
            }
    elif isinstance(lerr, list) and lerr and not root.get("bico") and not root.get("lbi"):
        first_err = lerr[0]
        err_des = first_err.get("des") if isinstance(first_err, dict) else str(first_err)
        return {
            "referencia": val["referencia"],
            "valida": True,
            "tipo": val["tipo"],
            "encontrado": False,
            "superficie_m2": None,
            "uso": None,
            "municipio": None,
            "provincia": None,
            "fuente": "Sede Electrónica del Catastro (SEC)",
            "mensaje": f"Catastro SEC: {err_des}",
        }

    # Extraer inmuebles desde formato plano o estructura oficial SEC
    bis: list[dict[str, Any]] = []
    if isinstance(root.get("bico"), dict):
        bi = root["bico"].get("bi")
        if isinstance(bi, dict):
            bis.append(bi)
        elif isinstance(bi, list):
            bis.extend([x for x in bi if isinstance(x, dict)])
    if isinstance(root.get("lbi"), dict):
        bi_list = root["lbi"].get("bi")
        if isinstance(bi_list, list):
            bis.extend([x for x in bi_list if isinstance(x, dict)])
        elif isinstance(bi_list, dict):
            bis.append(bi_list)
    elif isinstance(root.get("lbi"), list):
        bis.extend([x for x in root["lbi"] if isinstance(x, dict)])

    total_sup = 0.0
    usos: list[str] = []
    municipios: list[str] = []
    provincias: list[str] = []

    if bis:
        for bi in bis:
            debi = bi.get("debi") if isinstance(bi.get("debi"), dict) else {}
            dt = bi.get("dt") if isinstance(bi.get("dt"), dict) else {}
            raw_sfc = debi.get("sfc")
            if raw_sfc is None or isinstance(raw_sfc, bool):
                raw_sfc = bi.get("sfc")
            if raw_sfc is None or isinstance(raw_sfc, bool):
                raw_sfc = debi.get("st")
            if raw_sfc is None or isinstance(raw_sfc, bool):
                raw_sfc = bi.get("superficie_m2")
            sup_val = _parse_sfc_value(raw_sfc)
            if sup_val is not None and 1.0 <= sup_val <= 50000.0:
                total_sup += sup_val
            uso = debi.get("luso") or bi.get("luso") or bi.get("uso")
            if isinstance(uso, str) and uso.strip():
                usos.append(uso.strip())
            muni = dt.get("nm") or bi.get("nm") or bi.get("municipio")
            if isinstance(muni, str) and muni.strip():
                municipios.append(muni.strip())
            prov = dt.get("np") or bi.get("np") or bi.get("provincia")
            if isinstance(prov, str) and prov.strip():
                provincias.append(prov.strip())
    else:
        raw_sfc = root.get("superficie_m2")
        if raw_sfc is None or isinstance(raw_sfc, bool):
            raw_sfc = root.get("sfc")
        if raw_sfc is None or isinstance(raw_sfc, bool):
            raw_sfc = root.get("st")
        sup_val = _parse_sfc_value(raw_sfc)
        if sup_val is not None:
            total_sup = sup_val
        for k in ("uso", "luso"):
            if isinstance(root.get(k), str) and root[k].strip():
                usos.append(root[k].strip())
        for k in ("municipio", "nm"):
            if isinstance(root.get(k), str) and root[k].strip():
                municipios.append(root[k].strip())
        for k in ("provincia", "np"):
            if isinstance(root.get(k), str) and root[k].strip():
                provincias.append(root[k].strip())

    if 10.0 <= total_sup <= 50000.0:
        sup_rounded = round(total_sup, 2)
        return {
            "referencia": val["referencia"],
            "valida": True,
            "tipo": val["tipo"],
            "encontrado": True,
            "superficie_m2": sup_rounded,
            "uso": _first_nonempty(usos),
            "municipio": _first_nonempty(municipios),
            "provincia": _first_nonempty(provincias),
            "fuente": "Sede Electrónica del Catastro (SEC)",
            "mensaje": f"Inmueble localizado en SEC: {sup_rounded:.2f} m².",
        }

    return {
        "referencia": val["referencia"],
        "valida": True,
        "tipo": val["tipo"],
        "encontrado": False,
        "superficie_m2": None,
        "uso": _first_nonempty(usos),
        "municipio": _first_nonempty(municipios),
        "provincia": _first_nonempty(provincias),
        "fuente": "Sede Electrónica del Catastro (SEC)",
        "mensaje": "No se detectó superficie construida válida en la respuesta de la SEC.",
    }


def _parse_sec_xml(raw_xml: str, val: dict) -> dict:
    # html.parser evita cualquier riesgo de XXE / expansión de entidades DTD
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(raw_xml, "html.parser")

    bi_tags = soup.find_all("bi")
    err_des_tags = [t.get_text(" ", strip=True) for t in soup.find_all("des") if t.get_text(strip=True)]
    cuerr_tag = soup.find("cuerr")
    cuerr_val = int(cuerr_tag.get_text(strip=True)) if cuerr_tag and cuerr_tag.get_text(strip=True).isdigit() else 0

    if (cuerr_val > 0 or err_des_tags) and not bi_tags:
        err_msg = err_des_tags[0] if err_des_tags else "Referencia no encontrada en el Catastro."
        return {
            "referencia": val["referencia"],
            "valida": True,
            "tipo": val["tipo"],
            "encontrado": False,
            "superficie_m2": None,
            "uso": None,
            "municipio": None,
            "provincia": None,
            "fuente": "Sede Electrónica del Catastro (SEC)",
            "mensaje": f"Catastro SEC: {err_msg}",
        }

    total_sup = 0.0
    if bi_tags:
        for bi in bi_tags:
            sfc_tag = bi.find("sfc") or bi.find("st") or bi.find("ssp")
            if sfc_tag:
                sup = _parse_spanish_float(sfc_tag.get_text(" ", strip=True))
                if sup is not None and 1.0 <= sup <= 50000.0:
                    total_sup += sup
    else:
        for tag_name in ("sfc", "st", "ssp", "superficie"):
            tag = soup.find(tag_name)
            if tag:
                sup = _parse_spanish_float(tag.get_text(" ", strip=True))
                if sup is not None and 10.0 <= sup <= 50000.0:
                    total_sup = sup
                    break

    uso_tag = soup.find("luso") or soup.find("uso")
    muni_tag = soup.find("nm") or soup.find("municipio")
    prov_tag = soup.find("np") or soup.find("provincia")

    uso = uso_tag.get_text(" ", strip=True) if uso_tag and uso_tag.get_text(strip=True) else None
    municipio = muni_tag.get_text(" ", strip=True) if muni_tag and muni_tag.get_text(strip=True) else None
    provincia = prov_tag.get_text(" ", strip=True) if prov_tag and prov_tag.get_text(strip=True) else None

    if 10.0 <= total_sup <= 50000.0:
        sup_rounded = round(total_sup, 2)
        return {
            "referencia": val["referencia"],
            "valida": True,
            "tipo": val["tipo"],
            "encontrado": True,
            "superficie_m2": sup_rounded,
            "uso": uso,
            "municipio": municipio,
            "provincia": provincia,
            "fuente": "Sede Electrónica del Catastro (SEC)",
            "mensaje": f"Inmueble localizado en SEC: {sup_rounded:.2f} m².",
        }

    return {
        "referencia": val["referencia"],
        "valida": True,
        "tipo": val["tipo"],
        "encontrado": False,
        "superficie_m2": None,
        "uso": uso,
        "municipio": municipio,
        "provincia": provincia,
        "fuente": "Sede Electrónica del Catastro (SEC)",
        "mensaje": "No se detectó superficie construida válida para esta referencia catastral.",
    }


def consultar_referencia_catastral(referencia: str, fetcher: Any = None) -> dict:
    """
    Consulta la Sede Electrónica del Catastro (SEC) nacional por Referencia Catastral (14 o 20 caracteres).
    Valida primero localmente antes de realizar llamadas de red y maneja errores sin fabricar datos.
    """
    val = validar_referencia_catastral(referencia)
    if not val["valida"]:
        return {
            "referencia": val["referencia"],
            "valida": False,
            "tipo": val["tipo"],
            "encontrado": False,
            "superficie_m2": None,
            "uso": None,
            "municipio": None,
            "provincia": None,
            "fuente": "Sede Electrónica del Catastro (SEC)",
            "mensaje": "Referencia catastral con formato no válido (debe tener 14 o 20 caracteres alfanuméricos).",
        }

    url = f"{SEC_CONSULTA_DNPRC_URL}?Provincia=&Municipio=&RC={val['referencia']}"
    try:
        raw_text = _fetch_text(url, fetcher=fetcher, timeout=8.0)
        if raw_text.lstrip().startswith("{"):
            return _parse_sec_json(raw_text, val)
        return _parse_sec_xml(raw_text, val)
    except Exception as exc:
        return {
            "referencia": val["referencia"],
            "valida": True,
            "tipo": val["tipo"],
            "encontrado": False,
            "superficie_m2": None,
            "uso": None,
            "municipio": None,
            "provincia": None,
            "fuente": "Sede Electrónica del Catastro (SEC)",
            "mensaje": f"Servicio catastral no disponible en este momento ({type(exc).__name__}). Introduce los m² manualmente.",
        }
