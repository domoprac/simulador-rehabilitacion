# Simulador de Rehabilitación

**Herramienta de cálculo financiero para optimizar partidas de obra, subvenciones públicas y plazos de amortización en el acondicionamiento de vivienda.**

> **Aplicación en producción (Railway):** https://simulador-rehabilitacion-production.up.railway.app  
> **Análisis sistémico CPS:** [`docs/cps/ANALISIS-SISTEMICO-CPS.md`](docs/cps/ANALISIS-SISTEMICO-CPS.md)  
> **Valoración de precios:** [`docs/VALORACION-PRECIOS.md`](docs/VALORACION-PRECIOS.md)  
> **Origen del proyecto:** Evolución generalizada y desacoplada a partir de `domoprac/santacara-presupuestos` (prototipo inicial municipal para Santacara, Navarra).

---

## Qué resuelve

Decidir una rehabilitación de vivienda suele fallar por tres puntos ciegos que este simulador modela de forma integrada:

1. **Separación de inversión elegible vs. habitabilidad:** distingue entre partidas de eficiencia energética (subvencionables y generadoras de ahorro en factura) y partidas de reforma/habitabilidad no elegibles.
2. **Ahorro energético realista y tramos de ayuda:** calcula la reducción combinada de energía primaria no renovable (EPNR) mediante composición multiplicativa —sin sumar porcentajes por encima del 100 %— para determinar los tramos de subvención aplicables (**España General NextGen**, **Municipios Rurales / Reto Demográfico PREE 5000**, **Régimen Foral Navarra** o **Personalizado**), bonos de autoconsumo, **CAEs**, bonificaciones **IBI/ICIO** y deducción **IRPF** (calculada sobre la base real una vez descontadas las subvenciones percibidas).
3. **Liquidez puente y amortización real:** cuantifica el capital que el propietario debe adelantar antes del cobro diferido de las ayudas, modela préstamo con sistema francés y calcula **flujo de caja a 25 años**, **Payback simple**, **Payback descontado**, **VAN** y **TIR**.

---

## Funcionalidades principales

- **Asistente Guiado multi-turno y Guía en 3 pasos:** acceso destacado desde la pantalla principal (con consulta rápida en una frase, chips de inicio y botón flotante) y guía colapsable en 3 pasos. Simular en el modo clásico, consultar al asistente, cruzar el Catastro y comparar los 6 escenarios es **100 % gratuito y sin registro**.
- **Informe Final oficial de pago único (Stripe Checkout):** tanto desde el Asistente Guiado como desde el Simulador Clásico (`POST /api/assistant/sessions/from-simulation`), el usuario solo pasa por caja (`19,00 €` configurable vía `REPORT_PRICE_CENTS`) si decide descargar/imprimir el **Informe Final oficial en PDF/HTML** (desglose por partidas con mediciones, ayudas/IRPF/CAEs/IBI, liquidez puente, flujo de caja anual a 25 años, comparativa de 6 escenarios y checklist cronológico).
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
│   ├── assistant.py           # NLU español + asistente conversacional multi-turno
│   └── catastro.py            # Validador catastral estatal (SEC) + consulta Navarra
├── api/
│   ├── main.py                # FastAPI REST + servidor de frontend estático + /health
│   ├── config.py              # Configuración por variables de entorno
│   ├── db.py                  # Persistencia SQLite (usuarios, sesiones, pagos, desbloqueos)
│   ├── auth.py                # Registro, login scrypt y sesiones HMAC/cookie HttpOnly
│   ├── assistant.py           # Endpoints del asistente y entrega protegida del informe
│   └── payments.py            # Stripe Checkout, confirmación y webhook HMAC-SHA256
├── web/                       # Interfaz web responsive (HTML/CSS/JS + Chart.js 4)
├── tests/                     # Suite pytest (unitarios, integración, E2E y Tier 5)
├── docs/
│   ├── VALORACION-PRECIOS.md  # Propuesta argumentada de precios (19,00 € / informe)
│   └── cps/
│       └── ANALISIS-SISTEMICO-CPS.md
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
| `POST` | `/api/report` | Genera informe ejecutivo del simulador clásico (abierto). |
| `POST` | `/api/assistant/message` | Envía turno al asistente conversacional y devuelve estimación preliminar gratuita. |
| `POST` | `/api/assistant/sessions/from-simulation` | Crea una sesión vinculable a Stripe conservando al céntimo el escenario del Simulador Clásico. |
| `GET` | `/api/assistant/sessions/{session_id}` | Recupera historial y estado de sesión conversacional. |
| `GET` | `/api/assistant/sessions/{session_id}/report` | Devuelve informe completo JSON (requiere autenticación y pago confirmado). |
| `GET` | `/api/assistant/sessions/{session_id}/report/html` | Devuelve informe completo imprimible HTML (requiere autenticación y pago). |
| `POST` | `/api/auth/register` | Registro de usuario (email + contraseña). |
| `POST` | `/api/auth/login` | Inicio de sesión (cookie HttpOnly + token Bearer). |
| `GET` | `/api/payments/config` | Devuelve importe/moneda configurados y estado de Stripe. |
| `POST` | `/api/payments/checkout` | Crea sesión de pago en Stripe Checkout para desbloquear un informe. |
| `POST` | `/api/payments/webhook` | Recibe y verifica eventos firmados de Stripe (`Stripe-Signature`). |
| `GET` | `/api/catastro/navarra` | Consulta opcional de superficie construida en Catastro de Navarra. |

---

## Despliegue en Railway

El repositorio está listo para desplegar directamente mediante `Dockerfile` y `railway.toml`:

1. Servicio conectado a GitHub (`domoprac/simulador-rehabilitacion`, rama `main`).
2. Volumen persistente montado en `/app/data` con `DATABASE_PATH=/app/data/simulador.db` y `RAILWAY_RUN_UID=0`.
3. Variables de producción: `AUTH_SECRET`, `APP_BASE_URL`, `REPORT_PRICE_CENTS=1900`, `REPORT_CURRENCY=eur`.
4. Para activar cobros reales/test con Stripe: definir `STRIPE_SECRET_KEY` y `STRIPE_WEBHOOK_SECRET` (apuntando el webhook a `/api/payments/webhook`). Opcionalmente definir `GROQ_API_KEY` para redacción enriquecida con LLM.

---

## Nota sobre la transición desde `santacara-presupuestos`

El código original de Santacara (`app.py`, `agentes.py`) permanece accesible en el historial de Git para trazabilidad, mientras que la rama `main` consolida la arquitectura generalizada de **Simulador de Rehabilitación** bajo metodología **CPS (Complex Problem Solving)**.
