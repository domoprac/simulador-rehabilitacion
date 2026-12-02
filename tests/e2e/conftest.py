from __future__ import annotations

import contextlib
import hashlib
import hmac
import importlib
import io
import json
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError

import httpx
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_AUTH_SECRET = "e2e-test-auth-secret-32bytes-minimum!"
DEFAULT_STRIPE_KEY = "sk_test_e2e_mock_key"
DEFAULT_WEBHOOK_SECRET = "whsec_e2e_mock_webhook_secret"

RELOAD_ORDER = (
    "api.config",
    "api.db",
    "api.auth",
    "api.payments",
    "simulador.catastro",
    "simulador.assistant",
    "api.assistant",
    "api.main",
)

LOOPBACK_HOSTS = {"", "testserver", "localhost", "127.0.0.1", "::1"}


def sign_stripe_webhook(
    payload_bytes: bytes,
    secret: str = DEFAULT_WEBHOOK_SECRET,
    timestamp: int | None = None,
) -> str:
    """Build an authentic Stripe-Signature header (`t=...,v1=...`) using HMAC-SHA256."""
    ts = str(timestamp if timestamp is not None else int(time.time()))
    signed_payload = f"{ts}.".encode("utf-8") + payload_bytes
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def _parse_stripe_payload(raw_body: bytes, content_type: str) -> dict[str, Any]:
    text = raw_body.decode("utf-8", errors="replace")
    if "application/json" in (content_type or "").lower():
        data = json.loads(text) if text.strip() else {}
        line_items = data.get("line_items") or []
        unit_amount = None
        currency = data.get("currency")
        quantity = 1
        if isinstance(line_items, list) and line_items:
            first = line_items[0] or {}
            price_data = first.get("price_data") or {}
            unit_amount = price_data.get("unit_amount", first.get("unit_amount"))
            currency = price_data.get("currency", currency)
            quantity = int(first.get("quantity", 1) or 1)
        if unit_amount is None:
            unit_amount = data.get("amount_total", data.get("unit_amount", data.get("amount", 0)))
        amount_total = int(unit_amount or 0) * quantity
        return {
            "amount_total": amount_total,
            "currency": str(currency or "eur").lower(),
            "metadata": dict(data.get("metadata") or {}),
            "success_url": data.get("success_url"),
            "cancel_url": data.get("cancel_url"),
            "raw": data,
        }

    # application/x-www-form-urlencoded (standard Stripe REST API format)
    parsed = urllib.parse.parse_qs(text, keep_blank_values=True)
    flat = {k: v[-1] if v else "" for k, v in parsed.items()}

    unit_amount_str = (
        flat.get("line_items[0][price_data][unit_amount]")
        or flat.get("unit_amount")
        or flat.get("amount_total")
        or flat.get("amount")
        or "0"
    )
    qty_str = flat.get("line_items[0][quantity]") or flat.get("quantity") or "1"
    currency = (
        flat.get("line_items[0][price_data][currency]")
        or flat.get("currency")
        or "eur"
    )
    metadata: dict[str, str] = {}
    for k, val in flat.items():
        m = re.match(r"^metadata\[(.+)\]$", k)
        if m:
            metadata[m.group(1)] = val

    return {
        "amount_total": int(float(unit_amount_str)) * int(float(qty_str)),
        "currency": str(currency).lower(),
        "metadata": metadata,
        "success_url": flat.get("success_url"),
        "cancel_url": flat.get("cancel_url"),
        "raw": flat,
    }


