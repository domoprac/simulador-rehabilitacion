# Arquitectura del proyecto · Simulador de Rehabilitación Energética

![Arquitectura del proyecto · Simulador de Rehabilitación Energética](./ARQUITECTURA_VISUAL.png)

## Flujo de arquitectura (7 pasos)

| Paso | Capa | Objetivo | Componentes principales |
| :---: | :--- | :--- | :--- |
| **1** | **Datos & Catastro** | Inmueble, CTE y ayudas vigentes | 4 presets listos de vivienda · Validador Catastro SEC + Navarra · NextGen, PREE 5000, Foral y CAEs |
| **2** | **Motor Determinista** | Cálculo técnico, fiscal y financiero | Pydantic v2 sin acoplamiento web · Ahorro EPNR multiplicativo real · IRPF tras ayudas y préstamo francés |
| **3** | **Optimizador & IA** | 6 escenarios y asistente guiado | Óptimos VAN, TIR y Payback 25a · Cálculo exacto liquidez puente · NLU multi-turno + Groq opcional |
| **4** | **API REST FastAPI** | Auth, sesiones y estado seguro | Registro/login scrypt + HttpOnly · SQLite usuarios, pagos y cuotas · Endpoint /health monitorizado |
| **5** | **Web & Stripe** | Interfaz responsive e informe PDF | HTML/CSS/JS + gráficos Chart.js 4 · Checkout pago único 19 € (HMAC) · Dossier final PDF/HTML imprimible |
| **6** | **GitHub & Tests** | Calidad verificada en main | domoprac/simulador-rehabilitacion · pytest unitarios, API y Tier 5 E2E · Lint JS con node --check web/app.js |
| **7** | **Railway & Drive** | Producción estable y docs | Dockerfile + railway.toml + Procfile · Producción pública en Railway · Sync docs técnicos en Google Drive |

## Arquitectura resultante

- **Capa cliente:** `HTML/JS + Chart.js 4` — Asistente guiado + simulador gratis
- **Protocolo / Integración:** REST API JSON + Cookie HMAC
- **Capa servidor y datos:** `FastAPI · simulador · SQLite` — Railway + webhooks Stripe verificados
- **Resumen:** Simulador gratuito con informe oficial PDF bajo demanda: optimiza obra, ayudas públicas, IRPF y liquidez a 25 años
