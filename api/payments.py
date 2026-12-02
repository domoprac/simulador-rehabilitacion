from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Iterator
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from api.auth import get_current_user
from api.config import get_settings
from api.db import (
    bind_assistant_session_user,
    create_payment_order,
    get_assistant_session,
    get_payment_order_by_id,
    get_payment_order_by_intent,
    get_payment_order_by_stripe_session,
    is_report_unlocked,
    mark_payment_order_paid,
    unlock_report,
)

router = APIRouter(prefix="/api/payments", tags=["payments"])


class CheckoutRequest(BaseModel):
    session_id: str
    success_url: str | None = None
    cancel_url: str | None = None


class ConfirmPaymentRequest(BaseModel):
    order_id: str | None = None
    stripe_session_id: str | None = None


def get_stripe_client() -> Iterator[httpx.Client]:
    settings = get_settings()
    with httpx.Client(base_url=settings.stripe_api_base, timeout=15.0) as client:
        yield client


def verify_stripe_signature(
    payload: bytes,
    sig_header: str | None,
    webhook_secret: str,
    tolerance_seconds: int = 300,
) -> bool:
    if not sig_header or not webhook_secret:
        return False

    timestamp: int | None = None
    v1_signatures: list[str] = []

    for part in sig_header.split(","):
        key, sep, value = part.strip().partition("=")
        if not sep:
            continue
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                return False
        elif key == "v1" and value:
            v1_signatures.append(value)

    if timestamp is None or not v1_signatures:
        return False

    if abs(int(time.time()) - timestamp) > tolerance_seconds:
        return False

    signed_payload = f"{timestamp}.".encode("utf-8") + payload
    expected = hmac.new(
        webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in v1_signatures)


def _check_session_access(session_id: str, user_id: str, *, claim_anonymous: bool = False) -> dict:
    session = get_assistant_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sesión del asistente no encontrada.",
        )
    owner_id = session.get("user_id")
    if owner_id is not None and owner_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permiso para acceder a esta sesión.",
        )
    if owner_id is None and claim_anonymous:
        bind_assistant_session_user(session_id, user_id)
        session = get_assistant_session(session_id) or session
    return session


@router.get("/config", status_code=status.HTTP_200_OK)
def payments_config():
    settings = get_settings()
    return {
        "price_cents": settings.report_price_cents,
        "price_eur": round(settings.report_price_cents / 100.0, 2),
        "currency": settings.report_currency,
        "stripe_configured": settings.stripe_configured,
    }


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_TRUSTED_REQUEST_HOSTS = _LOOPBACK_HOSTS | {"testserver"}


def _validate_redirect_url(
    raw_url: str | None,
    *,
    field_name: str,
    app_base_url: str,
    request_base_url: str,
) -> str | None:
    if raw_url is None:
        return None
    if not raw_url or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"URL de redirección {field_name} no válida.",
        )

    try:
        parsed = urlparse(raw_url)
        scheme = parsed.scheme.lower()
        if (
            scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.hostname is None
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"URL de redirección {field_name} no válida.",
            )
        parsed_port = parsed.port
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"URL de redirección {field_name} no válida.",
        ) from exc

    cand_netloc = parsed.netloc.lower()
    cand_host = parsed.hostname.lower()
    cand_port = parsed_port if parsed_port is not None else (443 if scheme == "https" else 80)

    allowed_bases: list[str] = []
    if app_base_url:
        allowed_bases.append(app_base_url)
    if request_base_url:
        try:
            rp = urlparse(request_base_url)
            req_host = (rp.hostname or "").lower()
            req_scheme = rp.scheme.lower()
            req_netloc = rp.netloc.lower()
        except ValueError:
            req_host = ""
            req_scheme = ""
            req_netloc = ""
        if not app_base_url or req_host in _TRUSTED_REQUEST_HOSTS:
            allowed_bases.append(request_base_url)
        else:
            try:
                ap = urlparse(app_base_url)
                if req_scheme == ap.scheme.lower() and req_netloc == ap.netloc.lower():
                    allowed_bases.append(request_base_url)
            except ValueError:
                pass

    for base in allowed_bases:
        if not base:
            continue
        try:
            bp = urlparse(base)
            if not bp.netloc:
                continue
            base_host = (bp.hostname or "").lower()
            base_scheme = bp.scheme.lower()
            bp_port = bp.port
        except ValueError:
            continue
        if scheme != base_scheme:
            continue
        base_port = bp_port if bp_port is not None else (443 if base_scheme == "https" else 80)
        if cand_netloc == bp.netloc.lower():
            return raw_url
        if cand_host == base_host and cand_port == base_port:
            return raw_url
        if cand_host in _LOOPBACK_HOSTS and base_host in _LOOPBACK_HOSTS and cand_port == base_port:
            return raw_url

    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=f"URL de redirección {field_name} fuera del dominio permitido.",
    )


