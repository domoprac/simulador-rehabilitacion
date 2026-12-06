from __future__ import annotations

import html
import os
import re
import unicodedata
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Literal, Optional

import httpx
from pydantic import BaseModel, Field

from .catalog import (
    REGIMENES_TERRITORIALES,
    UMBRALES_LETRA_EPNR,
    ZONAS_CLIMATICAS_INFO,
    build_default_partidas,
)
from .catastro import consultar_referencia_catastral, consultar_superficie_navarra
from .engine import run_simulation
from .models import (
    LetraCEE,
    OptimizeResponse,
    RegimenTerritorial,
    ReportOutput,
    SimulationInput,
    SimulationResult,
    TipoVivienda,
    ZonaClimatica,
)
from .optimizer import optimize_scenarios
from .report import _construir_checklist, generate_report

AssistantIntent = Literal[
    "consulta_datos",
    "estimacion_preliminar",
    "comparar_escenarios",
    "consulta_catastro",
    "consulta_catalogo",
    "ayuda",
]

STANDARD_MEASURE_BUNDLE: list[str] = [
    "envolvente_sate",
    "cubierta_aislamiento",
    "ventanas_eficientes",
    "aerotermia",
    "fotovoltaica",
]

_VALID_MEASURE_IDS = {
    "envolvente_sate",
    "cubierta_aislamiento",
    "ventanas_eficientes",
    "aerotermia",
    "ventilacion_recuperador",
    "fotovoltaica",
    "habitabilidad_reforma",
}

_MEASURE_LABELS: dict[str, str] = {
    "envolvente_sate": "Aislamiento de fachada (SATE)",
    "cubierta_aislamiento": "Aislamiento de cubierta",
    "ventanas_eficientes": "Ventanas eficientes",
    "aerotermia": "Aerotermia",
    "ventilacion_recuperador": "Ventilación con recuperador",
    "fotovoltaica": "Solar fotovoltaica",
    "habitabilidad_reforma": "Reforma de habitabilidad",
}

_MEASURE_KEYWORDS: dict[str, list[str]] = {
    "envolvente_sate": [
        "sate",
        "fachada",
        "aislamiento exterior",
        "aislar fachada",
        "insuflado",
        "envolvente",
    ],
    "cubierta_aislamiento": [
        "cubierta",
        "tejado",
        "bajocubierta",
        "bajo cubierta",
        "envolvente",
    ],
    "ventanas_eficientes": [
        "ventana",
        "ventanas",
        "carpinteria",
        "vidrio",
        "doble acristalamiento",
        "triple vidrio",
        "acristalamiento",
        "huecos",
        "envolvente",
    ],
    "aerotermia": [
        "aerotermia",
        "bomba de calor",
        "calefaccion",
        "climatizacion",
        "acs",
        "sustituir caldera",
        "cambiar caldera",
        "quitar caldera",
    ],
    "ventilacion_recuperador": [
        "ventilacion",
        "recuperador",
        "vrc",
    ],
    "fotovoltaica": [
        "fotovoltaica",
        "placas solares",
        "paneles solares",
        "placas",
        "paneles",
        "autoconsumo",
        "solar",
        "kwp",
    ],
    "habitabilidad_reforma": [
        "habitabilidad",
        "reforma interior",
        "banos",
        "cocina",
        "fontaneria",
        "acabados",
    ],
}

_NAVARRA_MUNICIPIOS: dict[str, int] = {
    "santacara": 220,
    "pamplona": 201,
    "iruna": 201,
    "tudela": 232,
    "estella": 97,
    "lizarra": 97,
    "tafalla": 227,
    "olite": 191,
    "erriberri": 191,
    "sanguesa": 216,
    "alsasua": 10,
    "altsasu": 10,
    "baztan": 50,
    "burlada": 60,
    "baranain": 42,
}

# Mapa completo de provincias españolas y ciudades principales -> (zona_climatica, regimen_territorial)
_PROVINCE_TO_CLIMATE_AND_REGIME: dict[str, tuple[ZonaClimatica, RegimenTerritorial]] = {
    # Navarra -> Zona D y régimen foral
    "navarra": ("D", "navarra_foral"),
    "pamplona": ("D", "navarra_foral"),
    "iruna": ("D", "navarra_foral"),
    "tudela": ("D", "navarra_foral"),
    "estella": ("D", "navarra_foral"),
    "tafalla": ("D", "navarra_foral"),
    "santacara": ("D", "navarra_foral"),
    "olite": ("D", "navarra_foral"),
    "sanguesa": ("D", "navarra_foral"),
    # Zona A (Canarias / litoral cálido)
    "las palmas": ("A", "espana_general"),
    "santa cruz de tenerife": ("A", "espana_general"),
    "tenerife": ("A", "espana_general"),
    "gran canaria": ("A", "espana_general"),
    "lanzarote": ("A", "espana_general"),
    "fuerteventura": ("A", "espana_general"),
    "la palma": ("A", "espana_general"),
    "canarias": ("A", "espana_general"),
    # Zona B (Costa mediterránea / sur)
    "valencia": ("B", "espana_general"),
    "alicante": ("B", "espana_general"),
    "elche": ("B", "espana_general"),
    "castellon": ("B", "espana_general"),
    "murcia": ("B", "espana_general"),
    "cartagena": ("B", "espana_general"),
    "malaga": ("B", "espana_general"),
    "marbella": ("B", "espana_general"),
    "sevilla": ("B", "espana_general"),
    "cadiz": ("B", "espana_general"),
    "jerez": ("B", "espana_general"),
    "almeria": ("B", "espana_general"),
    "huelva": ("B", "espana_general"),
    "cordoba": ("B", "espana_general"),
    "palma": ("B", "espana_general"),
    "baleares": ("B", "espana_general"),
    "illes balears": ("B", "espana_general"),
    "mallorca": ("B", "espana_general"),
    "menorca": ("B", "espana_general"),
    "ibiza": ("B", "espana_general"),
    "ceuta": ("B", "espana_general"),
    "melilla": ("B", "espana_general"),
    # Zona C (Costa norte / valle bajo / climas templados)
    "barcelona": ("C", "espana_general"),
    "tarragona": ("C", "espana_general"),
    "girona": ("C", "espana_general"),
    "gerona": ("C", "espana_general"),
    "bilbao": ("C", "espana_general"),
    "vizcaya": ("C", "espana_general"),
    "bizkaia": ("C", "espana_general"),
    "san sebastian": ("C", "espana_general"),
    "donostia": ("C", "espana_general"),
    "guipuzcoa": ("C", "espana_general"),
    "gipuzkoa": ("C", "espana_general"),
    "santander": ("C", "espana_general"),
    "cantabria": ("C", "espana_general"),
    "oviedo": ("C", "espana_general"),
    "gijon": ("C", "espana_general"),
    "asturias": ("C", "espana_general"),
    "a coruna": ("C", "espana_general"),
    "coruna": ("C", "espana_general"),
    "santiago de compostela": ("C", "espana_general"),
    "pontevedra": ("C", "espana_general"),
    "vigo": ("C", "espana_general"),
    "lugo": ("C", "espana_general"),
    "ourense": ("C", "espana_general"),
    "orense": ("C", "espana_general"),
    "badajoz": ("C", "espana_general"),
    "caceres": ("C", "espana_general"),
    "toledo": ("C", "espana_general"),
    "granada": ("C", "espana_general"),
    # Zona D (Interior peninsular / meseta)
    "madrid": ("D", "espana_general"),
    "alcala de henares": ("D", "espana_general"),
    "getafe": ("D", "espana_general"),
    "zaragoza": ("D", "espana_general"),
    "huesca": ("D", "espana_general"),
    "valladolid": ("D", "espana_general"),
    "salamanca": ("D", "espana_general"),
    "zamora": ("D", "espana_general"),
    "palencia": ("D", "espana_general"),
    "alava": ("D", "espana_general"),
    "araba": ("D", "espana_general"),
    "vitoria": ("D", "espana_general"),
    "logrono": ("D", "espana_general"),
    "la rioja": ("D", "espana_general"),
    "rioja": ("D", "espana_general"),
    "lleida": ("D", "espana_general"),
    "lerida": ("D", "espana_general"),
    "albacete": ("D", "espana_general"),
    "cuenca": ("D", "espana_general"),
    "guadalajara": ("D", "espana_general"),
    "jaen": ("D", "espana_general"),
    "ciudad real": ("D", "espana_general"),
    # Zona E (Alta meseta / montaña)
    "burgos": ("E", "espana_general"),
    "soria": ("E", "espana_general"),
    "avila": ("E", "espana_general"),
    "leon": ("E", "espana_general"),
    "segovia": ("E", "espana_general"),
    "teruel": ("E", "espana_general"),
}


class PreliminaryEstimate(BaseModel):
    inversion_total: float
    ayudas_y_fiscales_total: float
    inversion_neta_propietario: float
    cobertura_ayudas_pct: float
    ahorro_epnr_pct: float
    ahorro_demanda_pct: float
    letra_actual: LetraCEE
    letra_estimada: LetraCEE
    ahorro_anual_ano1: float
    payback_simple_con_ayudas: Optional[float] = None


class AssistantTurnResult(BaseModel):
    reply: str
    intent: AssistantIntent
    needs_more_info: bool
    missing_fields: list[str]
    collected_params: dict[str, Any]
    catastro_result: Optional[dict[str, Any]] = None
    preliminary_estimate: Optional[PreliminaryEstimate] = None
    scenario_comparison: Optional[dict[str, Any]] = None
    simulation_input: Optional[SimulationInput] = None
    simulation_result: Optional[SimulationResult] = None
    report_ready: bool = False


_NUM_TOKEN_RE = r"(?<!\d)(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)"

_NEG_INF_NONOPT = r"\s+(?:poner|incluir|anadir|meter|instalar|colocar|aplicar|incorporar)"
_NEG_OPT_INF = rf"(?:{_NEG_INF_NONOPT})?"

_NEG_STOP_RE = re.compile(
    r"[.,;!?]"
    r"|(?:\by\s+)?\b(?:pero|sino|aunque|con|mejor|anado|anade|anadir|pongo|pon|ponme|poner|incluyo|incluye|incluir|meto|mete|meter|instalo|instala|instalar|coloco|coloca|colocar|aplico|aplica|aplicar|incorporo|incorpora|incorporar|quiero|necesito|solo|unicamente|deja|dejar|dejo|dejame|mantener|manten|mantengo|mantiene|conserva|conservar|conservo)\b"
)

_NEG_TRIGGER_RE = re.compile(
    r"\b(?:"
    rf"sin(?:\s+tener\s+que)?{_NEG_OPT_INF}"
    rf"|no\s+(?:quiero|necesito|me\s+interesa|deseo|busco)(?:\s+tener\s+que)?{_NEG_OPT_INF}"
    r"|no\s+(?:me\s+pongas|pongas|pongo|poner|incluyas|incluyo|incluir|anadas|anado|anadir|metas|meto|meter|instales|instalo|instalar|coloques|coloco|colocar|apliques|aplico|aplicar|incorpores|incorporo|incorporar)"
    rf"|tampoco(?:\s+(?:quiero|necesito|me\s+interesa|deseo|busco){_NEG_OPT_INF}|\s+(?:pongas|incluyas|anadas|metas|instales|coloques)|{_NEG_INF_NONOPT})?"
    rf"|ni(?:\s+(?:quiero|necesito|me\s+interesa|deseo|busco){_NEG_OPT_INF}|\s+(?:pongas|incluyas|anadas|metas|instales|coloques)|{_NEG_INF_NONOPT})?"
    r"|quito|quita|quitar|elimino|elimina|eliminar|descarto|descarta|descartar|excluyo|excluye|excluir|suprimo|suprime|suprimir|retiro|retira|retirar"
    r")\b"
)

_NEGATION_MEASURE_ALIASES: dict[str, tuple[str, ...]] = {
    pid: tuple(
        kw for kw in keywords if kw not in {"sustituir caldera", "cambiar caldera", "quitar caldera", "kwp"}
    )
    for pid, keywords in _MEASURE_KEYWORDS.items()
}

