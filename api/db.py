from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from api.config import get_settings

_DB_LOCK = globals().get("_DB_LOCK") or threading.RLock()
_INITIALIZED_PATHS: set[Path] = (
    globals().get("_INITIALIZED_PATHS")
    if isinstance(globals().get("_INITIALIZED_PATHS"), set)
    else set()
)
_UNSET = globals().get("_UNSET") or object()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    nombre TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user_id ON auth_sessions(user_id);

CREATE TABLE IF NOT EXISTS assistant_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT '',
    params_json TEXT NOT NULL DEFAULT '{}',
    catastro_json TEXT,
    last_estimate_json TEXT,
    last_optimize_json TEXT,
    last_intent TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assistant_sessions_user_id ON assistant_sessions(user_id);

CREATE TABLE IF NOT EXISTS assistant_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES assistant_sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assistant_messages_session_id ON assistant_messages(session_id, id);

CREATE TABLE IF NOT EXISTS payment_orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    assistant_session_id TEXT NOT NULL REFERENCES assistant_sessions(id) ON DELETE CASCADE,
    stripe_session_id TEXT UNIQUE,
    stripe_payment_intent_id TEXT,
    amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    checkout_url TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    paid_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_payment_orders_user_id ON payment_orders(user_id);
CREATE INDEX IF NOT EXISTS idx_payment_orders_assistant_session_id ON payment_orders(assistant_session_id);