def _non_empty_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _matches_order_amount_and_currency(
    order: dict[str, Any],
    *,
    amount_val: Any,
    currency_val: Any,
) -> bool:
    if amount_val is not None:
        if isinstance(amount_val, bool):
            return False
        try:
            if int(amount_val) != int(order["amount_cents"]):
                return False
        except (TypeError, ValueError):
            return False
    if currency_val is not None:
        if not isinstance(currency_val, str) or currency_val.strip().lower() != str(order["currency"]).strip().lower():
            return False
    return True


@router.post("/checkout", status_code=status.HTTP_200_OK)
def create_checkout(
    payload: CheckoutRequest,
    request: Request,
    user: dict = Depends(get_current_user),
    stripe_client: httpx.Client = Depends(get_stripe_client),
):
    _check_session_access(payload.session_id, user["id"], claim_anonymous=True)

    if is_report_unlocked(user["id"], payload.session_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El informe ya está desbloqueado para esta sesión.",
        )

    settings = get_settings()
    if not settings.stripe_secret_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Pasarela de pago Stripe no configurada en el servidor.",
        )

    validated_success = _validate_redirect_url(
        payload.success_url,
        field_name="success_url",
        app_base_url=settings.app_base_url,
        request_base_url=str(request.base_url),
    )
    validated_cancel = _validate_redirect_url(
        payload.cancel_url,
        field_name="cancel_url",
        app_base_url=settings.app_base_url,
        request_base_url=str(request.base_url),
    )

    order_id = str(uuid4())
    success_url = (
        validated_success
        or f"{settings.app_base_url}/?session_id={payload.session_id}&payment=success&stripe_session_id={{CHECKOUT_SESSION_ID}}"
    )
    cancel_url = (
        validated_cancel
        or f"{settings.app_base_url}/?session_id={payload.session_id}&payment=cancel"
    )

    form_data = {
        "mode": "payment",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": order_id,
        "customer_email": user["email"],
        "line_items[0][price_data][currency]": settings.report_currency,
        "line_items[0][price_data][unit_amount]": str(settings.report_price_cents),
        "line_items[0][price_data][product_data][name]": "Informe completo de rehabilitación y ayudas",
        "line_items[0][quantity]": "1",
        "metadata[order_id]": order_id,
        "metadata[assistant_session_id]": payload.session_id,
        "metadata[user_id]": user["id"],
        "payment_intent_data[metadata][order_id]": order_id,
        "payment_intent_data[metadata][assistant_session_id]": payload.session_id,
        "payment_intent_data[metadata][user_id]": user["id"],
    }

    try:
        stripe_resp = stripe_client.post(
            "/v1/checkout/sessions",
            data=form_data,
            headers={"Authorization": f"Bearer {settings.stripe_secret_key}"},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Error de comunicación con Stripe al crear la sesión de pago.",
        ) from exc

    if stripe_resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Stripe rechazó la creación de la sesión de pago.",
        )

    try:
        stripe_data = stripe_resp.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Respuesta JSON inválida de Stripe Checkout.",
        ) from exc

    if not isinstance(stripe_data, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Respuesta inválida de Stripe Checkout.",
        )

    stripe_session_id = _non_empty_str(stripe_data.get("id"))
    checkout_url = _non_empty_str(stripe_data.get("url"))
    if not stripe_session_id or not checkout_url:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Respuesta incompleta de Stripe Checkout.",
        )

    payment_intent_id = stripe_data.get("payment_intent")
    if isinstance(payment_intent_id, dict):
        payment_intent_id = payment_intent_id.get("id")
    payment_intent_id = _non_empty_str(payment_intent_id)

    create_payment_order(
        order_id=order_id,
        user_id=user["id"],
        assistant_session_id=payload.session_id,
        amount_cents=settings.report_price_cents,
        currency=settings.report_currency,
        stripe_session_id=stripe_session_id,
        stripe_payment_intent_id=payment_intent_id,
        status="pending",
        checkout_url=checkout_url,
    )

    return {
        "order_id": order_id,
        "stripe_session_id": stripe_session_id,
        "checkout_url": checkout_url,
        "amount_cents": settings.report_price_cents,
        "currency": settings.report_currency,
        "status": "pending",
    }