_ALL_MEASURE_ALIASES = sorted(
    {alias for aliases in _NEGATION_MEASURE_ALIASES.values() for alias in aliases},
    key=len,
    reverse=True,
)

_DIRECT_NO_MEASURE_RE = re.compile(
    r"\bno\s+(?:(?:la|las|el|los)\s+)?(?:" + "|".join(re.escape(a) for a in _ALL_MEASURE_ALIASES) + r")\b"
)

_SOLO_DESIRE_VERBS = r"(?:quiero|necesito|deseo|busco|me\s+interesa|pretendo|prefiero)"
_SOLO_IMPERATIVES = r"(?:pongas|incluyas|anadas|metas|instales|coloques|apliques|incorpores)"

_SOLO_MEASURE_RE = re.compile(
    r"\bsolo\s+(?:(?:quiero|necesito|deseo|busco|me\s+interesa|pretendo|prefiero|pon|ponme|poner|incluye|incluir|anadir|meter|instalar|colocar|aplicar|incorporar|con|de|el|la|los|las|un|una|unos|unas)\s+)*(?:"
    + "|".join(re.escape(a) for a in _ALL_MEASURE_ALIASES)
    + r")\b"
)

_SOLO_NEG_PREFIX_RE = re.compile(
    rf"\b(?:(?:no|tampoco|ni)(?:\s+(?:solo|unicamente))?(?:\s+{_SOLO_DESIRE_VERBS})?(?:\s+tener\s+que)?{_NEG_OPT_INF}"
    rf"|no(?:\s+(?:solo|unicamente))?\s+es"
    rf"|(?:no|tampoco|ni)(?:\s+{_SOLO_DESIRE_VERBS})?(?:\s+que)?(?:\s+me)?\s+{_SOLO_IMPERATIVES}"
    r")\s+$"
)
_SOLO_QUIERO_RE = re.compile(r"\bsolo quiero\b")
_UNICAMENTE_RE = re.compile(r"\bunicamente\b")
_SOLO_ENVOLVENTE_RE = re.compile(r"\bsolo envolvente\b")


