from __future__ import annotations

from collections import OrderedDict
import threading
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator

from api.auth import get_current_user, get_optional_user
from api.config import get_settings
from api.ratelimit import check_rate_limit
from api.db import (
    add_assistant_message,
    bind_assistant_session_user,
    create_assistant_session,
    get_assistant_session,
    is_report_unlocked,
    list_assistant_messages,
    update_assistant_session,
)
from simulador.assistant import (
    AssistantIntent,
    PreliminaryEstimate,
    _build_scenario_comparison_dict,
    _compute_missing_fields,
    _to_preliminary_estimate,
    build_full_report_payload,
    build_simulation_input_from_state,
    process_assistant_turn,
    render_full_report_html,
)
from simulador.engine import run_simulation
from simulador.models import OptimizeResponse, ReportOutput, SimulationInput, SimulationResult
from simulador.optimizer import optimize_scenarios

router = APIRouter(prefix="/api/assistant", tags=["assistant"])

_MAX_SESSION_LOCKS = 2048
if "_SESSION_LOCKS_GUARD" not in globals():
    _SESSION_LOCKS_GUARD = threading.Lock()
if "_SESSION_LOCKS" not in globals() or not isinstance(globals().get("_SESSION_LOCKS"), OrderedDict):
    _SESSION_LOCKS: OrderedDict[str, threading.RLock] = OrderedDict()


def _get_session_lock(session_id: str) -> threading.RLock:
    with _SESSION_LOCKS_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = threading.RLock()
            _SESSION_LOCKS[session_id] = lock
            if len(_SESSION_LOCKS) > _MAX_SESSION_LOCKS:
                _SESSION_LOCKS.popitem(last=False)
        else:
            _SESSION_LOCKS.move_to_end(session_id)
        return lock


class AssistantMessageRequest(BaseModel):
    session_id: str | None = None
    message: str = Field(..., min_length=1, max_length=4000)
    usar_ia: bool = False

    @field_validator("message")
    @classmethod
    def validate_non_empty_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("El mensaje no puede estar vacío.")
        return cleaned

    @field_validator("session_id")
    @classmethod
    def normalize_session_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AssistantMessageResponse(BaseModel):
    session_id: str
    reply: str
    intent: AssistantIntent
    needs_more_info: bool
    missing_fields: list[str]
    collected_params: dict[str, Any]
    catastro_result: dict[str, Any] | None = None
    preliminary_estimate: PreliminaryEstimate | None = None
    scenario_comparison: dict[str, Any] | None = None
    report_unlocked: bool
    report_price_cents: int
    report_currency: str


class AssistantSessionDetailResponse(BaseModel):
    session_id: str
    user_id: str | None = None
    title: str
    last_intent: str | None = None
    collected_params: dict[str, Any]
    catastro_result: dict[str, Any] | None = None
    preliminary_estimate: PreliminaryEstimate | None = None
    scenario_comparison: dict[str, Any] | None = None
    report_unlocked: bool
    report_price_cents: int
    report_currency: str
    messages: list[dict[str, Any]]
    created_at: str
    updated_at: str


class UnlockedReportResponse(BaseModel):
    session_id: str
    generated_at: str
    input: SimulationInput
    simulation: SimulationResult
    optimization: OptimizeResponse
    report: ReportOutput
    catastro: dict[str, Any] | None = None


class SimulationSessionRequest(BaseModel):
    input: SimulationInput
    catastro: dict[str, Any] | None = None


class SimulationSessionResponse(BaseModel):
    session_id: str
    report_unlocked: bool
    report_price_cents: int
    report_currency: str
    preliminary_estimate: PreliminaryEstimate


def get_catastro_fetcher() -> Callable[..., Any] | None:
    """Dependencia inyectable para sustituir consultas catastrales en tests offline."""
    return None


def get_llm_fetcher() -> Callable[..., Any] | None:
    """Dependencia inyectable para sustituir llamadas LLM en tests offline."""
    return None


