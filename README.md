# Simulador de Rehabilitación

**Herramienta de cálculo financiero para optimizar partidas de obra, subvenciones públicas y plazos de amortización en el acondicionamiento de vivienda.**

> **Aplicación en producción (Railway):** https://simulador-rehabilitacion-production.up.railway.app  
> **Análisis sistémico CPS:** [`docs/cps/ANALISIS-SISTEMICO-CPS.md`](docs/cps/ANALISIS-SISTEMICO-CPS.md)  
> **Origen del proyecto:** Evolución generalizada y desacoplada a partir de `domoprac/santacara-presupuestos` (prototipo inicial municipal para Santacara, Navarra).

---

## Qué resuelve

Decidir una rehabilitación de vivienda suele fallar por tres puntos ciegos que este simulador modela de forma integrada:

1. **Separación de inversión elegible vs. habitabilidad:** distingue entre partidas de eficiencia energética (subvencionables y generadoras de ahorro en factura) y partidas de reforma/habitabilidad no elegibles.
2. **Ahorro energético realista y tramos de ayuda:** calcula la reducción combinada de energía primaria no renovable (EPNR) mediante composición multiplicativa —sin sumar porcentajes por encima del 100 %— para determinar los tramos de subvención aplicables (**España General NextGen**, **Municipios Rurales / Reto Demográfico PREE 5000**, **Régimen Foral Navarra** o **Personalizado**), bonos de autoconsumo, **CAEs**, bonificaciones **IBI/ICIO** y deducción **IRPF** (calculada sobre la base real una vez descontadas las subvenciones percibidas).
3. **Liquidez puente y amortización real:** cuantifica el capital que el propietario debe adelantar antes del cobro diferido de las ayudas, modela préstamo con sistema francés y calcula **flujo de caja a 25 años**, **Payback simple**, **Payback descontado**, **VAN** y **TIR**.

---

## Funcionalidades principales

- **Presets configurables:** 4 escenarios de partida listos para explorar (*Vivienda Rural Unifamiliar 120 m²*, *Piso Urbano Bloque 85 m²*, *Unifamiliar Cubierta Soleada 150 m²*, *Reforma Integral + Habitabilidad 110 m²*).
- **Editor en vivo de partidas de obra:** activación/desactivación y ajuste de superficie (`m²`) o coste unitario (`€/m²` / `€`) en partidas de envolvente, climatización, renovables y habitabilidad.
- **Optimizador multi-escenario:** compara automáticamente paquetes alternativos frente a la configuración actual destacando el **óptimo de Payback**, **óptimo de VAN** y **máxima cobertura de subvención**, aplicables con un clic.
- **Informe ejecutivo y checklist administrativo imprimible:** resumen financiero, alertas de liquidez puente, checklist cronológico de trámites (CEE previo, obra, certificado final, IRPF) y exportación/importación de escenarios en JSON.
- **Asistente catastral opcional:** validador de Referencia Catastral estatal (14/20 caracteres) y consulta opcional al Catastro de Navarra para autocompletar superficie construida cuando aplique.

---

## Arquitectura técnica

```text
simulador-rehabilitacion/
├── simulador/                 # Motor determinista puro (sin acoplamiento web)
│   ├── models.py              # Esquemas Pydantic v2 de entrada, salida y escenarios
│   ├── catalog.py             # Catálogo de partidas, zonas climáticas CTE y regímenes
│   ├── engine.py              # Motor energético, fiscal, financiero, VAN/TIR/Payback
│   ├── optimizer.py           # Evaluador y ranking de paquetes de rehabilitación
│   ├── report.py              # Informe ejecutivo determinista + Groq opcional por env
│   └── catastro.py            # Validador catastral estatal + consulta opcional Navarra
├── api/
│   └── main.py                # FastAPI REST + servidor de frontend estático + /health
├── web/                       # Interfaz web responsive (HTML/CSS/JS + Chart.js 4)
├── tests/                     # Suite pytest de motor, optimizador y endpoints API
├── docs/cps/
│   └── ANALISIS-SISTEMICO-CPS.md
├── Dockerfile
├── railway.toml
├── Procfile
└── requirements.txt
```

---

## Ejecución en local

### Requisitos
- Python 3.11+

### Pasos

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
uvicorn api.main:app --reload --port 8000
```

Abre `http://127.0.0.1:8000` en el navegador.

---

## Tests automatizados

```bash
python -m pytest -v
```

La suite valida:
- Cálculo multiplicativo de ahorro energético y salto de letra CEE.
- Separación de partidas elegibles vs. habitabilidad y topes máximos de subvención.
- Regla fiscal real de IRPF (`CAPEX elegible - subvenciones energéticas`).
- Sistema francés de préstamo, liquidez puente, Payback simple/descontado, VAN y TIR.
- Casos límite (`0` partidas activas, `0` ahorro, cobertura ≥ 100 %).
- Optimizador de escenarios y todos los endpoints de la API FastAPI (`200` / `422`).

---

## API REST

| Método | Ruta | Descripción |
| :--- | :--- | :--- |
| `GET` | `/health` | Comprobación de estado para balanceadores y Railway. |
| `GET` | `/api/catalog` | Catálogo de partidas, zonas climáticas CTE y regímenes territoriales. |
| `GET` | `/api/presets` | Escenarios preconfigurados listos para simular. |
| `POST` | `/api/simulate` | Ejecuta el cálculo financiero y flujo de caja de un escenario. |
| `POST` | `/api/optimize` | Evalúa y rankea paquetes alternativos de rehabilitación. |
| `POST` | `/api/report` | Genera informe ejecutivo y checklist administrativo de trámites. |
| `GET` | `/api/catastro/navarra` | Consulta opcional de superficie construida en Catastro de Navarra. |

---

## Despliegue en Railway

El repositorio está listo para desplegar directamente mediante `Dockerfile` y `railway.toml`:

1. Crear proyecto o servicio desde GitHub (`domoprac/santacara-presupuestos`, o el nuevo nombre del repositorio en GitHub).
2. Railway construye con `Dockerfile` (`builder = "DOCKERFILE"`), ejecuta `uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8000}` y monitoriza `/health`.
3. Opcionalmente definir `GROQ_API_KEY` en las variables del servicio si se desea enriquecimiento narrativo con LLM en el informe (el simulador funciona al 100 % sin ella).

---

## Nota sobre la transición desde `santacara-presupuestos`

El código original de Santacara (`app.py`, `agentes.py`) permanece accesible en el historial de Git para trazabilidad, mientras que la rama `main` consolida la arquitectura generalizada de **Simulador de Rehabilitación** bajo metodología **CPS (Complex Problem Solving)**.