@router.post("/confirm", status_code=status.HTTP_200_OK)
def confirm_payment(
    payload: ConfirmPaymentRequest,
    user: dict = Depends(get_current_user),
    stripe_client: httpx.Client = Depends(get_stripe_client),
):
    if not payload.order_id and not payload.stripe_session_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Debe indicar order_id o stripe_session_id.",
        )

    order = None
    if payload.order_id:
        order = get_payment_order_by_id(payload.order_id)
    elif payload.stripe_session_id:
        order = get_payment_order_by_stripe_session(payload.stripe_session_id)

    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido de pago no encontrado.",
        )
    if order["user_id"] != user["id"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permiso para confirmar este pedido.",
        )

    if order["status"] == "paid" and is_report_unlocked(user["id"], order["assistant_session_id"]):
        return {
            "unlocked": True,
            "assistant_session_id": order["assistant_session_id"],
            "order_id": order["id"],
            "status": "paid",
        }

    settings = get_settings()
    if not settings.stripe_secret_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Pasarela de pago Stripe no configurada en el servidor.",
        )

    stripe_session_id = _non_empty_str(order.get("stripe_session_id")) or _non_empty_str(payload.stripe_session_id)
    if not stripe_session_id:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Pago no confirmado",
        )

    try:
        stripe_resp = stripe_client.get(
            f"/v1/checkout/sessions/{stripe_session_id}",
            headers={"Authorization": f"Bearer {settings.stripe_secret_key}"},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Error de comunicación con Stripe al verificar el pago.",
        ) from exc

    if stripe_resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Stripe no pudo verificar la sesión de pago.",
        )

    try:
        stripe_data = stripe_resp.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Respuesta JSON inválida de Stripe Checkout.",
        ) from exc
    if not isinstance(stripe_data, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Respuesta inválida de Stripe Checkout.",
        )
    payment_status = stripe_data.get("payment_status")
    is_paid = payment_status == "paid" and _matches_order_amount_and_currency(
        order,
        amount_val=stripe_data.get("amount_total"),
        currency_val=stripe_data.get("currency"),
    )
    if not is_paid:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Pago no confirmado",
        )

    payment_intent_id = stripe_data.get("payment_intent")
    if isinstance(payment_intent_id, dict):
        payment_intent_id = payment_intent_id.get("id")
    payment_intent_id = _non_empty_str(payment_intent_id)

    mark_payment_order_paid(order["id"], stripe_payment_intent_id=payment_intent_id)
    unlock_report(
        user_id=user["id"],
        assistant_session_id=order["assistant_session_id"],
        payment_order_id=order["id"],
    )

    return {
        "unlocked": True,
        "assistant_session_id": order["assistant_session_id"],
        "order_id": order["id"],
        "status": "paid",
    }


