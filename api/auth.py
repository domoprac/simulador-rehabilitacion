from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from api.config import get_settings
from api.ratelimit import check_rate_limit
from api.db import (
    create_auth_session,
    create_user,
    get_active_session_user,
    get_user_by_email,
    revoke_auth_session,
    utc_now_iso,
)

SESSION_COOKIE_NAME = "simulador_session"
_EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _normalize_and_validate_email(raw: str) -> str:
    cleaned = raw.strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_REGEX.match(cleaned):
        raise ValueError("Correo electrónico no válido.")
    return cleaned


class RegisterRequest(BaseModel):
    email: str
    password: str = Field(..., min_length=8, max_length=128)
    nombre: str = Field(default="", max_length=120)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("La contraseña no puede estar compuesta únicamente por espacios.")
        return value


class LoginRequest(BaseModel):
    email: str
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("La contraseña no puede estar compuesta únicamente por espacios.")
        return value


class UserPublic(BaseModel):
    id: str
    email: str
    nombre: str


class AuthResponse(BaseModel):
    user: UserPublic
    access_token: str
    token_type: Literal["bearer"] = "bearer"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, n_str, r_str, p_str, salt_hex, hash_hex = stored_hash.split("$")
        if algo != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_str),
            r=int(r_str),
            p=int(p_str),
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except (ValueError, TypeError):
        return False


def hash_session_token(raw_token: str, auth_secret: str) -> str:
    return hmac.new(
        auth_secret.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _set_session_cookie(response: Response, token: str, request: Request) -> None:
    settings = get_settings()
    is_secure = (
        request.url.scheme == "https"
        or settings.app_base_url.startswith("https://")
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
        max_age=settings.session_ttl_hours * 3600,
        secure=is_secure,
    )


def _extract_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization") or request.headers.get("authorization")
    if auth_header:
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return None


def _issue_session_for_user(user: dict, response: Response, request: Request) -> AuthResponse:
    settings = get_settings()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_session_token(raw_token, settings.auth_secret)
    expires_at = (
        datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours)
    ).isoformat()
    create_auth_session(token_hash=token_hash, user_id=user["id"], expires_at=expires_at)
    _set_session_cookie(response, raw_token, request)
    return AuthResponse(
        user=UserPublic(id=user["id"], email=user["email"], nombre=user["nombre"]),
        access_token=raw_token,
        token_type="bearer",
    )


def get_optional_user(request: Request) -> dict | None:
    raw_token = _extract_token(request)
    if not raw_token:
        return None
    settings = get_settings()
    token_hash = hash_session_token(raw_token, settings.auth_secret)
    return get_active_session_user(token_hash, utc_now_iso())


def get_current_user(user: dict | None = Depends(get_optional_user)) -> dict:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticación requerida.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request, response: Response):
    check_rate_limit(request, "auth_register", max_requests=10, window_seconds=60)
    if get_user_by_email(payload.email) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe una cuenta registrada con ese correo electrónico.",
        )
    user_id = str(uuid4())
    password_hash = hash_password(payload.password)
    try:
        user = create_user(
            user_id=user_id,
            email=payload.email,
            nombre=payload.nombre,
            password_hash=password_hash,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe una cuenta registrada con ese correo electrónico.",
        ) from exc

    return _issue_session_for_user(user, response, request)


@router.post("/login", response_model=AuthResponse, status_code=status.HTTP_200_OK)
def login(payload: LoginRequest, request: Request, response: Response):
    check_rate_limit(request, "auth_login", max_requests=20, window_seconds=60)
    user = get_user_by_email(payload.email)
    if user is None or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales inválidas.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _issue_session_for_user(user, response, request)


@router.post("/logout", status_code=status.HTTP_200_OK)
def logout(request: Request, response: Response):
    raw_token = _extract_token(request)
    if raw_token:
        settings = get_settings()
        token_hash = hash_session_token(raw_token, settings.auth_secret)
        revoke_auth_session(token_hash)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me", response_model=UserPublic, status_code=status.HTTP_200_OK)
def me(user: dict = Depends(get_current_user)):
    return UserPublic(id=user["id"], email=user["email"], nombre=user["nombre"])