def _has_unnegated_solo(norm_text: str, pattern: re.Pattern[str]) -> bool:
    for match in pattern.finditer(norm_text):
        prefix = norm_text[max(0, match.start() - 96):match.start()]
        if not _SOLO_NEG_PREFIX_RE.search(prefix):
            return True
    return False


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def _parse_num(token: str) -> float | None:
    cleaned = token.strip()
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
        cleaned = cleaned.replace(".", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _contains_phrase(norm_text: str, phrase: str) -> bool:
    return bool(re.search(rf"\b{re.escape(phrase)}\b", norm_text))


def _extract_measure_negations(norm_text: str) -> tuple[set[str], str]:
    """Detecta negaciones simples/compuestas con alias y enmascara sus fragmentos para evitar falsos positivos."""
    triggers = list(_NEG_TRIGGER_RE.finditer(norm_text)) + list(_DIRECT_NO_MEASURE_RE.finditer(norm_text))
    triggers.sort(key=lambda m: m.start())

    removed: set[str] = set()
    mask_spans: list[tuple[int, int]] = []
    for m in triggers:
        span_start = m.start()
        stop_match = _NEG_STOP_RE.search(norm_text, m.end())
        span_end = stop_match.start() if stop_match else len(norm_text)
        span_text = norm_text[span_start:span_end]

        matched_pids = [
            pid
            for pid, aliases in _NEGATION_MEASURE_ALIASES.items()
            if any(_contains_phrase(span_text, alias) for alias in aliases)
        ]
        if matched_pids:
            removed.update(matched_pids)
            mask_spans.append((span_start, span_end))

    if not mask_spans:
        return removed, norm_text

    chars = list(norm_text)
    for start, end in mask_spans:
        for idx in range(start, end):
            chars[idx] = " "
    return removed, "".join(chars)


def _default_params() -> dict[str, Any]:
    return {
        "nombre_proyecto": None,
        "superficie_m2": None,
        "tipo_vivienda": None,
        "zona_climatica": None,
        "ubicacion": None,
        "regimen_territorial": None,
        "letra_actual": None,
        "medidas_ids": [],
        "fotovoltaica_kwp": None,
        "habitabilidad_coste": None,
        "financiado_pct": None,
        "interes_prestamo_pct": None,
        "plazo_prestamo_anos": None,
        "aplicar_irpf": None,
        "aplicar_caes": None,
        "subvencion_personalizada_pct": None,
        "tope_personalizado_eur": None,
        "referencia_catastral": None,
        "navarra_parcela": None,
        "last_missing_fields": [],
        "pending_action": None,
    }


_LABELED_CADASTRAL_PREFIX_RE = re.compile(
    r"\b(?P<label>REFERENCIA(?:\s+CATASTRAL)?|REF(?:\s+CATASTRAL|\.(?:\s*CATASTRAL)?)?|CATASTRO|RC)(?=\s|[:=]|$)"
    r"(?:\s*(?:[:=]\s*ES\b\s*[:=]?|ES\b\s*[:=]?|[:=]))?\s*",
)

_UNLABELED_GROUPED_CADASTRAL_RE = re.compile(
    r"\b(\d[A-Z0-9]{6}[\s\-]+[A-Z0-9]{7}(?:[\s\-]+\d{4}(?:[\s\-]+)?[A-Z]{2})?)\b"
)


def _extract_cadastral_ref(message: str) -> str | None:
    upper = message.upper()

    # 1. Forma compacta de 14 o 20 caracteres alfanuméricos con dígito y letra
    for match in re.finditer(r"\b([A-Z0-9]{14}(?:[A-Z0-9]{6})?)\b", upper):
        token = match.group(1)
        if any(ch.isdigit() for ch in token) and any(ch.isalpha() for ch in token):
            return token

    # 2a. Forma espaciada o con guiones etiquetada (acumulación acotada de bloques)
    for label_match in _LABELED_CADASTRAL_PREFIX_RE.finditer(upper):
        tail = upper[label_match.end():]

        first_tok = re.match(r"^([A-Z0-9]+)", tail)
        if not first_tok:
            continue
        tokens = [first_tok.group(1)]
        pos = first_tok.end()
        while len(tokens) < 6:
            next_tok = re.match(r"^[\s\-]+([A-Z0-9]+)", tail[pos:])
            if not next_tok:
                break
            tokens.append(next_tok.group(1))
            pos += next_tok.end()

        parts: list[str] = []
        total_len = 0
        cand_14: str | None = None
        cand_20: str | None = None
        for tok in tokens:
            if len(tok) < 4 and not (len(tok) == 2 and total_len + 2 == 20):
                break
            if total_len + len(tok) > 20:
                break
            parts.append(tok)
            total_len += len(tok)
            joined = "".join(parts)
            if total_len == 14 and any(ch.isdigit() for ch in joined):
                cand_14 = joined
            elif total_len == 20 and any(ch.isdigit() for ch in joined):
                if joined[14:18].isdigit() and joined[18:20].isalpha():
                    cand_20 = joined
                break

        best = cand_20 or cand_14
        if best and any(ch.isdigit() for ch in best) and any(ch.isalpha() for ch in best):
            return best

    # 2b. Forma estándar agrupada sin etiqueta (7+7[+4[+2]]) empezando por dígito
    for match in _UNLABELED_GROUPED_CADASTRAL_RE.finditer(upper):
        compact = re.sub(r"[\s\-]+", "", match.group(1))
        if (
            len(compact) in (14, 20)
            and any(ch.isdigit() for ch in compact)
            and any(ch.isalpha() for ch in compact)
            and (len(compact) == 14 or (compact[14:18].isdigit() and compact[18:20].isalpha()))
        ):
            return compact

    # 3. Referencia explícitamente etiquetada aunque sea inválida para devolver diagnóstico limpio
    explicit_invalid = re.search(
        r"(?:REFERENCIA\s+CATASTRAL|REF\.?\s*CATASTRAL)\s*([:=])?\s*(?:(ES)(?=\s|[:=])\s*)?([:=])?\s*([\"']?)([A-Z0-9\-]{5,32})\4",
        upper,
    )
    if explicit_invalid:
        has_delim = bool(explicit_invalid.group(1) or explicit_invalid.group(3) or explicit_invalid.group(4))
        cand = explicit_invalid.group(5).strip("-")
        compact_cand = cand.replace("-", "")
        is_pure_digit_14_or_20 = len(compact_cand) in (14, 20) and compact_cand.isdigit()
        if (
            not is_pure_digit_14_or_20
            and cand not in {"ES", "DE", "LA", "EL", "NO", "SI"}
            and (has_delim or any(ch.isdigit() for ch in cand))
        ):
            return cand

    return None


def _extract_navarra_parcela(norm_text: str) -> dict[str, int] | None:
    pol_match = re.search(r"\bpol(?:igono|\.)?\s*(?:numero|num\.?|n[o°º]?)?\s*(\d{1,4})\b", norm_text)
    par_match = re.search(r"\bpar(?:cela|\.)?\s*(?:numero|num\.?|n[o°º]?)?\s*(\d{1,6})\b", norm_text)
    if not (pol_match and par_match):
        return None

    muni_match = re.search(
        r"\b(?:cod_?muni|municipio|muni)\s*(?:numero|num\.?|de|=|:)?\s*(\d{1,3})\b",
        norm_text,
    )
    cod_muni: int | None = int(muni_match.group(1)) if muni_match else None
    if cod_muni is None:
        for muni_name, code in _NAVARRA_MUNICIPIOS.items():
            if _contains_phrase(norm_text, muni_name):
                cod_muni = code
                break

    if cod_muni is None or cod_muni < 1 or cod_muni > 999:
        return None
    poligono = int(pol_match.group(1))
    parcela = int(par_match.group(1))
    if not (1 <= poligono <= 9999 and 1 <= parcela <= 999999):
        return None
    return {"cod_muni": cod_muni, "poligono": poligono, "parcela": parcela}


def _extract_location_and_regime(
    norm_text: str,
    prior_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}

    explicit_foral_phrases = (
        "regimen de navarra foral",
        "regimen foral de navarra",
        "regimen navarra foral",
        "foral de navarra",
        "navarra foral",
        "regimen foral",
        "regimen navarra",
    )
    location_text = norm_text
    for phrase in explicit_foral_phrases:
        location_text = re.sub(rf"\b{re.escape(phrase)}\b", " ", location_text)
    location_text = re.sub(r"\s+", " ", location_text).strip()

    # Buscar provincia/ciudad conocida (prioridad frases más largas primero)
    for place in sorted(_PROVINCE_TO_CLIMATE_AND_REGIME.keys(), key=len, reverse=True):
        if _contains_phrase(location_text, place):
            zona, reg = _PROVINCE_TO_CLIMATE_AND_REGIME[place]
            out["ubicacion"] = place.title()
            out["zona_climatica"] = zona
            out["regimen_territorial"] = reg
            break

    # Override explícito de zona climática
    zone_match = re.search(
        r"\b(?:zona(?:\s+climatica)?|clima)\s*(?:es|:|=)?\s*([a-e])\b",
        norm_text,
    )
    if zone_match:
        out["zona_climatica"] = zone_match.group(1).upper()

    # Overrides explícitos de régimen territorial
    if _contains_phrase(norm_text, "personalizado") or _contains_phrase(norm_text, "regimen personalizado"):
        out["regimen_territorial"] = "personalizado"
        pers_text = re.sub(
            r"\b(?:financiacion|financiado|prestamo|hipoteca|interes)\s*(?:del|al|de)?\s*\d+(?:[.,]\d+)?\s*%",
            " ",
            norm_text,
        )
        pct_match = re.search(
            r"\bpersonalizado\b[^.\n]{0,40}?(\d+(?:[.,]\d+)?)\s*%",
            pers_text,
        )
        if pct_match is None:
            pct_match = re.search(
                r"(\d+(?:[.,]\d+)?)\s*%[^.\n]{0,40}\b(?:regimen\s+)?personalizado\b",
                pers_text,
            )
        tope_match = re.search(rf"\btope\s*(?:de\s*)?{_NUM_TOKEN_RE}\b", norm_text)
        if pct_match:
            val_pct = _parse_num(pct_match.group(1))
            if val_pct is not None and 0 <= val_pct <= 100:
                out["subvencion_personalizada_pct"] = val_pct
        if tope_match:
            val_tope = _parse_num(tope_match.group(1))
            if val_tope is not None and 0 <= val_tope <= 250000:
                out["tope_personalizado_eur"] = val_tope
    elif any(
        _contains_phrase(norm_text, kw)
        for kw in (*explicit_foral_phrases, "foral")
    ):
        out["regimen_territorial"] = "navarra_foral"
        if out.get("zona_climatica") is None and not (prior_params or {}).get("zona_climatica"):
            out["zona_climatica"] = "D"
    elif any(
        _contains_phrase(norm_text, kw)
        for kw in ("reto demografico", "pree 5000", "rural", "menos de 5000", "menos de 5.000")
    ) or re.search(r"<\s*5\.?000", norm_text):
        out["regimen_territorial"] = "rural_reto_demografico"
    elif any(
        _contains_phrase(norm_text, kw)
        for kw in ("espana general", "regimen general", "estatal", "nextgen", "next gen", "prtr")
    ):
        out["regimen_territorial"] = "espana_general"
    elif _contains_phrase(norm_text, "pueblo") and (
        out.get("regimen_territorial") or (prior_params or {}).get("regimen_territorial")
    ) in (None, "espana_general"):
        out["regimen_territorial"] = "rural_reto_demografico"

    return out


def _extract_slots(message: str, prior_params: dict[str, Any]) -> dict[str, Any]:
    norm = _normalize(message)
    extracted: dict[str, Any] = {}
    last_missing = list(prior_params.get("last_missing_fields") or [])

    # Referencia catastral o parcela Navarra
    ref = _extract_cadastral_ref(message)
    if ref:
        extracted["referencia_catastral"] = ref
    nav_parcela = _extract_navarra_parcela(norm)
    if nav_parcela:
        extracted["navarra_parcela"] = nav_parcela
        extracted.setdefault("ubicacion", "Navarra")
        extracted.setdefault("zona_climatica", "D")
        extracted.setdefault("regimen_territorial", "navarra_foral")

    # Geografía y régimen
    geo = _extract_location_and_regime(norm, prior_params=prior_params)
    extracted.update(geo)

    # Superficie m2
    sup_match = re.search(
        rf"{_NUM_TOKEN_RE}\s*(?:m2|m²|metros\s*cuadrados|metros\b)",
        norm,
    )
    if sup_match:
        sup_val = _parse_num(sup_match.group(1))
        if sup_val is not None and 10.0 < sup_val <= 5000.0:
            extracted["superficie_m2"] = round(sup_val, 2)
    elif last_missing and last_missing[0] == "superficie_m2":
        # Respuesta corta numérica cuando se acaba de preguntar por la superficie
        bare_num = re.fullmatch(rf"(?:unos?\s+|aprox\.?\s*)?{_NUM_TOKEN_RE}\s*(?:m2|m²)?", norm)
        if bare_num:
            sup_val = _parse_num(bare_num.group(1))
            if sup_val is not None and 10.0 < sup_val <= 5000.0:
                extracted["superficie_m2"] = round(sup_val, 2)

    # Tipo de vivienda
    if any(
        _contains_phrase(norm, kw)
        for kw in ("piso", "apartamento", "atico", "duplex", "bloque", "plurifamiliar", "comunidad de vecinos")
    ):
        extracted["tipo_vivienda"] = "piso"
    elif any(
        _contains_phrase(norm, kw)
        for kw in ("unifamiliar", "casa", "chalet", "adosado", "pareado", "caserio", "casa de pueblo")
    ):
        extracted["tipo_vivienda"] = "unifamiliar"

    # Letra CEE actual (ignorar menciones de letra objetivo/meta deseada)
    letra_norm = re.sub(
        r"\b(?:"
        r"(?:para\s+)?(?:llegar|alcanzar|subir|pasar|bajar|mejorar|conseguir|lograr|obtener)\s+"
        r"(?:a\s+|hasta\s+)?(?:(?:la|una?)\s+)?(?:(?:letra|cee|calificacion|etiqueta|clase)\s*(?:energetica\s*)?(?:es|de|:|=)?\s*)?[a-g]"
        r"|(?:quiero|necesito|busco|deseo|me\s+gustaria|me\s+interesa|prefiero|pretendo|espero|quisiera|querria|aspir(?:o|amos)\s+a)\s+"
        r"(?:(?:tener|sacar|obtener|lograr|conseguir|alcanzar|llegar\s+a|subir\s+a|pasar\s+a)\s+)?"
        r"(?:(?:la|una?)\s+)?(?:letra|cee|calificacion|etiqueta|clase)\s*(?:energetica\s*)?(?:es|de|:|=)?\s*[a-g]"
        r"|(?:objetivo|meta|finalidad)\s*(?:es|de|:|=)?\s*(?:(?:la|una?)\s+)?(?:(?:letra|cee|calificacion|etiqueta|clase)\s*(?:energetica\s*)?(?:es|de|:|=)?\s*)?[a-g]"
        r"|(?:letra|cee|calificacion|etiqueta|clase)\s*(?:energetica\s*)?(?:objetivo|deseada|final|estimada|meta)\s*(?:es|de|:|=)?\s*[a-g]"
        r"|(?:para|hasta)\s+(?:(?:la|una?)\s+)?(?:letra|cee|calificacion|etiqueta|clase)\s*(?:energetica\s*)?[a-g]"
        r")\b",
        " ",
        norm,
    )
    letra_match = re.search(
        r"\b(?:letra|cee|calificacion|etiqueta|clase)\s*(?:energetica\s*)?(?:actual|inicial|de\s+partida)?\s*(?:es|de|:|=)?\s*([a-g])\b",
        letra_norm,
    )
    if letra_match:
        extracted["letra_actual"] = letra_match.group(1).upper()
    else:
        m2 = re.search(
            r"\b(?:actualmente(?:\s+(?:tengo|tiene))?|tengo|tiene)\s+"
            r"(?:una\s+([a-g])\b|([a-g])(?=$|\s*[.,;!?)]|\s+(?:en\s+(?:el\s+)?(?:cee|certificado)|de\s+(?:cee|certificado|calificacion|etiqueta|letra)|energetica|con\b|y\b|pero\b|para\b|sin\b)))",
            letra_norm,
        )
        if m2:
            extracted["letra_actual"] = (m2.group(1) or m2.group(2)).upper()

    # Detección de negaciones sobre medidas concretas (compuestas y con alias)
    removed_measures, norm_positive = _extract_measure_negations(norm)

    # Medidas / partidas (sobre texto sin fragmentos negados)
    added_measures: list[str] = []
    replace_measures = False

    if any(
        _contains_phrase(norm_positive, kw)
        for kw in (
            "rehabilitacion integral",
            "reforma energetica integral",
            "paquete completo",
            "reforma completa",
            "todas las medidas",
            "todo incluido",
        )
    ):
        added_measures.extend(STANDARD_MEASURE_BUNDLE)
    elif _contains_phrase(norm_positive, "solo envolvente"):
        added_measures.extend(["envolvente_sate", "cubierta_aislamiento", "ventanas_eficientes"])
        if _has_unnegated_solo(norm_positive, _SOLO_ENVOLVENTE_RE):
            replace_measures = True

    for pid, keywords in _MEASURE_KEYWORDS.items():
        if any(_contains_phrase(norm_positive, kw) for kw in keywords):
            if pid not in added_measures and pid not in removed_measures:
                added_measures.append(pid)

    # kWp fotovoltaica
    kwp_match = re.search(r"(\d+(?:[.,]\d+)?)\s*kwp\b", norm)
    if kwp_match and "fotovoltaica" not in removed_measures:
        kwp_val = _parse_num(kwp_match.group(1))
        if kwp_val is not None and 0.5 <= kwp_val <= 100.0:
            extracted["fotovoltaica_kwp"] = round(kwp_val, 2)
            if "fotovoltaica" not in added_measures:
                added_measures.append("fotovoltaica")

    # Habitabilidad coste
    hab_match = re.search(
        rf"(?:habitabilidad|reforma interior|banos|cocina)[^.\d]{{0,30}}{_NUM_TOKEN_RE}\s*(?:€|euros?\b)",
        norm,
    )
    if hab_match and "habitabilidad_reforma" not in removed_measures:
        hab_val = _parse_num(hab_match.group(1))
        if hab_val is not None and 500.0 <= hab_val <= 300000.0:
            extracted["habitabilidad_coste"] = round(hab_val, 2)
            if "habitabilidad_reforma" not in added_measures:
                added_measures.append("habitabilidad_reforma")

    # Opt-in explícito a valores por defecto
    defaults_opt_in = any(
        _contains_phrase(norm, kw)
        for kw in (
            "valores por defecto",
            "por defecto",
            "estandar",
            "lo habitual",
            "lo tipico",
            "como veas",
            "tu mismo",
        )
    )
    if defaults_opt_in:
        extracted["defaults_opt_in"] = True
        if not added_measures and not prior_params.get("medidas_ids"):
            added_measures.extend(m for m in STANDARD_MEASURE_BUNDLE if m not in removed_measures)

    if added_measures and (
        _has_unnegated_solo(norm_positive, _SOLO_QUIERO_RE)
        or _has_unnegated_solo(norm_positive, _UNICAMENTE_RE)
        or any(
            _contains_phrase(norm_positive, kw)
            for kw in ("cambia a", "en su lugar")
        )
        or _has_unnegated_solo(norm_positive, _SOLO_MEASURE_RE)
    ):
        replace_measures = True

    if added_measures or removed_measures or replace_measures:
        extracted["_added_measures"] = added_measures
        extracted["_removed_measures"] = list(removed_measures)
        extracted["_replace_measures"] = replace_measures

    # Financiación / IRPF / CAEs
    fin_match = re.search(
        r"(?:financiacion|financiado|prestamo|hipoteca)\s*(?:del|al|de)?\s*(\d+(?:[.,]\d+)?)\s*%",
        norm,
    )
    if fin_match:
        fin_val = _parse_num(fin_match.group(1))
        if fin_val is not None and 0.0 <= fin_val <= 100.0:
            extracted["financiado_pct"] = round(fin_val, 2)

    plazo_match = re.search(r"\b(?:a|plazo\s+de)\s+(\d{1,2})\s+anos\b", norm)
    if plazo_match:
        anos = int(plazo_match.group(1))
        if 1 <= anos <= 30:
            extracted["plazo_prestamo_anos"] = anos

    if _contains_phrase(norm, "sin irpf") or _contains_phrase(norm, "no aplicar irpf"):
        extracted["aplicar_irpf"] = False
    elif _contains_phrase(norm, "con irpf") or _contains_phrase(norm, "aplicar irpf"):
        extracted["aplicar_irpf"] = True

    if _contains_phrase(norm, "sin cae") or _contains_phrase(norm, "sin caes"):
        extracted["aplicar_caes"] = False
    elif _contains_phrase(norm, "con cae") or _contains_phrase(norm, "con caes"):
        extracted["aplicar_caes"] = True

    # Nombre de proyecto explícito
    name_match = re.search(
        r"(?:nombre\s+del?\s+proyecto|proyecto\s+llamado)\s*(?:es|:|=)?\s*[\"']?([^\"'\n.;]{3,80})",
        message,
        flags=re.IGNORECASE,
    )
    if name_match:
        extracted["nombre_proyecto"] = name_match.group(1).strip()

    return extracted


def _merge_params(prior: dict[str, Any] | None, extracted: dict[str, Any]) -> dict[str, Any]:
    merged = _default_params()
    if prior:
        for k, v in prior.items():
            if k in merged and v is not None:
                merged[k] = deepcopy(v)

    added = list(extracted.get("_added_measures") or [])
    removed = set(extracted.get("_removed_measures") or [])
    replace = bool(extracted.get("_replace_measures"))

    for key, val in extracted.items():
        if key.startswith("_") or key == "defaults_opt_in":
            continue
        if val is not None:
            merged[key] = val

    current_measures = list(merged.get("medidas_ids") or [])
    if replace:
        new_measures = [m for m in added if m in _VALID_MEASURE_IDS and m not in removed]
    else:
        new_measures = [m for m in current_measures if m in _VALID_MEASURE_IDS and m not in removed]
        for m in added:
            if m in _VALID_MEASURE_IDS and m not in removed and m not in new_measures:
                new_measures.append(m)
    merged["medidas_ids"] = new_measures

    if extracted.get("defaults_opt_in"):
        if merged.get("superficie_m2") is None:
            merged["superficie_m2"] = 120.0
        if merged.get("tipo_vivienda") is None:
            merged["tipo_vivienda"] = "unifamiliar"
        if merged.get("zona_climatica") is None:
            merged["zona_climatica"] = "D"
        if merged.get("regimen_territorial") is None:
            merged["regimen_territorial"] = "rural_reto_demografico"
        if not merged["medidas_ids"]:
            merged["medidas_ids"] = list(STANDARD_MEASURE_BUNDLE)

    return merged


def _apply_catastro_to_params(
    params: dict[str, Any],
    catastro_res: dict[str, Any] | None,
    *,
    explicit_surface_in_turn: bool,
) -> None:
    if not catastro_res or not catastro_res.get("encontrado"):
        return

    sup = catastro_res.get("superficie_m2")
    if isinstance(sup, (int, float)) and not isinstance(sup, bool) and 10.0 < float(sup) <= 5000.0:
        if not explicit_surface_in_turn or params.get("superficie_m2") is None:
            params["superficie_m2"] = round(float(sup), 2)

    prov = catastro_res.get("provincia")
    if isinstance(prov, str) and prov.strip():
        norm_prov = _normalize(prov)
        for place, (zona, reg) in _PROVINCE_TO_CLIMATE_AND_REGIME.items():
            if place == norm_prov or _contains_phrase(norm_prov, place):
                if params.get("zona_climatica") is None:
                    params["zona_climatica"] = zona
                if params.get("regimen_territorial") is None:
                    params["regimen_territorial"] = reg
                if params.get("ubicacion") is None:
                    params["ubicacion"] = prov.strip()
                break

    muni = catastro_res.get("municipio")
    if isinstance(muni, str) and muni.strip() and params.get("ubicacion") is None:
        params["ubicacion"] = muni.strip()

    uso = catastro_res.get("uso")
    if isinstance(uso, str) and uso.strip() and params.get("tipo_vivienda") is None:
        norm_uso = _normalize(uso)
        if "piso" in norm_uso or "colectiv" in norm_uso:
            params["tipo_vivienda"] = "piso"
        elif "unifamiliar" in norm_uso or "residencial" in norm_uso:
            # Si referencia es de 20 caracteres en edificio podría ser piso, pero residencial genérico lo dejamos si no hay ambigüedad
            if catastro_res.get("tipo", "").startswith("Parcela"):
                params["tipo_vivienda"] = "unifamiliar"


def _compute_missing_fields(params: dict[str, Any], *, for_comparison: bool = False) -> list[str]:
    missing: list[str] = []
    if params.get("superficie_m2") is None:
        missing.append("superficie_m2")
    if params.get("tipo_vivienda") is None:
        missing.append("tipo_vivienda")
    if params.get("zona_climatica") is None:
        missing.append("zona_climatica")
    if not for_comparison and not params.get("medidas_ids"):
        missing.append("medidas")
    return missing


def build_simulation_input_from_state(
    params: dict[str, Any] | None = None,
    catastro: dict[str, Any] | None = None,
) -> SimulationInput:
    """Materializa un SimulationInput determinista idéntico al motor clásico a partir del estado conversacional."""
    p = params or {}
    exact_payload = p.get("_exact_simulation_input")
    if isinstance(exact_payload, dict):
        try:
            return SimulationInput(**exact_payload)
        except Exception:
            pass
    sup_raw = p.get("superficie_m2") or (catastro or {}).get("superficie_m2") or 120.0
    superficie_m2 = min(max(float(sup_raw), 10.1), 5000.0)
    tipo_vivienda: TipoVivienda = p.get("tipo_vivienda") or "unifamiliar"
    zona_climatica: ZonaClimatica = p.get("zona_climatica") or "D"
    letra_actual: LetraCEE = p.get("letra_actual") or "F"
    regimen: RegimenTerritorial = p.get("regimen_territorial") or "rural_reto_demografico"

    partidas = build_default_partidas(superficie_m2=superficie_m2, tipo_vivienda=tipo_vivienda)
    medidas_ids = list(p.get("medidas_ids") or [])
    if medidas_ids:
        selected = set(medidas_ids)
        for item in partidas:
            item.activa = item.id in selected

    fv_kwp = p.get("fotovoltaica_kwp")
    hab_coste = p.get("habitabilidad_coste")
    for item in partidas:
        if item.id == "fotovoltaica" and fv_kwp is not None:
            item.cantidad = float(fv_kwp)
        if item.id == "habitabilidad_reforma" and hab_coste is not None:
            item.coste_unitario = float(hab_coste)

    nombre_proyecto = (
        p.get("nombre_proyecto")
        or (
            f"Rehabilitación {tipo_vivienda} en {p['ubicacion']} ({superficie_m2:.0f} m²)"
            if p.get("ubicacion")
            else f"Rehabilitación {tipo_vivienda} ({superficie_m2:.0f} m²)"
        )
    )[:140]

    return SimulationInput(
        nombre_proyecto=nombre_proyecto,
        superficie_m2=round(superficie_m2, 2),
        zona_climatica=zona_climatica,
        tipo_vivienda=tipo_vivienda,
        letra_actual=letra_actual,
        regimen_territorial=regimen,
        financiado_pct=float(p["financiado_pct"]) if p.get("financiado_pct") is not None else 0.0,
        interes_prestamo_pct=float(p["interes_prestamo_pct"]) if p.get("interes_prestamo_pct") is not None else 4.2,
        plazo_prestamo_anos=int(p["plazo_prestamo_anos"]) if p.get("plazo_prestamo_anos") is not None else 10,
        aplicar_irpf=bool(p["aplicar_irpf"]) if p.get("aplicar_irpf") is not None else True,
        aplicar_caes=bool(p["aplicar_caes"]) if p.get("aplicar_caes") is not None else True,
        subvencion_personalizada_pct=p.get("subvencion_personalizada_pct"),
        tope_personalizado_eur=p.get("tope_personalizado_eur"),
        referencia_catastral=p.get("referencia_catastral"),
        partidas=partidas,
    )


def _to_preliminary_estimate(res: SimulationResult) -> PreliminaryEstimate:
    return PreliminaryEstimate(
        inversion_total=res.inversion_total,
        ayudas_y_fiscales_total=res.ayudas_y_fiscales_total,
        inversion_neta_propietario=res.inversion_neta_propietario,
        cobertura_ayudas_pct=res.cobertura_ayudas_pct,
        ahorro_epnr_pct=res.ahorro_epnr_pct,
        ahorro_demanda_pct=res.ahorro_demanda_pct,
        letra_actual=res.letra_actual,
        letra_estimada=res.letra_estimada,
        ahorro_anual_ano1=res.ahorro_anual_ano1,
        payback_simple_con_ayudas=res.payback_simple_con_ayudas,
    )


def _build_scenario_comparison_dict(opt: OptimizeResponse) -> dict[str, Any]:
    opt_dict = opt.model_dump()
    by_id = {esc["id"]: esc for esc in opt_dict["escenarios"]}
    opt_dict["mejor_payback"] = (
        by_id.get(opt_dict["optimo_payback_id"]) if opt_dict.get("optimo_payback_id") else None
    )
    opt_dict["mejor_van"] = (
        by_id.get(opt_dict["optimo_van_id"]) if opt_dict.get("optimo_van_id") else None
    )
    opt_dict["mayor_cobertura"] = (
        by_id.get(opt_dict["optimo_cobertura_id"]) if opt_dict.get("optimo_cobertura_id") else None
    )
    opt_dict["escenarios_resumen"] = [
        {
            "id": esc["id"],
            "nombre": esc["nombre"],
            "etiqueta_optimo": esc.get("etiqueta_optimo"),
            "inversion_total": esc["inversion_total"],
            "subvenciones_total": esc["subvenciones_total"],
            "inversion_neta": esc["inversion_neta"],
            "ahorro_epnr_pct": esc["ahorro_epnr_pct"],
            "letra_estimada": esc["letra_estimada"],
            "payback_simple_con_ayudas": esc["payback_simple_con_ayudas"],
            "van_con_ayudas": esc["van_con_ayudas"],
            "cobertura_ayudas_pct": esc["cobertura_ayudas_pct"],
        }
        for esc in opt_dict["escenarios"]
    ]
    return opt_dict


def _is_greeting_or_help(norm_text: str, extracted: dict[str, Any]) -> bool:
    meaningful_keys = [k for k in extracted.keys() if not k.startswith("_") and k != "defaults_opt_in"]
    if meaningful_keys or extracted.get("_added_measures") or extracted.get("_removed_measures"):
        return False

    unambiguous_help_cues = (
        "que puedes hacer",
        "como funciona",
        "menu",
    )
    if any(_contains_phrase(norm_text, cue) for cue in unambiguous_help_cues):
        return True

    domain_intent_re = re.compile(
        r"\b(?:"
        r"rehabilit\w*|reform\w*|subvencion\w*|ayudas|calcul\w*|simul(?:a|e|o)\w*"
        r"|estim(?:a|e|o)\w*|presupuest\w*|piso\w*|casas?|viviend\w*|edifici\w*|inmueble\w*|chalet\w*"
        r"|sate|aerotermi\w*|ventan\w*|cubiert\w*|fotovoltaic\w*|plac(?:a|as)|aisl\w*|calder\w*"
        r"|catastr\w*|m2|metros|zona\w*|letra\w*|cee|epnr|irpf|caes?"
        r"|compar\w*|escenari\w*|ahorr\w*|obra\w*"
        r")\b"
    )
    soft_help_cues = (
        "ayuda",
        "ayudame",
        "empezar",
    )
    if any(_contains_phrase(norm_text, cue) for cue in soft_help_cues):
        if not domain_intent_re.search(norm_text):
            return True

    greeting_cues = (
        "hola",
        "buenos dias",
        "buenas tardes",
        "buenas noches",
        "buenas",
    )
    if not any(_contains_phrase(norm_text, cue) for cue in greeting_cues):
        return False

    courtesy_tokens = {
        "hola",
        "buenos",
        "buenas",
        "dias",
        "tardes",
        "noches",
        "saludos",
        "hey",
        "que",
        "tal",
        "como",
        "estas",
        "por",
        "favor",
        "gracias",
    }
    words = re.findall(r"[a-z0-9]+", norm_text)
    remaining = [w for w in words if w not in courtesy_tokens]
    return len(remaining) == 0


def _is_comparison_query(norm_text: str) -> bool:
    cues = (
        "comparar",
        "compara",
        "comparativa",
        "escenario",
        "escenarios",
        "optimizar",
        "optimiza",
        "optimizacion",
        "mejor opcion",
        "mejor paquete",
        "que conviene",
        "que me conviene",
        "rentabilidad",
        "alternativas",
        "payback",
        "van",
    )
    return any(_contains_phrase(norm_text, cue) for cue in cues)


def _is_catalog_qa(
    norm_text: str,
    extracted: dict[str, Any],
    collected: dict[str, Any] | None = None,
    prior_params: dict[str, Any] | None = None,
) -> bool:
    # 1. Explicit simulation / what-if / modification cues always override catalog Q&A
    modification_cues = (
        "anado",
        "anade",
        "anadir",
        "pon",
        "ponme",
        "incluyo",
        "quito",
        "quita",
        "quitar",
        "elimino",
        "elimina",
        "eliminar",
        "descarto",
        "descarta",
        "descartar",
        "excluyo",
        "excluye",
        "excluir",
        "suprimo",
        "suprime",
        "suprimir",
        "retiro",
        "retira",
        "retirar",
        "cambio",
        "cambia",
        "sustituyo",
        "sustituir",
        "reemplazo",
        "reemplazar",
        "y si",
        "que pasa si",
        "cuanto baja",
        "cuanto sube",
        "cuanto ahorro",
        "cuanto ahorraria",
        "como queda",
        "como quedaria",
        "si pongo",
        "si quito",
        "si anado",
        "si cambio",
        "en mi caso",
        "para mi caso",
    )
    if any(_contains_phrase(norm_text, cue) for cue in modification_cues):
        return False

    state_view = collected if collected is not None else extracted
    has_project_payload = bool(
        state_view.get("superficie_m2")
        or state_view.get("referencia_catastral")
        or state_view.get("navarra_parcela")
    )
    calc_verbs = (
        "calcula",
        "simula",
        "estima",
        "tengo un",
        "tengo una",
        "mi vivienda",
        "mi piso",
        "mi casa",
        "para mi vivienda",
        "para mi piso",
        "para mi casa",
    )
    if has_project_payload and any(_contains_phrase(norm_text, v) for v in calc_verbs):
        return False

    if extracted.get("_removed_measures"):
        return False

    qa_cues = (
        "requisitos",
        "requisito",
        "catalogo",
        "que medidas",
        "que partidas",
        "regimenes",
        "que regimen",
        "que regimenes",
        "cual regimen",
        "tramos",
        "umbrales",
        "umbral",
        "deduccion",
        "ibi",
        "icio",
        "documentacion",
        "tramites",
        "checklist",
        "coste unitario",
        "cuanto cuesta",
        "zonas climaticas",
        "que ayudas",
        "como funcionan",
        "explicame",
    )
    definitional_cues = (
        "como funciona",
        "como funcionan",
        "explica",
        "explicame",
        "que es",
        "que son",
        "cual es",
        "cuales son",
        "informacion sobre",
    )
    has_question_mark = "?" in norm_text
    has_definitional_cue = any(_contains_phrase(norm_text, cue) for cue in definitional_cues)
    has_qa_framing = (
        has_question_mark
        or has_definitional_cue
        or any(_contains_phrase(norm_text, cue) for cue in qa_cues)
    )

    matched_qa = any(_contains_phrase(norm_text, cue) for cue in qa_cues)
    if not matched_qa:
        # Evitar que palabras clave de configuración de parámetros ("régimen ...", "sin IRPF", "con CAEs")
        # secuestren turnos de simulación/rellenado de datos si no hay encuadre explícito de pregunta.
        if _contains_phrase(norm_text, "regimen") and (
            extracted.get("regimen_territorial") is None or has_qa_framing
        ):
            matched_qa = True
        elif _contains_phrase(norm_text, "irpf") and (
            extracted.get("aplicar_irpf") is None or has_qa_framing
        ):
            matched_qa = True
        elif (
            _contains_phrase(norm_text, "cae") or _contains_phrase(norm_text, "caes")
        ) and (extracted.get("aplicar_caes") is None or has_qa_framing):
            matched_qa = True
        elif has_definitional_cue and (
            extracted.get("_added_measures")
            or any(
                _contains_phrase(norm_text, kw)
                for keywords in _MEASURE_KEYWORDS.values()
                for kw in keywords
            )
        ):
            matched_qa = True

    if not matched_qa:
        return False

    has_turn_dwelling_slots = any(
        extracted.get(k) is not None
        for k in (
            "superficie_m2",
            "referencia_catastral",
            "navarra_parcela",
            "tipo_vivienda",
            "zona_climatica",
            "letra_actual",
            "financiado_pct",
            "plazo_prestamo_anos",
            "aplicar_irpf",
            "aplicar_caes",
        )
    )
    strong_catalog_cues = (
        "cuanto cuesta",
        "coste unitario",
        "catalogo",
        "que medidas",
        "que partidas",
        "requisitos",
        "deduccion",
        "tramos",
        "umbrales",
        "documentacion",
        "tramites",
        "checklist",
    )
    if (
        has_turn_dwelling_slots
        and not has_definitional_cue
        and not any(_contains_phrase(norm_text, cue) for cue in strong_catalog_cues)
    ):
        return False

    prior_view = prior_params or {}
    has_prior_dwelling_context = bool(
        prior_view.get("superficie_m2")
        or prior_view.get("referencia_catastral")
        or prior_view.get("navarra_parcela")
        or prior_view.get("tipo_vivienda")
        or prior_view.get("zona_climatica")
        or prior_view.get("letra_actual")
        or prior_view.get("medidas_ids")
    )
    regime_qa_only_cues = (
        *strong_catalog_cues,
        "que ayudas",
        "que regimen",
        "que regimenes",
        "cual regimen",
        "regimenes",
        "ibi",
        "icio",
        "zonas climaticas",
    )
    if (
        extracted.get("regimen_territorial") is not None
        and has_prior_dwelling_context
        and not has_definitional_cue
        and not any(_contains_phrase(norm_text, cue) for cue in regime_qa_only_cues)
    ):
        return False

    has_accumulated_slots = bool(
        has_project_payload
        or state_view.get("tipo_vivienda")
        or state_view.get("zona_climatica")
        or state_view.get("letra_actual")
        or state_view.get("medidas_ids")
    )
    has_turn_slots = bool(
        extracted.get("_added_measures")
        or has_turn_dwelling_slots
        or extracted.get("regimen_territorial") is not None
    )

    if extracted.get("_added_measures") and not (
        has_definitional_cue
        or any(
            _contains_phrase(norm_text, cue)
            for cue in ("cuanto cuesta", "coste unitario", "catalogo", "que medidas", "que partidas")
        )
    ):
        if state_view.get("superficie_m2") or has_turn_dwelling_slots:
            return False

    if has_turn_slots and has_accumulated_slots and not has_qa_framing:
        return False
    return True


def _answer_catalog_qa(norm_text: str) -> str:
    sections: list[str] = []

    if any(_contains_phrase(norm_text, kw) for kw in ("regimen", "regimenes", "tramos", "porcentaje", "que ayudas", "requisitos")):
        lines = ["**Regímenes territoriales y tramos por ahorro de EPNR (mínimo 30%):**"]
        for reg_id in ("espana_general", "rural_reto_demografico", "navarra_foral"):
            reg = REGIMENES_TERRITORIALES[reg_id]
            tramos_txt = ", ".join(
                f"≥{int(t['min_ahorro_pct'])}% EPNR → {int(t['porcentaje']*100)}% (tope {t['tope_eur']:,.0f}€)"
                for t in sorted(reg["tramos_epnr"], key=lambda x: x["min_ahorro_pct"])
            )
            lines.append(
                f"- **{reg['nombre']}**: {tramos_txt}; bono FV {reg['bono_fv_por_kwp']:.0f}€/kWp "
                f"(tope {reg['bono_fv_tope']:,.0f}€) y CAE {reg['cae_eur_kwh']:.2f}€/kWh·año."
            )
        sections.append("\n".join(lines))

    if any(_contains_phrase(norm_text, kw) for kw in ("irpf", "deduccion", "fiscal", "ibi", "icio")):
        sections.append(
            "**Fiscalidad (IRPF, IBI e ICIO):**\n"
            "- **Deducción estatal IRPF** (aplicada sobre la inversión elegible *neta de subvenciones públicas*): "
            "20% (base máx. 5.000€) si reduces ≥7% la demanda; 40% (base máx. 7.500€) si reduces ≥30% la EPNR; "
            "y **60% (base máx. 15.000€, hasta 9.000€)** si reduces ≥30% la EPNR y alcanzas letra A o B (o ≥55% EPNR).\n"
            "- **Bonificaciones municipales**: ICIO bonificable habitualmente al 50–95% e IBI hasta el 50% durante 3 años (según ordenanza municipal)."
        )

    if any(_contains_phrase(norm_text, kw) for kw in ("cae", "caes")):
        sections.append(
            "**CAEs (Certificados de Ahorro Energético):**\n"
            "- Monetizan el ahorro energético anual logrado tras la obra (0,10–0,12€/kWh según régimen), "
            "siempre que se firme el convenio de cesión antes de contratar/ejecutar y respetando el tope conjunto del 90% de ayudas directas sobre la inversión elegible."
        )

    has_measure_mention = any(
        _contains_phrase(norm_text, kw)
        for keywords in _MEASURE_KEYWORDS.values()
        for kw in keywords
    )
    has_measure_qa_cue = any(
        _contains_phrase(norm_text, cue)
        for cue in ("que es", "que son", "como funciona", "como funcionan", "explica", "explicame", "informacion sobre")
    )
    if any(
        _contains_phrase(norm_text, kw)
        for kw in ("catalogo", "que medidas", "que partidas", "coste unitario", "cuanto cuesta")
    ) or (has_measure_mention and has_measure_qa_cue):
        partidas = build_default_partidas(120.0, "unifamiliar")
        lines = ["**Catálogo de partidas estándar (referencia vivienda 120 m²):**"]
        for p in partidas:
            eleg = "subvencionable" if p.elegible_subvencion else "no subvencionable"
            lines.append(
                f"- **{p.nombre}** (`{p.id}`): {p.coste_unitario:,.0f}€/{p.unidad}, "
                f"ahorro EPNR ~{int(p.ahorro_epnr_pct*100)}%, {eleg}."
            )
        sections.append("\n".join(lines))

    if any(_contains_phrase(norm_text, kw) for kw in ("documentacion", "tramites", "checklist")):
        checklist = _construir_checklist(
            SimulationInput(),
            tiene_fv=True,
            tiene_subvencion=True,
            tiene_irpf=True,
        )
        lines = ["**Checklist clave de trámites y requisitos:**"]
        for item in checklist[:6]:
            lines.append(f"- **[{item.fase}] {item.hito}** ({item.criticidad}): {item.detalle}")
        sections.append("\n".join(lines))

    if any(_contains_phrase(norm_text, kw) for kw in ("zona", "zonas climaticas", "letras", "umbral", "umbrales")):
        zonas_txt = "; ".join(f"{z['nombre']} (factor {z['factor']})" for z in ZONAS_CLIMATICAS_INFO)
        umbrales_txt = ", ".join(f"{letra} ≤{int(u)}" for letra, u in UMBRALES_LETRA_EPNR if u < 9000)
        sections.append(
            f"**Zonas climáticas CTE y umbrales CEE (kWh/m²·año EPNR):**\n"
            f"- Zonas: {zonas_txt}.\n"
            f"- Umbrales letra CEE: {umbrales_txt}."
        )

    if not sections:
        return _answer_catalog_qa("regimenes irpf catalogo tramites")

    sections.append(
        "Si quieres que calcule las ayudas exactas para tu vivienda, dime **superficie (m²)**, "
        "**tipo de vivienda** (piso/unifamiliar), **provincia o zona climática** y **medidas** (o aporta tu referencia catastral)."
    )
    return "\n\n".join(sections)


def _format_missing_question(params: dict[str, Any], missing: list[str], *, for_comparison: bool = False) -> str:
    ack_parts: list[str] = []
    if params.get("superficie_m2"):
        ack_parts.append(f"{params['superficie_m2']:.0f} m²")
    if params.get("tipo_vivienda"):
        ack_parts.append(params["tipo_vivienda"])
    if params.get("ubicacion"):
        ack_parts.append(f"en {params['ubicacion']} (Zona {params.get('zona_climatica', 'D')})")
    elif params.get("zona_climatica"):
        ack_parts.append(f"Zona climática {params['zona_climatica']}")
    if params.get("medidas_ids"):
        ack_parts.append(", ".join(_MEASURE_LABELS.get(m, m) for m in params["medidas_ids"]))

    field_prompts = {
        "superficie_m2": "la **superficie aproximada en m²** (o tu referencia catastral)",
        "tipo_vivienda": "el **tipo de vivienda** (casa unifamiliar o piso)",
        "zona_climatica": "la **provincia o zona climática CTE** (A–E)",
        "medidas": "las **medidas de mejora** que te interesan (por ejemplo: SATE/fachada, cubierta, ventanas, aerotermia, fotovoltaica o «valores por defecto»)",
    }
    needed_txt = ", ".join(field_prompts[f] for f in missing if f in field_prompts)

    intro = f"He registrado: {'; '.join(ack_parts)}. " if ack_parts else ""
    goal = "comparar los distintos escenarios de rehabilitación" if for_comparison else "calcular tu estimación preliminar de ayudas"
    return f"{intro}Para {goal}, necesito que me indiques {needed_txt}."


def _format_estimate_reply(params: dict[str, Any], sim_input: SimulationInput, est: PreliminaryEstimate) -> str:
    reg_nombre = REGIMENES_TERRITORIALES[sim_input.regimen_territorial]["nombre"]
    payback_txt = (
        f"{est.payback_simple_con_ayudas:.1f} años"
        if est.payback_simple_con_ayudas is not None
        else f">{sim_input.horizonte_anos} años"
    )
    activas = [p.nombre for p in sim_input.partidas if p.activa]
    return (
        f"Estimación preliminar para tu vivienda **{sim_input.tipo_vivienda}** de **{sim_input.superficie_m2:.0f} m²** "
        f"(Zona **{sim_input.zona_climatica}**, régimen **{reg_nombre}**):\n"
        f"- **Medidas incluidas**: {', '.join(activas)}.\n"
        f"- **Inversión total estimada** (con ICIO neto): **{est.inversion_total:,.2f} €**.\n"
        f"- **Subvenciones y deducciones fiscales totales**: **{est.ayudas_y_fiscales_total:,.2f} €** "
        f"(**{est.cobertura_ayudas_pct:.1f}%** de cobertura).\n"
        f"- **Inversión neta para el propietario**: **{est.inversion_neta_propietario:,.2f} €**.\n"
        f"- **Ahorro energético**: **{est.ahorro_epnr_pct:.1f}% EPNR** / **{est.ahorro_demanda_pct:.1f}% demanda** "
        f"(salto de letra **{est.letra_actual} → {est.letra_estimada}**).\n"
        f"- **Ahorro anual estimado (Año 1)**: **{est.ahorro_anual_ano1:,.2f} €/año** · **Retorno simple**: {payback_txt}.\n\n"
        "Puedes pedirme **comparar escenarios** para ver el paquete más rentable, o **desbloquear el informe completo** "
        "(flujo de caja a 25 años, desglose por partida, liquidez puente y checklist de trámites)."
    )


def _format_comparison_reply(sim_input: SimulationInput, comp: dict[str, Any]) -> str:
    lines = [
        f"Comparativa de 6 escenarios para **{sim_input.superficie_m2:.0f} m²** ({sim_input.tipo_vivienda}, Zona {sim_input.zona_climatica}):"
    ]
    for esc in comp["escenarios"]:
        pb = f"{esc['payback_simple_con_ayudas']:.1f} años" if esc["payback_simple_con_ayudas"] is not None else "N/D"
        tag = f" [{esc['etiqueta_optimo']}]" if esc.get("etiqueta_optimo") else ""
        lines.append(
            f"- **{esc['nombre']}**{tag}: inversión {esc['inversion_total']:,.0f}€ · ayudas {esc['subvenciones_total']:,.0f}€ "
            f"({esc['cobertura_ayudas_pct']:.1f}%) · neta {esc['inversion_neta']:,.0f}€ · letra {esc['letra_estimada']} · "
            f"payback {pb} · VAN {esc['van_con_ayudas']:,.0f}€."
        )

    best_pb = comp.get("mejor_payback")
    best_van = comp.get("mejor_van")
    best_cob = comp.get("mayor_cobertura")
    recs: list[str] = []
    if best_pb:
        recs.append(f"menor retorno: **{best_pb['nombre']}** ({best_pb['payback_simple_con_ayudas']} años)")
    if best_van:
        recs.append(f"mayor VAN: **{best_van['nombre']}** ({best_van['van_con_ayudas']:,.0f}€)")
    if best_cob:
        recs.append(f"máxima cobertura: **{best_cob['nombre']}** ({best_cob['cobertura_ayudas_pct']:.1f}%)")
    if recs:
        lines.append("Recomendaciones óptimas: " + " | ".join(recs) + ".")
    return "\n".join(lines)


def _enrich_reply_with_llm(
    deterministic_reply: str,
    *,
    message: str,
    intent: AssistantIntent,
    estimate: PreliminaryEstimate | None,
    llm_fetcher: Any = None,
    settings: Any = None,
) -> str:
    api_key = (
        getattr(settings, "groq_api_key", "")
        or getattr(settings, "llm_api_key", "")
        or os.getenv("GROQ_API_KEY", "")
        or os.getenv("LLM_API_KEY", "")
    ).strip()
    if not api_key:
        return deterministic_reply

    base_url = (
        getattr(settings, "llm_base_url", "")
        or os.getenv("LLM_BASE_URL", "")
        or "https://api.groq.com/openai/v1"
    ).strip().rstrip("/")
    model = (
        getattr(settings, "llm_model", "")
        or os.getenv("LLM_MODEL", "")
        or "llama-3.3-70b-versatile"
    ).strip()

    endpoint = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    est_hint = estimate.model_dump_json() if estimate else "N/A"
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Eres un asesor técnico de rehabilitación energética en España (CPS Proyectos). "
                    "Reformula en español claro y cercano la respuesta base sin modificar NI INVENTAR ninguna cifra, "
                    "porcentaje, importe en euros, referencia catastral ni letra energética."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Intención: {intent}\nPregunta del usuario: {message}\n"
                    f"Datos exactos: {est_hint}\n\nRespuesta base determinista:\n{deterministic_reply}"
                ),
            },
        ],
        "temperature": 0.2,
        "max_tokens": 550,
    }

    try:
        if llm_fetcher is not None:
            if isinstance(llm_fetcher, httpx.Client):
                resp = llm_fetcher.post(endpoint, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
            elif isinstance(llm_fetcher, httpx.BaseTransport):
                with httpx.Client(transport=llm_fetcher, timeout=10.0) as client:
                    resp = client.post(endpoint, headers=headers, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
            elif callable(llm_fetcher):
                raw = llm_fetcher(endpoint, headers=headers, json=payload)
                if isinstance(raw, str):
                    return raw.strip() or deterministic_reply
                if hasattr(raw, "raise_for_status"):
                    raw.raise_for_status()
                data = raw.json() if hasattr(raw, "json") else raw
            else:
                return deterministic_reply
        else:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(endpoint, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()

        content = (
            data.get("choices", [{}])[0].get("message", {}).get("content", "")
            if isinstance(data, dict)
            else ""
        )
        cleaned = content.strip() if isinstance(content, str) else ""
        return cleaned or deterministic_reply
    except Exception:
        return deterministic_reply


def process_assistant_turn(
    message: str,
    state: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
    *,
    usar_ia: bool = False,
    catastro_fetcher: Any = None,
    llm_fetcher: Any = None,
    settings: Any = None,
) -> AssistantTurnResult:
    """Procesa un turno conversacional de forma pura y determinista apoyado en el motor del simulador."""
    _ = history  # reservado para contexto futuro; estado principal reside en state["params"]
    prior_state = state or {}
    prior_params = prior_state.get("params") if isinstance(prior_state.get("params"), dict) else {}
    prior_catastro = prior_state.get("catastro") if isinstance(prior_state.get("catastro"), dict) else None

    norm = _normalize(message)
    extracted = _extract_slots(message, prior_params)
    collected = _merge_params(prior_params, extracted)

    # 1. Consulta catastral automática si en este turno se aportó referencia o parcela Navarra
    catastro_result: dict[str, Any] | None = prior_catastro
    catastro_invoked = False
    if extracted.get("referencia_catastral"):
        catastro_invoked = True
        catastro_result = consultar_referencia_catastral(
            extracted["referencia_catastral"],
            fetcher=catastro_fetcher,
        )
        _apply_catastro_to_params(
            collected,
            catastro_result,
            explicit_surface_in_turn=extracted.get("superficie_m2") is not None,
        )
    elif extracted.get("navarra_parcela"):
        catastro_invoked = True
        np_data = extracted["navarra_parcela"]
        catastro_result = consultar_superficie_navarra(
            np_data["cod_muni"],
            np_data["poligono"],
            np_data["parcela"],
            fetcher=catastro_fetcher,
        )
        catastro_result["parcela_navarra"] = np_data
        _apply_catastro_to_params(
            collected,
            catastro_result,
            explicit_surface_in_turn=extracted.get("superficie_m2") is not None,
        )

    # 2. Clasificación de intención y ejecución sobre engine / optimizer / catalog
    explicit_compare = _is_comparison_query(norm)
    has_turn_dwelling_slots = any(
        extracted.get(k) is not None
        for k in (
            "superficie_m2",
            "referencia_catastral",
            "navarra_parcela",
            "tipo_vivienda",
            "zona_climatica",
            "letra_actual",
            "financiado_pct",
            "plazo_prestamo_anos",
            "aplicar_irpf",
            "aplicar_caes",
        )
    )
    want_compare = explicit_compare or collected.get("pending_action") == "comparar_escenarios"

    if (
        not catastro_invoked
        and not explicit_compare
        and (not want_compare or not has_turn_dwelling_slots)
        and _is_catalog_qa(norm, extracted, collected=collected, prior_params=prior_params)
    ):
        clean_params = _merge_params(prior_params, {})
        clean_params["last_missing_fields"] = []
        reply = _answer_catalog_qa(norm)
        if usar_ia:
            reply = _enrich_reply_with_llm(
                reply,
                message=message,
                intent="consulta_catalogo",
                estimate=None,
                llm_fetcher=llm_fetcher,
                settings=settings,
            )
        return AssistantTurnResult(
            reply=reply,
            intent="consulta_catalogo",
            needs_more_info=False,
            missing_fields=[],
            collected_params=clean_params,
            catastro_result=catastro_result,
        )

    if not catastro_invoked and _is_greeting_or_help(norm, extracted):
        collected["last_missing_fields"] = []
        reply = (
            "¡Hola! Soy el asistente de **CPS Proyectos** para rehabilitación energética de viviendas. "
            "Puedo ayudarte a:\n"
            "1. **Calcular tu estimación preliminar gratuita** de subvenciones, IRPF, CAEs y ahorro energético.\n"
            "2. **Comparar 6 escenarios de rehabilitación** para encontrar el mejor payback y VAN.\n"
            "3. **Consultar el Catastro** a partir de tu referencia catastral (14 o 20 caracteres) o parcela de Navarra.\n"
            "4. **Resolver dudas** sobre requisitos, tramos (30/45/60% EPNR), regímenes territoriales o catálogo de medidas.\n\n"
            "Para empezar, dime los **m²**, el **tipo de vivienda** (piso o unifamiliar), la **provincia** y qué **medidas** valoras."
        )
        if usar_ia:
            reply = _enrich_reply_with_llm(
                reply, message=message, intent="ayuda", estimate=None, llm_fetcher=llm_fetcher, settings=settings
            )
        return AssistantTurnResult(
            reply=reply,
            intent="ayuda",
            needs_more_info=False,
            missing_fields=[],
            collected_params=collected,
            catastro_result=catastro_result,
        )

    auto_recompare = (
        not catastro_invoked
        and prior_state.get("last_optimize") is not None
        and not collected.get("medidas_ids")
        and not extracted.get("_removed_measures")
        and not _compute_missing_fields(collected, for_comparison=True)
    )

    if want_compare or auto_recompare:
        missing_comp = _compute_missing_fields(collected, for_comparison=True)
        if missing_comp:
            collected["pending_action"] = "comparar_escenarios"
            collected["last_missing_fields"] = missing_comp
            reply = _format_missing_question(collected, missing_comp, for_comparison=True)
            if catastro_invoked and catastro_result:
                reply = f"{catastro_result.get('mensaje', '')}\n\n{reply}".strip()
            return AssistantTurnResult(
                reply=reply,
                intent="consulta_datos",
                needs_more_info=True,
                missing_fields=missing_comp,
                collected_params=collected,
                catastro_result=catastro_result,
            )

        collected["pending_action"] = None
        collected["last_missing_fields"] = []
        sim_input = build_simulation_input_from_state(collected, catastro_result)
        sim_result = run_simulation(sim_input)
        estimate = _to_preliminary_estimate(sim_result)
        opt_response = optimize_scenarios(sim_input)
        comp_dict = _build_scenario_comparison_dict(opt_response)
        reply = _format_comparison_reply(sim_input, comp_dict)
        if catastro_invoked and catastro_result:
            reply = f"{catastro_result.get('mensaje', '')}\n\n{reply}".strip()
        if usar_ia:
            reply = _enrich_reply_with_llm(
                reply,
                message=message,
                intent="comparar_escenarios",
                estimate=estimate,
                llm_fetcher=llm_fetcher,
                settings=settings,
            )
        return AssistantTurnResult(
            reply=reply,
            intent="comparar_escenarios",
            needs_more_info=False,
            missing_fields=[],
            collected_params=collected,
            catastro_result=catastro_result,
            preliminary_estimate=estimate,
            scenario_comparison=comp_dict,
            simulation_input=sim_input,
            simulation_result=sim_result,
            report_ready=True,
        )

    missing_est = _compute_missing_fields(collected, for_comparison=False)

    if catastro_invoked:
        cat_msg = (catastro_result or {}).get("mensaje", "")
        wants_estimate = any(
            _contains_phrase(norm, kw)
            for kw in ("ayuda", "ayudas", "subvencion", "subvenciones", "calcula", "simula", "estima", "presupuesto", "rehabilitar")
        ) or bool(collected.get("medidas_ids"))

        if not missing_est and wants_estimate:
            collected["last_missing_fields"] = []
            sim_input = build_simulation_input_from_state(collected, catastro_result)
            sim_result = run_simulation(sim_input)
            estimate = _to_preliminary_estimate(sim_result)
            reply = f"{cat_msg}\n\n{_format_estimate_reply(collected, sim_input, estimate)}".strip()
            if usar_ia:
                reply = _enrich_reply_with_llm(
                    reply,
                    message=message,
                    intent="estimacion_preliminar",
                    estimate=estimate,
                    llm_fetcher=llm_fetcher,
                    settings=settings,
                )
            return AssistantTurnResult(
                reply=reply,
                intent="estimacion_preliminar",
                needs_more_info=False,
                missing_fields=[],
                collected_params=collected,
                catastro_result=catastro_result,
                preliminary_estimate=estimate,
                simulation_input=sim_input,
                simulation_result=sim_result,
                report_ready=True,
            )

        collected["last_missing_fields"] = missing_est
        if missing_est:
            ask = _format_missing_question(collected, missing_est, for_comparison=False)
            reply = f"{cat_msg}\n\n{ask}".strip()
        else:
            reply = cat_msg
        if usar_ia:
            reply = _enrich_reply_with_llm(
                reply,
                message=message,
                intent="consulta_catastro",
                estimate=None,
                llm_fetcher=llm_fetcher,
                settings=settings,
            )
        return AssistantTurnResult(
            reply=reply,
            intent="consulta_catastro",
            needs_more_info=bool(missing_est),
            missing_fields=missing_est,
            collected_params=collected,
            catastro_result=catastro_result,
        )

    if missing_est:
        collected["last_missing_fields"] = missing_est
        reply = _format_missing_question(collected, missing_est, for_comparison=False)
        if usar_ia:
            reply = _enrich_reply_with_llm(
                reply,
                message=message,
                intent="consulta_datos",
                estimate=None,
                llm_fetcher=llm_fetcher,
                settings=settings,
            )
        return AssistantTurnResult(
            reply=reply,
            intent="consulta_datos",
            needs_more_info=True,
            missing_fields=missing_est,
            collected_params=collected,
            catastro_result=catastro_result,
        )

    collected["last_missing_fields"] = []
    sim_input = build_simulation_input_from_state(collected, catastro_result)
    sim_result = run_simulation(sim_input)
    estimate = _to_preliminary_estimate(sim_result)
    reply = _format_estimate_reply(collected, sim_input, estimate)
    if usar_ia:
        reply = _enrich_reply_with_llm(
            reply,
            message=message,
            intent="estimacion_preliminar",
            estimate=estimate,
            llm_fetcher=llm_fetcher,
            settings=settings,
        )
    return AssistantTurnResult(
        reply=reply,
        intent="estimacion_preliminar",
        needs_more_info=False,
        missing_fields=[],
        collected_params=collected,
        catastro_result=catastro_result,
        preliminary_estimate=estimate,
        simulation_input=sim_input,
        simulation_result=sim_result,
        report_ready=True,
    )


def build_full_report_payload(
    session_id: str,
    params: dict[str, Any] | None,
    catastro: dict[str, Any] | None = None,
    *,
    usar_ia: bool = False,
    llm_fetcher: Any = None,
    settings: Any = None,
) -> dict[str, Any]:
    """Ensambla el informe completo desbloqueado (input, simulación, optimización, informe y catastro)."""
    sim_input = build_simulation_input_from_state(params, catastro)
    simulation = run_simulation(sim_input)
    optimization = optimize_scenarios(sim_input)
    report: ReportOutput = generate_report(sim_input, usar_ia=usar_ia and llm_fetcher is None)

    if usar_ia and report.narrativa_ia is None and llm_fetcher is not None:
        enriched = _enrich_reply_with_llm(
            report.resumen_ejecutivo,
            message="Redacta una recomendación ejecutiva breve para este proyecto.",
            intent="estimacion_preliminar",
            estimate=_to_preliminary_estimate(simulation),
            llm_fetcher=llm_fetcher,
            settings=settings,
        )
        if enriched and enriched != report.resumen_ejecutivo:
            report = report.model_copy(update={"narrativa_ia": enriched, "origen_narrativa": "groq"})

    return {
        "session_id": session_id,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "input": sim_input,
        "simulation": simulation,
        "optimization": optimization,
        "report": report,
        "catastro": catastro,
    }


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def render_full_report_html(report_payload: dict[str, Any]) -> str:
    """Renderiza el informe completo en HTML5 autónomo e imprimible con escape estricto anti-XSS."""
    sim_input_raw = report_payload["input"]
    sim_raw = report_payload["simulation"]
    opt_raw = report_payload["optimization"]
    rep_raw = report_payload["report"]
    catastro = report_payload.get("catastro")

    sim_input = sim_input_raw.model_dump() if hasattr(sim_input_raw, "model_dump") else dict(sim_input_raw)
    sim = sim_raw.model_dump() if hasattr(sim_raw, "model_dump") else dict(sim_raw)
    opt = opt_raw.model_dump() if hasattr(opt_raw, "model_dump") else dict(opt_raw)
    rep = rep_raw.model_dump() if hasattr(rep_raw, "model_dump") else dict(rep_raw)

    input_partidas_map = {
        str(ip.get("id")): ip
        for ip in (sim_input.get("partidas") or [])
        if isinstance(ip, dict) and ip.get("id")
    }

    partidas_rows = "".join(
        f"<tr>"
        f"<td><strong>{_e(p['nombre'])}</strong></td>"
        f"<td>{_e(p['categoria'])}</td>"
        f"<td>{'Elegible' if p['elegible_subvencion'] else 'Habitabilidad'}</td>"
        f"<td class='num'>{(input_partidas_map.get(str(p.get('id'))) or {}).get('cantidad', 0):,.1f} "
        f"{_e((input_partidas_map.get(str(p.get('id'))) or {}).get('unidad', ''))}</td>"
        f"<td class='num'>{(input_partidas_map.get(str(p.get('id'))) or {}).get('coste_unitario', 0):,.2f} €</td>"
        f"<td class='num'><strong>{p['subtotal']:,.2f} €</strong></td>"
        f"<td class='num'>{p['peso_pct']:.1f}%</td>"
        f"</tr>"
        for p in sim.get("desglose_partidas", [])
        if p.get("activa")
    ) or "<tr><td colspan='7'>Sin partidas activas seleccionadas.</td></tr>"

    ayudas_rows = "".join(
        f"<tr>"
        f"<td><strong>{_e(a['nombre'])}</strong></td>"
        f"<td>{_e(a['concepto'])}</td>"
        f"<td>{_e(a.get('tramite', '—'))}</td>"
        f"<td>{_e(a['plazo_orientativo'])}</td>"
        f"<td class='num'><strong>{a['monto']:,.2f} €</strong></td>"
        f"</tr>"
        for a in sim.get("desglose_ayudas", [])
    ) or "<tr><td colspan='5'>No hay subvenciones ni incentivos fiscales activos para esta configuración.</td></tr>"

    esc_rows_list: list[str] = []
    for esc_item in opt.get("escenarios", []):
        pb_val = esc_item.get("payback_simple_con_ayudas")
        pb_cell = f"{pb_val:.1f} a" if pb_val is not None else "N/D"
        tag_html = f" <span class='tag-opt'>{_e(esc_item['etiqueta_optimo'])}</span>" if esc_item.get("etiqueta_optimo") else ""
        esc_rows_list.append(
            f"<tr><td><strong>{_e(esc_item['nombre'])}</strong>{tag_html}</td>"
            f"<td class='num'>{esc_item['inversion_total']:,.0f} €</td>"
            f"<td class='num'>{esc_item['subvenciones_total']:,.0f} €</td>"
            f"<td class='num'><strong>{esc_item['inversion_neta']:,.0f} €</strong></td>"
            f"<td class='num'>{esc_item['ahorro_epnr_pct']:.1f}% ({_e(esc_item['letra_estimada'])})</td>"
            f"<td class='num'>{pb_cell}</td>"
            f"<td class='num'>{esc_item['van_con_ayudas']:,.0f} €</td></tr>"
        )
    esc_rows = "".join(esc_rows_list)

    cashflow_rows = "".join(
        f"<tr>"
        f"<td><strong>{int(r.get('anio', 0))}</strong></td>"
        f"<td class='num'>{float(r.get('ahorro_energetico', 0)):,.0f} €</td>"
        f"<td class='num'>{float(r.get('subvencion_cobrada', 0)):,.0f} €</td>"
        f"<td class='num'>{float(r.get('bonificacion_fiscal', 0)):,.0f} €</td>"
        f"<td class='num'>{float(r.get('cuota_prestamo', 0)):,.0f} €</td>"
        f"<td class='num'>{float(r.get('mantenimiento_y_reposicion', 0)):,.0f} €</td>"
        f"<td class='num'>{float(r.get('flujo_neto_anual', 0)):,.0f} €</td>"
        f"<td class='num'><strong>{float(r.get('flujo_acumulado_con_ayudas', 0)):,.0f} €</strong></td>"
        f"<td class='num'>{float(r.get('flujo_acumulado_sin_ayudas', 0)):,.0f} €</td>"
        f"</tr>"
        for r in sim.get("flujo_caja", [])
    ) or "<tr><td colspan='9'>Sin flujo de caja disponible.</td></tr>"

    checklist_rows = "".join(
        f"<tr>"
        f"<td><strong>{_e(c['fase'])}</strong></td>"
        f"<td>{_e(c['hito'])}</td>"
        f"<td>{_e(c['responsable'])}</td>"
        f"<td><span class='tag-crit'>{_e(c['criticidad'])}</span></td>"
        f"<td>{_e(c['detalle'])}</td>"
        f"</tr>"
        for c in rep.get("checklist_tramites", [])
    )

    alertas_items = "".join(f"<li>{_e(al)}</li>" for al in rep.get("alertas_liquidez", []))
    alertas_html = (
        f"<section class='alert-box'><h2>Alertas de Liquidez y Riesgo</h2><ul>{alertas_items}</ul></section>"
        if alertas_items
        else ""
    )

    catastro_html = ""
    if isinstance(catastro, dict):
        catastro_html = (
            "<section><h2>Datos Catastrales Consultados</h2>"
            "<div class='grid'>"
            f"<div><strong>Fuente:</strong> {_e(catastro.get('fuente', 'Catastro'))}</div>"
            f"<div><strong>Referencia:</strong> {_e(catastro.get('referencia') or sim_input.get('referencia_catastral') or 'N/D')}</div>"
            f"<div><strong>Superficie localizada:</strong> {_e(catastro.get('superficie_m2'))} m²</div>"
            f"<div><strong>Municipio / Provincia:</strong> {_e(catastro.get('municipio') or 'N/D')} / {_e(catastro.get('provincia') or 'N/D')}</div>"
            f"<div><strong>Uso / Estado:</strong> {_e(catastro.get('uso') or catastro.get('mensaje') or 'N/D')}</div>"
            "</div></section>"
        )

    narrativa_html = (
        f"<section class='ia-note'><h2>Recomendación Narrativa</h2><p>{_e(rep['narrativa_ia'])}</p></section>"
        if rep.get("narrativa_ia")
        else ""
    )

    payback_str = (
        f"{sim['payback_simple_con_ayudas']:.1f} años"
        if sim.get("payback_simple_con_ayudas") is not None
        else "Superior al horizonte"
    )
    tir_str = (
        f"{sim['tir_con_ayudas_pct']:.1f} %"
        if sim.get("tir_con_ayudas_pct") is not None
        else "N/D"
    )
    regimen_key = str(sim_input.get("regimen_territorial") or "rural_reto_demografico")
    regimen_nombre = REGIMENES_TERRITORIALES.get(regimen_key, {}).get("nombre", regimen_key)

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{_e(rep.get('titulo', 'Informe Completo de Rehabilitación'))}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@500;600&family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
  <style>
    :root {{
      --bg-page: #faf7f2;
      --bg-surface: #f1ebe1;
      --bg-card: #ffffff;
      --bg-ink: #162133;
      --cobalt: #1e4b7a;
      --text-primary: #17202e;
      --text-muted: #556173;
      --accent: #b84a27;
      --accent-soft: rgba(184, 74, 39, 0.10);
      --hairline: rgba(23, 32, 46, 0.14);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: "Plus Jakarta Sans", system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      font-variant-numeric: tabular-nums;
      background: var(--bg-page);
      color: var(--text-primary);
      margin: 0;
      padding: 0 1.25rem 3rem;
      line-height: 1.5;
    }}
    .report-shell {{
      max-width: 1020px;
      margin: 1.5rem auto 0;
      background: var(--bg-card);
      border: 1px solid var(--hairline);
      border-top: 4px solid var(--accent);
      border-radius: 8px;
      padding: 2rem 2.25rem;
      box-shadow: 0 4px 18px rgba(22, 33, 51, 0.05);
    }}
    .print-toolbar {{
      max-width: 1020px;
      margin: 1.25rem auto 0;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
      background: var(--bg-surface);
      border: 1px solid var(--hairline);
      border-radius: 8px;
      padding: 0.75rem 1rem;
    }}
    .toolbar-info {{ font-size: 0.85rem; color: var(--text-muted); }}
    .btn-print-doc {{
      background: var(--accent);
      color: #ffffff;
      border: 1px solid var(--accent);
      border-radius: 6px;
      padding: 0.55rem 1rem;
      font-family: inherit;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
    }}
    header {{
      border-bottom: 1px solid var(--hairline);
      padding-bottom: 1rem;
      margin-bottom: 1.25rem;
    }}
    .brand-pill {{
      display: inline-block;
      font-family: "IBM Plex Mono", monospace;
      font-size: 0.72rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      background: var(--accent);
      color: #ffffff;
      border-radius: 6px;
      padding: 3px 9px;
      margin-bottom: 0.55rem;
    }}
    h1 {{ font-size: 1.55rem; margin: 0 0 0.35rem; color: var(--bg-ink); letter-spacing: -0.02em; }}
    h2 {{
      font-size: 1.08rem;
      margin: 1.65rem 0 0.65rem;
      color: var(--bg-ink);
      border-bottom: 1px solid var(--hairline);
      padding-bottom: 0.35rem;
      letter-spacing: -0.015em;
    }}
    .meta {{ color: var(--text-muted); font-size: 0.86rem; }}
    .kpis {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 0.75rem;
      margin: 1rem 0;
    }}
    .kpi {{
      border: 1px solid var(--hairline);
      border-radius: 8px;
      padding: 0.75rem 0.9rem;
      background: var(--bg-page);
    }}
    .kpi.kpi-accent {{
      background: linear-gradient(135deg, var(--bg-ink) 0%, var(--cobalt) 100%);
      color: #faf7f2;
      border-color: var(--bg-ink);
    }}
    .kpi.kpi-accent .kpi-label {{ color: #cbd5e1; }}
    .kpi.kpi-accent .kpi-val {{ color: #ffffff; }}
    .kpi-label {{
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.03em;
      color: var(--text-muted);
      font-weight: 600;
    }}
    .kpi-val {{ font-size: 1.08rem; font-weight: 700; color: var(--text-primary); margin-top: 2px; }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 0.5rem 1rem;
      background: var(--bg-page);
      padding: 0.85rem;
      border-radius: 8px;
      border: 1px solid var(--hairline);
      font-size: 0.88rem;
    }}
    .alert-box {{
      background: #fff8eb;
      border: 1px solid rgba(217, 119, 6, 0.3);
      border-left: 4px solid #d97706;
      border-radius: 6px;
      padding: 0.85rem 1.1rem;
      margin-top: 1.25rem;
      color: #78350f;
    }}
    .alert-box h2 {{ border-bottom: none; margin: 0 0 0.4rem; padding: 0; color: #78350f; font-size: 1rem; }}
    .alert-box ul {{ margin: 0; padding-left: 1.2rem; font-size: 0.88rem; }}
    .ia-note {{
      background: var(--bg-surface);
      border-left: 4px solid var(--accent);
      border-radius: 6px;
      padding: 0.85rem 1.1rem;
      margin-top: 1.25rem;
    }}
    .ia-note h2 {{ margin: 0 0 0.4rem; padding: 0; border-bottom: none; }}
    .table-wrap {{ width: 100%; overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 0.4rem; font-size: 0.84rem; }}
    th, td {{ border-bottom: 1px solid var(--hairline); padding: 0.5rem 0.6rem; text-align: left; vertical-align: top; }}
    th {{
      background: var(--bg-page);
      font-size: 0.74rem;
      text-transform: uppercase;
      letter-spacing: 0.03em;
      color: var(--text-muted);
      font-weight: 600;
    }}
    td.num, th.num {{ text-align: right; white-space: nowrap; }}
    .tag-opt {{
      display: inline-block;
      background: var(--bg-ink);
      color: #ffffff;
      border-radius: 4px;
      padding: 1px 6px;
      font-size: 0.72rem;
      font-weight: 600;
      margin-left: 4px;
    }}
    .tag-crit {{
      display: inline-block;
      background: var(--accent-soft);
      color: var(--accent);
      border-radius: 4px;
      padding: 1px 6px;
      font-size: 0.74rem;
      font-weight: 600;
    }}
    footer {{
      margin-top: 2rem;
      padding-top: 0.85rem;
      border-top: 1px solid var(--hairline);
      font-size: 0.78rem;
      color: var(--text-muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }}
    @media print {{
      body {{ background: #ffffff; padding: 0; }}
      .no-print {{ display: none !important; }}
      .report-shell {{ margin: 0; max-width: none; border: none; box-shadow: none; padding: 0.4cm; }}
      section {{ break-inside: avoid; }}
    }}
  </style>
</head>
<body>
  <div class="print-toolbar no-print">
    <span class="toolbar-info">Documento Oficial Completo · Sesión {_e(report_payload.get('session_id'))}</span>
    <button type="button" class="btn-print-doc" onclick="window.print()">Imprimir / Guardar en PDF</button>
  </div>
  <main class="report-shell">
    <header>
      <span class="brand-pill">CPS Proyectos · Simulador de Rehabilitación</span>
      <h1>{_e(rep.get('titulo'))}</h1>
      <div class="meta">
        Expediente: {_e(report_payload.get('session_id'))} · Generado: {_e(report_payload.get('generated_at'))} ·
        Vivienda: {_e(sim_input.get('tipo_vivienda'))} ({sim_input.get('superficie_m2', 0):.0f} m², Zona {_e(sim_input.get('zona_climatica'))}, {_e(regimen_nombre)})
      </div>
    </header>

    <section>
      <h2>Resumen Ejecutivo y Diagnóstico Financiero</h2>
      <p>{_e(rep.get('resumen_ejecutivo'))}</p>
      <p>{_e(rep.get('diagnostico_financiero'))}</p>
      <div class="kpis">
        <div class="kpi"><div class="kpi-label">Inversión Bruta (c/ ICIO)</div><div class="kpi-val">{sim.get('inversion_total', 0):,.2f} €</div></div>
        <div class="kpi kpi-accent"><div class="kpi-label">Ayudas y Deducciones</div><div class="kpi-val">{sim.get('ayudas_y_fiscales_total', 0):,.2f} €</div></div>
        <div class="kpi"><div class="kpi-label">Inversión Neta Propietario</div><div class="kpi-val">{sim.get('inversion_neta_propietario', 0):,.2f} €</div></div>
        <div class="kpi"><div class="kpi-label">Liquidez Puente Máx.</div><div class="kpi-val">{sim.get('liquidez_puente_requerida', 0):,.2f} €</div></div>
        <div class="kpi"><div class="kpi-label">Salto CEE / Ahorro EPNR</div><div class="kpi-val">{_e(sim.get('letra_actual'))} → {_e(sim.get('letra_estimada'))} ({sim.get('ahorro_epnr_pct', 0):.1f}%)</div></div>
        <div class="kpi"><div class="kpi-label">Payback Simple</div><div class="kpi-val">{_e(payback_str)}</div></div>
        <div class="kpi"><div class="kpi-label">VAN ({int(sim_input.get('horizonte_anos', 25))} años)</div><div class="kpi-val">{sim.get('van_con_ayudas', 0):,.2f} €</div></div>
        <div class="kpi"><div class="kpi-label">TIR / Ahorro Año 1</div><div class="kpi-val">{_e(tir_str)} · {sim.get('ahorro_anual_ano1', 0):,.0f} €/a</div></div>
      </div>
    </section>

    {narrativa_html}
    {catastro_html}

    <section>
      <h2>Desglose por Partidas de Obra (Elegible vs. Habitabilidad)</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Partida</th><th>Categoría</th><th>Elegibilidad</th><th class="num">Medición</th><th class="num">€/Ud</th><th class="num">Subtotal</th><th class="num">Peso</th></tr></thead>
          <tbody>{partidas_rows}</tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>Desglose de Subvenciones y Beneficios Fiscales</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Incentivo</th><th>Base y regla aplicada</th><th>Trámite</th><th>Plazo</th><th class="num">Importe</th></tr></thead>
          <tbody>{ayudas_rows}</tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>Comparativa de Escenarios y Optimización</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Escenario</th><th class="num">Inversión</th><th class="num">Ayudas</th><th class="num">Neta</th><th class="num">EPNR (CEE)</th><th class="num">Payback</th><th class="num">VAN</th></tr></thead>
          <tbody>{esc_rows}</tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>Flujo de Caja Anual y Amortización (Horizonte {int(sim_input.get('horizonte_anos', 25))} años)</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Año</th><th class="num">Ahorro energ.</th><th class="num">Subvención</th><th class="num">Fiscal</th><th class="num">Préstamo</th><th class="num">Mant./Repos.</th><th class="num">Flujo neto</th><th class="num">Acum. c/ ayudas</th><th class="num">Acum. s/ ayudas</th></tr></thead>
          <tbody>{cashflow_rows}</tbody>
        </table>
      </div>
    </section>

    {alertas_html}

    <section>
      <h2>Checklist de Trámites y Documentación</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Fase</th><th>Hito administrativo / técnico</th><th>Responsable</th><th>Criticidad</th><th>Detalle operativo</th></tr></thead>
          <tbody>{checklist_rows}</tbody>
        </table>
      </div>
    </section>

    <footer>
      <span>Simulador de Rehabilitación · Metodología Complex Problem Solving (CPS Proyectos)</span>
      <span>Cálculo orientativo sujeto a bases reguladoras y revisión técnica competente.</span>
    </footer>
  </main>
</body>
</html>
"""