@router.post("/webhook", status_code=status.HTTP_200_OK)
async def stripe_webhook(request: Request):
    settings = get_settings()
    if not settings.stripe_webhook_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook de Stripe no configurado en el servidor.",
        )

    raw_body = await request.body()
    sig_header = request.headers.get("stripe-signature")
    if not verify_stripe_signature(raw_body, sig_header, settings.stripe_webhook_secret):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Firma Stripe-Signature inválida o expirada.",
        )

    try:
        event = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload JSON inválido en webhook de Stripe.",
        ) from exc

    if not isinstance(event, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload JSON inválido en webhook de Stripe.",
        )

    raw_type = event.get("type", "")
    event_type = raw_type if isinstance(raw_type, str) else ""

    raw_data = event.get("data")
    if raw_data is not None and not isinstance(raw_data, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Estructura de evento inválida en webhook de Stripe.",
        )
    data_dict = raw_data or {}

    raw_obj = data_dict.get("object")
    if raw_obj is not None and not isinstance(raw_obj, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Estructura de evento inválida en webhook de Stripe.",
        )
    obj = raw_obj or {}

    raw_metadata = obj.get("metadata")
    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}

    unlocked = False
    if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        payment_status = obj.get("payment_status")
        if payment_status == "paid":
            order = None
            stripe_session_id = _non_empty_str(obj.get("id"))
            if stripe_session_id:
                order = get_payment_order_by_stripe_session(stripe_session_id)
            if order is None:
                order_id = _non_empty_str(obj.get("client_reference_id")) or _non_empty_str(
                    metadata.get("order_id")
                )
                if order_id:
                    order = get_payment_order_by_id(order_id)
            if order is not None and _matches_order_amount_and_currency(
                order,
                amount_val=obj.get("amount_total"),
                currency_val=obj.get("currency"),
            ):
                pi_id = obj.get("payment_intent")
                if isinstance(pi_id, dict):
                    pi_id = pi_id.get("id")
                pi_id = _non_empty_str(pi_id)
                mark_payment_order_paid(order["id"], stripe_payment_intent_id=pi_id)
                unlock_report(
                    user_id=order["user_id"],
                    assistant_session_id=order["assistant_session_id"],
                    payment_order_id=order["id"],
                )
                unlocked = True
    elif event_type == "payment_intent.succeeded":
        pi_status = obj.get("status")
        if pi_status is None or pi_status == "succeeded":
            order = None
            meta_order_id = _non_empty_str(metadata.get("order_id"))
            if meta_order_id:
                order = get_payment_order_by_id(meta_order_id)
            pi_obj_id = _non_empty_str(obj.get("id"))
            if order is None and pi_obj_id:
                order = get_payment_order_by_intent(pi_obj_id)
            amount_val = obj.get("amount_received") if obj.get("amount_received") is not None else obj.get("amount")
            if order is not None and _matches_order_amount_and_currency(
                order,
                amount_val=amount_val,
                currency_val=obj.get("currency"),
            ):
                mark_payment_order_paid(order["id"], stripe_payment_intent_id=pi_obj_id)
                unlock_report(
                    user_id=order["user_id"],
                    assistant_session_id=order["assistant_session_id"],
                    payment_order_id=order["id"],
                )
                unlocked = True

    return {"received": True, "unlocked": unlocked}


@router.get("/status/{session_id}", status_code=status.HTTP_200_OK)
def payment_status(session_id: str, user: dict = Depends(get_current_user)):
    _check_session_access(session_id, user["id"], claim_anonymous=False)
    settings = get_settings()
    return {
        "session_id": session_id,
        "unlocked": is_report_unlocked(user["id"], session_id),
        "amount_cents": settings.report_price_cents,
        "currency": settings.report_currency,
    }