class MockStripeServer:
    """In-process stateful Stripe Checkout mock supporting both HTTP & httpx interception."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.sessions: dict[str, dict[str, Any]] = {}
        self.created_sessions: list[dict[str, Any]] = []
        self.forced_error_status: int | None = None
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port: int = 0

    def start(self) -> None:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                status, payload = parent.handle_request(
                    "POST",
                    self.path,
                    raw,
                    self.headers.get("Content-Type", ""),
                )
                self._send_json(status, payload)

            def do_GET(self) -> None:
                status, payload = parent.handle_request("GET", self.path, b"", "")
                self._send_json(status, payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def reset(self) -> None:
        with self._lock:
            self.sessions.clear()
            self.created_sessions.clear()
            self.forced_error_status = None

    def force_error(self, status_code: int | None = 502) -> None:
        with self._lock:
            self.forced_error_status = status_code

    def mark_paid(self, cs_id: str) -> dict[str, Any]:
        with self._lock:
            sess = self.sessions[cs_id]
            sess["payment_status"] = "paid"
            sess["status"] = "complete"
            return dict(sess)

    def handle_request(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        content_type: str,
    ) -> tuple[int, dict[str, Any]]:
        clean_path = urllib.parse.urlsplit(path).path.rstrip("/")
        with self._lock:
            if method == "POST" and clean_path in ("/v1/checkout/sessions", "/checkout/sessions"):
                if self.forced_error_status is not None:
                    return self.forced_error_status, {
                        "error": {
                            "type": "api_error",
                            "message": f"Mock Stripe forced HTTP {self.forced_error_status}",
                        }
                    }
                parsed = _parse_stripe_payload(raw_body, content_type)
                cs_id = f"cs_test_{uuid.uuid4().hex[:16]}"
                pi_id = f"pi_test_{uuid.uuid4().hex[:16]}"
                session_obj = {
                    "id": cs_id,
                    "object": "checkout.session",
                    "url": f"https://checkout.stripe.com/c/pay/{cs_id}",
                    "payment_status": "unpaid",
                    "status": "open",
                    "amount_total": parsed["amount_total"],
                    "currency": parsed["currency"],
                    "metadata": parsed["metadata"],
                    "payment_intent": pi_id,
                    "success_url": parsed["success_url"],
                    "cancel_url": parsed["cancel_url"],
                }
                self.sessions[cs_id] = session_obj
                self.created_sessions.append({**session_obj, "request_raw": parsed["raw"]})
                return 200, dict(session_obj)

            m = re.match(r"^/(?:v1/)?checkout/sessions/([^/]+)$", clean_path)
            if method == "GET" and m:
                cs_id = m.group(1)
                sess = self.sessions.get(cs_id)
                if sess is None:
                    return 404, {"error": {"type": "invalid_request_error", "message": "No such session"}}
                return 200, dict(sess)

            return 404, {"error": {"type": "invalid_request_error", "message": f"Unsupported mock route: {method} {clean_path}"}}

    def handle_httpx_request(self, request: httpx.Request) -> httpx.Response:
        status, payload = self.handle_request(
            request.method.upper(),
            request.url.raw_path.decode("ascii", errors="ignore"),
            request.content or b"",
            request.headers.get("content-type", ""),
        )
        return httpx.Response(
            status_code=status,
            json=payload,
            headers={"Content-Type": "application/json"},
            request=request,
        )


def _build_sec_ok_xml(
    referencia: str,
    superficie_m2: float | None = 142.0,
    uso: str = "Residencial",
    municipio: str = "SANTACARA",
    provincia: str = "NAVARRA",
) -> str:
    ref = re.sub(r"\s+", "", referencia.upper())
    pc1 = ref[:7]
    pc2 = ref[7:14]
    car = ref[14:18] if len(ref) >= 18 else "0001"
    cc1 = ref[18:19] if len(ref) >= 19 else "W"
    cc2 = ref[19:20] if len(ref) >= 20 else "X"
    sfc_val = int(round(superficie_m2)) if superficie_m2 is not None and float(superficie_m2).is_integer() else superficie_m2
    sfc_xml = f"<sfc>{sfc_val}</sfc>" if superficie_m2 is not None else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<consulta_dnp xmlns="http://www.catastro.meh.es/">'
        "<control><cudnp>1</cudnp></control>"
        "<bico><bi>"
        f"<idbi><rc><pc1>{pc1}</pc1><pc2>{pc2}</pc2><car>{car}</car><cc1>{cc1}</cc1><cc2>{cc2}</cc2></rc></idbi>"
        f"<dt><np>{provincia}</np><nm>{municipio}</nm></dt>"
        f"<debi><luso>{uso}</luso>{sfc_xml}</debi>"
        "</bi></bico>"
        "</consulta_dnp>"
    )


def _build_sec_not_found_xml(message: str = "LA REFERENCIA CATASTRAL NO EXISTE") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<consulta_dnp xmlns="http://www.catastro.meh.es/">'
        f"<lerr><err><cod>43</cod><des>{message}</des></err></lerr>"
        "</consulta_dnp>"
    )


def _build_navarra_html(superficie_str: str = "135,50 m²") -> str:
    return (
        "<!DOCTYPE html><html><body>"
        "<table><tr><td>Superficie Construida</td>"
        f"<td>{superficie_str}</td></tr></table>"
        "</body></html>"
    )


class MockCatastro:
    """Configurable offline responder for Navarra Tracasa & Spanish SEC OVC Catastro."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.navarra_by_key: dict[tuple[int, int, int], dict[str, Any]] = {}
        self.default_navarra: dict[str, Any] = {
            "status_code": 200,
            "html": _build_navarra_html("135,50 m²"),
            "exc": None,
        }
        self.sec_by_ref: dict[str, dict[str, Any]] = {}
        self.default_sec: dict[str, Any] = {
            "status_code": 200,
            "superficie_m2": 142.0,
            "uso": "Residencial",
            "municipio": "SANTACARA",
            "provincia": "NAVARRA",
            "encontrado": True,
            "xml": None,
            "exc": None,
        }
        self.calls: list[str] = []

    def set_navarra(
        self,
        municipio: int,
        poligono: int,
        parcela: int,
        *,
        superficie_str: str | None = None,
        html: str | None = None,
        status_code: int = 200,
        exc: Exception | None = None,
    ) -> None:
        if html is None and superficie_str is not None:
            html = _build_navarra_html(superficie_str)
        elif html is None:
            html = "<html><body><p>Sin datos catastrales</p></body></html>"
        self.navarra_by_key[(int(municipio), int(poligono), int(parcela))] = {
            "status_code": status_code,
            "html": html,
            "exc": exc,
        }

    def set_default_navarra(
        self,
        *,
        superficie_str: str | None = None,
        html: str | None = None,
        status_code: int = 200,
        exc: Exception | None = None,
    ) -> None:
        if html is None and superficie_str is not None:
            html = _build_navarra_html(superficie_str)
        self.default_navarra = {
            "status_code": status_code,
            "html": html if html is not None else "<html><body></body></html>",
            "exc": exc,
        }

    def set_sec(
        self,
        referencia: str,
        *,
        superficie_m2: float | None = 142.0,
        uso: str = "Residencial",
        municipio: str = "SANTACARA",
        provincia: str = "NAVARRA",
        encontrado: bool = True,
        xml: str | None = None,
        status_code: int = 200,
        exc: Exception | None = None,
    ) -> None:
        key = re.sub(r"\s+", "", referencia.upper())
        self.sec_by_ref[key] = {
            "status_code": status_code,
            "superficie_m2": superficie_m2,
            "uso": uso,
            "municipio": municipio,
            "provincia": provincia,
            "encontrado": encontrado,
            "xml": xml,
            "exc": exc,
        }

    def set_default_sec(
        self,
        *,
        superficie_m2: float | None = 142.0,
        uso: str = "Residencial",
        municipio: str = "SANTACARA",
        provincia: str = "NAVARRA",
        encontrado: bool = True,
        xml: str | None = None,
        status_code: int = 200,
        exc: Exception | None = None,
    ) -> None:
        self.default_sec = {
            "status_code": status_code,
            "superficie_m2": superficie_m2,
            "uso": uso,
            "municipio": municipio,
            "provincia": provincia,
            "encontrado": encontrado,
            "xml": xml,
            "exc": exc,
        }

    def resolve_navarra(self, url_str: str) -> tuple[int, str]:
        self.calls.append(url_str)
        parsed = urllib.parse.urlsplit(url_str)
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            key = (int(qs.get("C", ["0"])[0]), int(qs.get("PO", ["0"])[0]), int(qs.get("PA", ["0"])[0]))
        except ValueError:
            key = (0, 0, 0)
        cfg = self.navarra_by_key.get(key, self.default_navarra)
        if cfg.get("exc") is not None:
            raise cfg["exc"]
        return int(cfg["status_code"]), str(cfg["html"])

    def resolve_sec(self, url_str: str) -> tuple[int, str]:
        self.calls.append(url_str)
        parsed = urllib.parse.urlsplit(url_str)
        qs = {k.lower(): v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items() if v}
        ref = qs.get("rc") or qs.get("refcat") or qs.get("referencia") or qs.get("ref") or "9872023VH5797S0001WX"
        clean_ref = re.sub(r"\s+", "", ref.upper())
        cfg = self.sec_by_ref.get(clean_ref) or self.sec_by_ref.get(clean_ref[:14]) or self.default_sec
        if cfg.get("exc") is not None:
            raise cfg["exc"]
        status = int(cfg["status_code"])
        if cfg.get("xml") is not None:
            return status, str(cfg["xml"])
        if not cfg.get("encontrado", True):
            return status, _build_sec_not_found_xml()
        return status, _build_sec_ok_xml(
            clean_ref,
            superficie_m2=cfg.get("superficie_m2"),
            uso=cfg.get("uso", "Residencial"),
            municipio=cfg.get("municipio", "SANTACARA"),
            provincia=cfg.get("provincia", "NAVARRA"),
        )

    def handle_navarra_httpx(self, request: httpx.Request) -> httpx.Response:
        status, html = self.resolve_navarra(str(request.url))
        return httpx.Response(
            status_code=status,
            text=html,
            headers={"Content-Type": "text/html; charset=utf-8"},
            request=request,
        )

    def handle_sec_httpx(self, request: httpx.Request) -> httpx.Response:
        status, xml = self.resolve_sec(str(request.url))
        return httpx.Response(
            status_code=status,
            text=xml,
            headers={"Content-Type": "application/xml; charset=utf-8"},
            request=request,
        )