CREATE TABLE IF NOT EXISTS unlocked_reports (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    assistant_session_id TEXT NOT NULL REFERENCES assistant_sessions(id) ON DELETE CASCADE,
    payment_order_id TEXT REFERENCES payment_orders(id) ON DELETE SET NULL,
    unlocked_at TEXT NOT NULL,
    UNIQUE(user_id, assistant_session_id)
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(db_path: Path | None = None) -> Path:
    target = (db_path or get_settings().database_path).resolve()
    with _DB_LOCK:
        conn = _connect(target)
        try:
            conn.executescript(SCHEMA_SQL)
            conn.commit()
            _INITIALIZED_PATHS.add(target)
        finally:
            conn.close()
    return target


@contextmanager
def get_connection(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    target = (db_path or get_settings().database_path).resolve()
    with _DB_LOCK:
        if target not in _INITIALIZED_PATHS or not target.exists() or target.stat().st_size == 0:
            init_db(target)
        conn = _connect(target)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _parse_json(raw: str | None, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _dump_json(value: Any, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def _row_to_assistant_session(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["params"] = _parse_json(data.get("params_json"), default={}) or {}
    data["catastro"] = _parse_json(data.get("catastro_json"), default=None)
    data["last_estimate"] = _parse_json(data.get("last_estimate_json"), default=None)
    data["last_optimize"] = _parse_json(data.get("last_optimize_json"), default=None)
    return data


def _row_to_assistant_message(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["metadata"] = _parse_json(data.get("metadata_json"), default={}) or {}
    return data


# --- Users ---

def create_user(user_id: str, email: str, nombre: str, password_hash: str) -> dict[str, Any]:
    now = utc_now_iso()
    normalized_email = email.strip().lower()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, email, nombre, password_hash, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, normalized_email, nombre.strip(), password_hash, now, now),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row)  # type: ignore[arg-type]


def get_user_by_email(email: str) -> dict[str, Any] | None:
    normalized_email = email.strip().lower()
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (normalized_email,)).fetchone()
    return dict(row) if row is not None else None


def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row is not None else None


# --- Auth Sessions ---

def create_auth_session(token_hash: str, user_id: str, expires_at: str) -> dict[str, Any]:
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at, revoked_at)
            VALUES (?, ?, ?, ?, NULL)
            """,
            (token_hash, user_id, now, expires_at),
        )
        row = conn.execute("SELECT * FROM auth_sessions WHERE token_hash = ?", (token_hash,)).fetchone()
    return dict(row)  # type: ignore[arg-type]


def get_active_session_user(token_hash: str, now_iso: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.email, u.nombre, u.created_at, u.updated_at, s.expires_at
            FROM auth_sessions AS s
            JOIN users AS u ON u.id = s.user_id
            WHERE s.token_hash = ?
              AND s.revoked_at IS NULL
              AND s.expires_at > ?
            """,
            (token_hash, now_iso),
        ).fetchone()
    if row is None:
        return None
    # Extra comparison using parsed datetimes to avoid lexical timezone mismatches.
    try:
        exp_dt = datetime.fromisoformat(row["expires_at"])
        now_dt = datetime.fromisoformat(now_iso)
        if exp_dt <= now_dt:
            return None
    except ValueError:
        return None
    return {
        "id": row["id"],
        "email": row["email"],
        "nombre": row["nombre"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def revoke_auth_session(token_hash: str) -> bool:
    now = utc_now_iso()
    with get_connection() as conn:
        cur = conn.execute(
            """
            UPDATE auth_sessions
            SET revoked_at = ?
            WHERE token_hash = ? AND revoked_at IS NULL
            """,
            (now, token_hash),
        )
    return cur.rowcount > 0


# --- Assistant Sessions & Messages (M1 ownership + M2 foundation) ---

def create_assistant_session(
    session_id: str | None = None,
    user_id: str | None = None,
    title: str = "",
    params: dict[str, Any] | None = None,
    catastro: dict[str, Any] | None = None,
    last_estimate: dict[str, Any] | None = None,
    last_optimize: dict[str, Any] | None = None,
    last_intent: str | None = None,
) -> dict[str, Any]:
    sid = session_id or str(uuid4())
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO assistant_sessions (
                id, user_id, title, params_json, catastro_json,
                last_estimate_json, last_optimize_json, last_intent,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                user_id,
                title,
                _dump_json(params or {}),
                _dump_json(catastro, allow_none=True),
                _dump_json(last_estimate, allow_none=True),
                _dump_json(last_optimize, allow_none=True),
                last_intent,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM assistant_sessions WHERE id = ?", (sid,)).fetchone()
    return _row_to_assistant_session(row)  # type: ignore[arg-type]


def get_assistant_session(session_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM assistant_sessions WHERE id = ?", (session_id,)).fetchone()
    return _row_to_assistant_session(row) if row is not None else None


def update_assistant_session(
    session_id: str,
    *,
    user_id: Any = _UNSET,
    title: Any = _UNSET,
    params: Any = _UNSET,
    catastro: Any = _UNSET,
    last_estimate: Any = _UNSET,
    last_optimize: Any = _UNSET,
    last_intent: Any = _UNSET,
) -> dict[str, Any] | None:
    assignments: list[str] = []
    values: list[Any] = []

    if user_id is not _UNSET:
        assignments.append("user_id = ?")
        values.append(user_id)
    if title is not _UNSET:
        assignments.append("title = ?")
        values.append(title)
    if params is not _UNSET:
        assignments.append("params_json = ?")
        values.append(_dump_json(params or {}))
    if catastro is not _UNSET:
        assignments.append("catastro_json = ?")
        values.append(_dump_json(catastro, allow_none=True))
    if last_estimate is not _UNSET:
        assignments.append("last_estimate_json = ?")
        values.append(_dump_json(last_estimate, allow_none=True))
    if last_optimize is not _UNSET:
        assignments.append("last_optimize_json = ?")
        values.append(_dump_json(last_optimize, allow_none=True))
    if last_intent is not _UNSET:
        assignments.append("last_intent = ?")
        values.append(last_intent)

    if not assignments:
        return get_assistant_session(session_id)

    assignments.append("updated_at = ?")
    values.append(utc_now_iso())
    values.append(session_id)

    with get_connection() as conn:
        conn.execute(
            f"UPDATE assistant_sessions SET {', '.join(assignments)} WHERE id = ?",
            values,
        )
        row = conn.execute("SELECT * FROM assistant_sessions WHERE id = ?", (session_id,)).fetchone()
    return _row_to_assistant_session(row) if row is not None else None


def bind_assistant_session_user(session_id: str, user_id: str) -> bool:
    """Asocia una sesión anónima al usuario autenticado si aún no tiene propietario."""
    now = utc_now_iso()
    with get_connection() as conn:
        row = conn.execute("SELECT user_id FROM assistant_sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            return False
        current_owner = row["user_id"]
        if current_owner is not None:
            return current_owner == user_id
        conn.execute(
            "UPDATE assistant_sessions SET user_id = ?, updated_at = ? WHERE id = ? AND user_id IS NULL",
            (user_id, now, session_id),
        )
    return True


def add_assistant_message(
    session_id: str,
    role: str,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO assistant_messages (session_id, role, content, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_id, role, content, _dump_json(metadata or {}), now),
        )
        row = conn.execute("SELECT * FROM assistant_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_assistant_message(row)  # type: ignore[arg-type]


def list_assistant_messages(session_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM assistant_messages WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    return [_row_to_assistant_message(row) for row in rows]


# --- Payment Orders & Unlocked Reports ---

def create_payment_order(
    order_id: str,
    user_id: str,
    assistant_session_id: str,
    amount_cents: int,
    currency: str,
    *,
    stripe_session_id: str | None = None,
    stripe_payment_intent_id: str | None = None,
    status: str = "pending",
    checkout_url: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO payment_orders (
                id, user_id, assistant_session_id, stripe_session_id,
                stripe_payment_intent_id, amount_cents, currency, status,
                checkout_url, created_at, updated_at, paid_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                order_id,
                user_id,
                assistant_session_id,
                stripe_session_id,
                stripe_payment_intent_id,
                amount_cents,
                currency,
                status,
                checkout_url,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM payment_orders WHERE id = ?", (order_id,)).fetchone()
    return dict(row)  # type: ignore[arg-type]


def get_payment_order_by_id(order_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM payment_orders WHERE id = ?", (order_id,)).fetchone()
    return dict(row) if row is not None else None


def get_payment_order_by_stripe_session(stripe_session_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM payment_orders WHERE stripe_session_id = ?",
            (stripe_session_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def get_payment_order_by_intent(payment_intent_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM payment_orders WHERE stripe_payment_intent_id = ?",
            (payment_intent_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def mark_payment_order_paid(
    order_id: str,
    stripe_payment_intent_id: str | None = None,
) -> dict[str, Any] | None:
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE payment_orders
            SET status = 'paid',
                stripe_payment_intent_id = COALESCE(?, stripe_payment_intent_id),
                paid_at = COALESCE(paid_at, ?),
                updated_at = ?
            WHERE id = ?
            """,
            (stripe_payment_intent_id, now, now, order_id),
        )
        row = conn.execute("SELECT * FROM payment_orders WHERE id = ?", (order_id,)).fetchone()
    return dict(row) if row is not None else None


def unlock_report(
    user_id: str,
    assistant_session_id: str,
    payment_order_id: str | None = None,
) -> bool:
    now = utc_now_iso()
    unlock_id = str(uuid4())
    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO unlocked_reports (
                id, user_id, assistant_session_id, payment_order_id, unlocked_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (unlock_id, user_id, assistant_session_id, payment_order_id, now),
        )
    return cur.rowcount > 0


def is_report_unlocked(user_id: str, assistant_session_id: str) -> bool:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM unlocked_reports
            WHERE user_id = ? AND assistant_session_id = ?
            LIMIT 1
            """,
            (user_id, assistant_session_id),
        ).fetchone()
    return row is not None