def _load_session_for_read_or_chat(
    session_id: str,
    user: dict | None,
    *,
    claim_anonymous: bool = False,
) -> dict[str, Any]:
    session = get_assistant_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sesión del asistente no encontrada.",
        )

    owner_id = session.get("user_id")
    if owner_id is not None:
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Autenticación requerida.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if owner_id != user["id"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permiso para acceder a esta sesión.",
            )
    elif claim_anonymous and user is not None:
        bind_assistant_session_user(session_id, user["id"])
        session = get_assistant_session(session_id) or session

    return session


def _require_unlocked_session(session_id: str, user: dict[str, Any]) -> dict[str, Any]:
    session = get_assistant_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sesión del asistente no encontrada.",
        )

    owner_id = session.get("user_id")
    if owner_id is not None and owner_id != user["id"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permiso para acceder a este informe.",
        )

    if not is_report_unlocked(user["id"], session_id):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Informe bloqueado. Completa el pago para desbloquear el informe completo.",
        )

    return session


def _ensure_session_ready_for_report(session: dict[str, Any]) -> None:
    params = session.get("params") or {}
    has_completed = (
        session.get("last_estimate") is not None
        or session.get("last_optimize") is not None
    )
    if not has_completed and _compute_missing_fields(params, for_comparison=False):
        raise HTTPException(
            status_code=422,
            detail="La sesión no tiene suficientes datos ni una simulación completada para generar el informe completo.",
        )


def _execute_assistant_turn(
    *,
    session: dict[str, Any],
    payload: AssistantMessageRequest,
    user: dict | None,
    catastro_fetcher: Callable[..., Any] | None,
    llm_fetcher: Callable[..., Any] | None,
    settings: Any,
) -> AssistantMessageResponse:
    history = list_assistant_messages(session["id"])
    add_assistant_message(session["id"], "user", payload.message)

    effective_usar_ia = bool(payload.usar_ia and user is not None)
    turn = process_assistant_turn(
        message=payload.message,
        state=session,
        history=history,
        usar_ia=effective_usar_ia,
        catastro_fetcher=catastro_fetcher,
        llm_fetcher=llm_fetcher,
        settings=settings,
    )

    next_catastro = turn.catastro_result if turn.catastro_result is not None else session.get("catastro")
    prior_estimate = session.get("last_estimate")
    prior_optimize = session.get("last_optimize")

    if turn.preliminary_estimate is not None:
        next_estimate = turn.preliminary_estimate.model_dump()
    elif turn.intent in ("consulta_catalogo", "ayuda"):
        next_estimate = prior_estimate
    elif turn.intent == "consulta_catastro" and (prior_estimate is not None or prior_optimize is not None):
        if (turn.catastro_result or {}).get("encontrado") and not _compute_missing_fields(
            turn.collected_params,
            for_comparison=prior_optimize is not None,
        ):
            refreshed_input = build_simulation_input_from_state(turn.collected_params, next_catastro)
            next_estimate = _to_preliminary_estimate(run_simulation(refreshed_input)).model_dump()
        else:
            next_estimate = prior_estimate
    else:
        next_estimate = None

    if turn.scenario_comparison is not None:
        next_optimize = turn.scenario_comparison
    elif turn.intent in ("consulta_catalogo", "ayuda"):
        next_optimize = prior_optimize
    elif turn.intent == "consulta_catastro" and prior_optimize is not None:
        if (turn.catastro_result or {}).get("encontrado") and not _compute_missing_fields(
            turn.collected_params,
            for_comparison=True,
        ):
            refreshed_input = build_simulation_input_from_state(turn.collected_params, next_catastro)
            next_optimize = _build_scenario_comparison_dict(optimize_scenarios(refreshed_input))
        else:
            next_optimize = prior_optimize
    else:
        next_optimize = None

    update_assistant_session(
        session["id"],
        title=session.get("title") or payload.message[:80],
        params=turn.collected_params,
        catastro=next_catastro,
        last_estimate=next_estimate,
        last_optimize=next_optimize,
        last_intent=turn.intent,
    )

    add_assistant_message(
        session["id"],
        "assistant",
        turn.reply,
        metadata={
            "intent": turn.intent,
            "needs_more_info": turn.needs_more_info,
            "missing_fields": turn.missing_fields,
        },
    )

    resp_estimate = turn.preliminary_estimate
    if resp_estimate is None and turn.intent == "consulta_catastro" and isinstance(next_estimate, dict):
        resp_estimate = PreliminaryEstimate(**next_estimate)

    resp_comparison = turn.scenario_comparison
    if resp_comparison is None and turn.intent == "consulta_catastro" and next_optimize is not None:
        resp_comparison = next_optimize

    unlocked = bool(user is not None and is_report_unlocked(user["id"], session["id"]))
    return AssistantMessageResponse(
        session_id=session["id"],
        reply=turn.reply,
        intent=turn.intent,
        needs_more_info=turn.needs_more_info,
        missing_fields=turn.missing_fields,
        collected_params=turn.collected_params,
        catastro_result=turn.catastro_result,
        preliminary_estimate=resp_estimate,
        scenario_comparison=resp_comparison,
        report_unlocked=unlocked,
        report_price_cents=settings.report_price_cents,
        report_currency=settings.report_currency,
    )