@pytest.fixture(scope="session")
def mock_stripe_server() -> MockStripeServer:
    srv = MockStripeServer()
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture
def mock_catastro() -> MockCatastro:
    return MockCatastro()


@pytest.fixture(autouse=True)
def _offline_network_guard(
    monkeypatch: pytest.MonkeyPatch,
    mock_stripe_server: MockStripeServer,
    mock_catastro: MockCatastro,
) -> None:
    """Reset Stripe/Catastro mocks per test and block any real external network calls."""
    mock_stripe_server.reset()
    mock_catastro.reset()

    orig_send = httpx.Client.send
    orig_async_send = httpx.AsyncClient.send
    orig_urlopen = urllib.request.urlopen

    def _guarded_send(self: httpx.Client, request: httpx.Request, *args: Any, **kwargs: Any) -> httpx.Response:
        host = (request.url.host or "").lower()
        if host in LOOPBACK_HOSTS:
            return orig_send(self, request, *args, **kwargs)
        if host == "api.stripe.com":
            return mock_stripe_server.handle_httpx_request(request)
        if host == "catastro.navarra.es":
            return mock_catastro.handle_navarra_httpx(request)
        if host == "ovc.catastro.meh.es" or host.endswith(".catastro.meh.es"):
            return mock_catastro.handle_sec_httpx(request)
        raise AssertionError(f"Unexpected external network call in offline E2E suite: {request.url}")

    async def _guarded_async_send(
        self: httpx.AsyncClient, request: httpx.Request, *args: Any, **kwargs: Any
    ) -> httpx.Response:
        host = (request.url.host or "").lower()
        if host in LOOPBACK_HOSTS:
            return await orig_async_send(self, request, *args, **kwargs)
        if host == "api.stripe.com":
            return mock_stripe_server.handle_httpx_request(request)
        if host == "catastro.navarra.es":
            return mock_catastro.handle_navarra_httpx(request)
        if host == "ovc.catastro.meh.es" or host.endswith(".catastro.meh.es"):
            return mock_catastro.handle_sec_httpx(request)
        raise AssertionError(f"Unexpected external async network call in offline E2E suite: {request.url}")

    class _MockHTTPResponse(io.BytesIO):
        def __init__(self, body: bytes, status: int = 200, headers: dict[str, str] | None = None) -> None:
            super().__init__(body)
            self.status = status
            self.code = status
            self.headers = headers or {}

        def getcode(self) -> int:
            return self.status

        def __enter__(self) -> "_MockHTTPResponse":
            return self

        def __exit__(self, *args: Any) -> None:
            self.close()

    def _guarded_urlopen(url: Any, *args: Any, **kwargs: Any) -> Any:
        url_str = url.full_url if hasattr(url, "full_url") else str(url)
        parsed = urllib.parse.urlsplit(url_str)
        host = (parsed.hostname or "").lower()
        if host in LOOPBACK_HOSTS:
            return orig_urlopen(url, *args, **kwargs)
        if host == "catastro.navarra.es":
            status, body = mock_catastro.resolve_navarra(url_str)
            if status >= 400:
                raise HTTPError(url_str, status, "Mock HTTP Error", {}, io.BytesIO(body.encode("utf-8")))
            return _MockHTTPResponse(body.encode("utf-8"), status=status)
        if host == "ovc.catastro.meh.es" or host.endswith(".catastro.meh.es"):
            status, body = mock_catastro.resolve_sec(url_str)
            if status >= 400:
                raise HTTPError(url_str, status, "Mock HTTP Error", {}, io.BytesIO(body.encode("utf-8")))
            return _MockHTTPResponse(body.encode("utf-8"), status=status)
        raise AssertionError(f"Unexpected external urllib call in offline E2E suite: {url_str}")

    monkeypatch.setattr(httpx.Client, "send", _guarded_send)
    monkeypatch.setattr(httpx.AsyncClient, "send", _guarded_async_send)
    monkeypatch.setattr(urllib.request, "urlopen", _guarded_urlopen)


