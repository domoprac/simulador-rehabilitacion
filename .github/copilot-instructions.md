# Copilot Instructions — Simulador de Rehabilitación (`domoprac/simulador-rehabilitacion`)

Follow these repository rules on every task and Pull Request:

## 1. Architecture & Persistence
- **Backend:** FastAPI under `api/` (`main.py`, `config.py`, `db.py`, `auth.py`, `assistant.py`, `payments.py`).
- **Domain Engine:** Pure deterministic financial, tax, and energy simulation under `simulador/` (`models.py`, `catalog.py`, `engine.py`, `optimizer.py`, `report.py`, `catastro.py`, `assistant.py`).
- **Frontend:** Vanilla HTML/CSS/JS under `web/` (`index.html`, `styles.css`, `app.js`).
- **SQLite Volume on Railway:** Production runs with `DATABASE_PATH=/app/data/simulador.db` and `RAILWAY_RUN_UID=0` so SQLite can write to the mounted Railway volume.

## 2. Visual Identity, Cache-Busting & Copy
- Strictly follow `DESIGN.md` (**Piedra Caliza, Pizarra Arquitectónica y Terracota**) — keep this app visually distinct from the mineral-pine `cpsproyectos.com` master landing.
- **NEVER** reintroduce legacy references to Santacara, Casa del Médico, or `AgenteNavarra` in UI copy, docs, or templates. Present the Complex Problem Solving (CPS) methodology (`docs/cps/ANALISIS-SISTEMICO-CPS.md`) instead.
- Whenever modifying `web/styles.css` or `web/app.js`, bump the `?v=...` cache-busting query string in `web/index.html`.
- Keep responsive layout intact with `0px` horizontal overflow on mobile viewports (`390x844`).

## 3. Auth, Payments & Secrets Hygiene
- **Simulador Clásico & Asistente Guiado** must remain 100% free and accessible without login for simulation, optimization, catastro lookup, and preliminary results.
- **Pago único Stripe (`REPORT_PRICE_CENTS=1900`, `eur`) SOLO para el Informe Final descargable/imprimible**, unificado tanto para sesiones conversacionales como para configuraciones del Simulador Clásico (`POST /api/assistant/sessions/from-simulation`), verified via HMAC-SHA256 at `/api/payments/webhook`.
- Never hardcode, log, or commit `AUTH_SECRET`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, or `.env`.

## 4. Verification & Git Workflow
- Always work in a **feature branch and Pull Request** (never push directly to `main`).
- Run `pytest` and `node --check web/app.js` before marking a PR ready.
