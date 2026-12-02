from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from api.assistant import router as assistant_router
from api.auth import router as auth_router
from api.db import init_db
from api.payments import router as payments_router
from simulador import get_catalog, get_presets, optimize_scenarios, run_simulation, generate_report
from simulador.catastro import consultar_superficie_navarra, validar_referencia_catastral
from simulador.models import OptimizeResponse, ReportOutput, SimulationInput, SimulationResult

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = BASE_DIR / "web"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Simulador de Rehabilitación",
    description="API de cálculo financiero y optimización de rehabilitación de vivienda.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "Stripe-Signature"],
)


@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

app.include_router(auth_router)
app.include_router(payments_router)
app.include_router(assistant_router)


class ReportRequest(BaseModel):
    input: SimulationInput
    usar_ia: bool = False


@app.get("/", include_in_schema=False)
def serve_index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "simulador-rehabilitacion", "version": "1.0.0"}


@app.get("/api/catalog")
def api_catalog():
    return get_catalog()


@app.get("/api/presets")
def api_presets():
    return {"presets": get_presets()}


@app.post("/api/simulate", response_model=SimulationResult)
def api_simulate(payload: SimulationInput):
    return run_simulation(payload)


@app.post("/api/optimize", response_model=OptimizeResponse)
def api_optimize(payload: SimulationInput):
    return optimize_scenarios(payload)


@app.post("/api/report", response_model=ReportOutput)
def api_report(payload: ReportRequest):
    return generate_report(payload.input, usar_ia=payload.usar_ia)


@app.get("/api/catastro/validar")
def api_validar_catastro(referencia: str = Query(..., min_length=5, max_length=32)):
    return validar_referencia_catastral(referencia)


@app.get("/api/catastro/navarra")
def api_catastro_navarra(
    municipio: int = Query(..., ge=1, le=999),
    poligono: int = Query(..., ge=1, le=9999),
    parcela: int = Query(..., ge=1, le=999999),
):
    return consultar_superficie_navarra(municipio, poligono, parcela)