@pytest.fixture
def make_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_stripe_server: MockStripeServer,
) -> Callable[[dict[str, str | None] | None], TestClient]:
    """Factory creating isolated FastAPI TestClients backed by tmp_path SQLite & mock env."""
    stack = contextlib.ExitStack()
    default_db = str(tmp_path / "e2e_test.db")

    def _factory(env_overrides: dict[str, str | None] | None = None) -> TestClient:
        env: dict[str, str | None] = {
            "DATABASE_PATH": default_db,
            "SIMULADOR_DB_PATH": default_db,
            "GROQ_API_KEY": "",
            "LLM_API_KEY": "",
            "AUTH_SECRET": DEFAULT_AUTH_SECRET,
            "STRIPE_SECRET_KEY": DEFAULT_STRIPE_KEY,
            "STRIPE_WEBHOOK_SECRET": DEFAULT_WEBHOOK_SECRET,
            "STRIPE_API_BASE": mock_stripe_server.base_url,
            "REPORT_PRICE_CENTS": "1900",
            "REPORT_CURRENCY": "eur",
            "APP_BASE_URL": "http://testserver",
        }
        if env_overrides:
            env.update(env_overrides)

        for key, value in env.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)

        for mod_name in RELOAD_ORDER:
            if mod_name in sys.modules:
                importlib.reload(sys.modules[mod_name])
            else:
                try:
                    importlib.import_module(mod_name)
                except ModuleNotFoundError:
                    pass

        api_main = importlib.import_module("api.main")
        tc = stack.enter_context(TestClient(api_main.app))
        return tc

    yield _factory
    stack.close()


@pytest.fixture
def client(make_client: Callable[[dict[str, str] | None], TestClient]) -> TestClient:
    """Default isolated TestClient for each E2E test."""
    return make_client(None)


@pytest.fixture
def sign_webhook() -> Callable[[bytes, str, int | None], str]:
    """Fixture returning the Stripe-Signature HMAC-SHA256 builder."""
    return sign_stripe_webhook