@router.post("/message", response_model=AssistantMessageResponse, status_code=status.HTTP_200_OK)
def post_assistant_message(
    payload: AssistantMessageRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
    catastro_fetcher: Callable[..., Any] | None = Depends(get_catastro_fetcher),
    llm_fetcher: Callable[..., Any] | None = Depends(get_llm_fetcher),
):
    check_rate_limit(request, "assistant_message", max_requests=60, window_seconds=60)
    settings = get_settings()

    if payload.session_id:
        with _get_session_lock(payload.session_id):
            session = _load_session_for_read_or_chat(payload.session_id, user, claim_anonymous=True)
            return _execute_assistant_turn(
                session=session,
                payload=payload,
                user=user,
                catastro_fetcher=catastro_fetcher,
                llm_fetcher=llm_fetcher,
                settings=settings,
            )

    session = create_assistant_session(
        user_id=user["id"] if user else None,
        title=payload.message[:80],
    )
    with _get_session_lock(session["id"]):
        return _execute_assistant_turn(
            session=session,
            payload=payload,
            user=user,
            catastro_fetcher=catastro_fetcher,
            llm_fetcher=llm_fetcher,
            settings=settings,
        )


@router.post("/sessions/from-simulation", response_model=SimulationSessionResponse, status_code=status.HTTP_200_OK)
def create_session_from_simulation(
    payload: SimulationSessionRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    """Crea una sesión vinculable a Stripe Checkout conservando al céntimo la configuración del Simulador Clásico."""
    check_rate_limit(request, "assistant_from_simulation", max_requests=30, window_seconds=60)
    settings = get_settings()
    inp = payload.input
    sim = run_simulation(inp)
    opt = optimize_scenarios(inp)
    estimate = _to_preliminary_estimate(sim)
    comp_dict = _build_scenario_comparison_dict(opt)

    active_ids = [p.id for p in inp.partidas if p.activa]
    params: dict[str, Any] = {
        "superficie_m2": inp.superficie_m2,
        "tipo_vivienda": inp.tipo_vivienda,
        "zona_climatica": inp.zona_climatica,
        "letra_actual": inp.letra_actual,
        "regimen_territorial": inp.regimen_territorial,
        "nombre_proyecto": inp.nombre_proyecto,
        "referencia_catastral": inp.referencia_catastral,
        "financiado_pct": inp.financiado_pct,
        "interes_prestamo_pct": inp.interes_prestamo_pct,
        "plazo_prestamo_anos": inp.plazo_prestamo_anos,
        "aplicar_irpf": inp.aplicar_irpf,
        "aplicar_caes": inp.aplicar_caes,
        "subvencion_personalizada_pct": inp.subvencion_personalizada_pct,
        "tope_personalizado_eur": inp.tope_personalizado_eur,
        "medidas_ids": active_ids,
        "_exact_simulation_input": inp.model_dump(mode="json"),
    }

    session = create_assistant_session(
        user_id=user["id"] if user else None,
        title=inp.nombre_proyecto[:80],
        params=params,
        catastro=payload.catastro,
        last_estimate=estimate.model_dump(),
        last_optimize=comp_dict,
        last_intent="estimacion_preliminar",
    )
    add_assistant_message(
        session["id"],
        "assistant",
        (
            f"Escenario cargado desde el Simulador Clásico: **{inp.nombre_proyecto}** "
            f"({inp.superficie_m2:.0f} m², zona {inp.zona_climatica}, {len(active_ids)} partidas activas). "
            f"Inversión bruta {sim.inversion_total:,.0f} € · Ayudas estimadas {sim.ayudas_y_fiscales_total:,.0f} € · "
            f"Inversión neta {sim.inversion_neta_propietario:,.0f} €."
        ),
        metadata={"intent": "estimacion_preliminar", "source": "classic_simulator"},
    )
    unlocked = bool(user is not None and is_report_unlocked(user["id"], session["id"]))
    return SimulationSessionResponse(
        session_id=session["id"],
        report_unlocked=unlocked,
        report_price_cents=settings.report_price_cents,
        report_currency=settings.report_currency,
        preliminary_estimate=estimate,
    )


@router.get("/sessions/{session_id}", response_model=AssistantSessionDetailResponse, status_code=status.HTTP_200_OK)
def get_assistant_session_detail(
    session_id: str,
    user: dict | None = Depends(get_optional_user),
):
    session = _load_session_for_read_or_chat(session_id, user, claim_anonymous=False)
    settings = get_settings()
    messages = list_assistant_messages(session["id"])
    unlocked = bool(user is not None and is_report_unlocked(user["id"], session["id"]))

    raw_est = session.get("last_estimate")
    est = PreliminaryEstimate(**raw_est) if isinstance(raw_est, dict) else None

    return AssistantSessionDetailResponse(
        session_id=session["id"],
        user_id=session.get("user_id"),
        title=session.get("title", ""),
        last_intent=session.get("last_intent"),
        collected_params=session.get("params") or {},
        catastro_result=session.get("catastro"),
        preliminary_estimate=est,
        scenario_comparison=session.get("last_optimize"),
        report_unlocked=unlocked,
        report_price_cents=settings.report_price_cents,
        report_currency=settings.report_currency,
        messages=messages,
        created_at=session["created_at"],
        updated_at=session["updated_at"],
    )


@router.get(
    "/sessions/{session_id}/report",
    response_model=UnlockedReportResponse,
    status_code=status.HTTP_200_OK,
)
def get_unlocked_assistant_report(
    session_id: str,
    usar_ia: bool = Query(default=False),
    user: dict[str, Any] = Depends(get_current_user),
    llm_fetcher: Callable[..., Any] | None = Depends(get_llm_fetcher),
):
    session = _require_unlocked_session(session_id, user)
    _ensure_session_ready_for_report(session)
    settings = get_settings()
    payload = build_full_report_payload(
        session_id=session["id"],
        params=session.get("params") or {},
        catastro=session.get("catastro"),
        usar_ia=usar_ia,
        llm_fetcher=llm_fetcher,
        settings=settings,
    )
    return UnlockedReportResponse(**payload)


@router.get(
    "/sessions/{session_id}/report/html",
    response_class=HTMLResponse,
    status_code=status.HTTP_200_OK,
)
def get_unlocked_assistant_report_html(
    session_id: str,
    usar_ia: bool = Query(default=False),
    user: dict[str, Any] = Depends(get_current_user),
    llm_fetcher: Callable[..., Any] | None = Depends(get_llm_fetcher),
):
    session = _require_unlocked_session(session_id, user)
    _ensure_session_ready_for_report(session)
    settings = get_settings()
    payload = build_full_report_payload(
        session_id=session["id"],
        params=session.get("params") or {},
        catastro=session.get("catastro"),
        usar_ia=usar_ia,
        llm_fetcher=llm_fetcher,
        settings=settings,
    )
    html_doc = render_full_report_html(payload)
    return HTMLResponse(content=html_doc, status_code=200)
