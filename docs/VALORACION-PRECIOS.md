# Valoración y Propuesta Argumentada de Precios — Simulador de Rehabilitación (CPS Proyectos)

**Fecha de referencia:** 2026-11-29  
**Tarifa unitaria por defecto implementada:** `19,00 €` (`REPORT_PRICE_CENTS=1900`, `REPORT_CURRENCY=eur` en `api/config.py` y `.env.example`)  
**Modelo de acceso:** Freemium conversacional (estimación preliminar, comparación básica de escenarios, consultas catastrales y simulador clásico gratuitos) + desbloqueo de informe técnico-financiero completo por pago único con Stripe Checkout.

---

## 1. Resumen Ejecutivo y Alineación Técnica

El **Simulador de Rehabilitación (CPS Proyectos)** resuelve un problema financiero-energético de alto impacto para propietarios de viviendas en España: decidir qué partidas de obra ejecutar, qué ayudas públicas y deducciones fiscales se activan, cómo cubrir el desfase temporal de cobro y en cuántos años se amortiza la inversión.

Para equilibrar **adquisición orgánica sin fricción** y **monetización sostenible**, la plataforma adopta un modelo de dos capas alineado directamente con la configuración por defecto del backend (`REPORT_PRICE_CENTS=1900`, `REPORT_CURRENCY=eur` en `api/config.py`):

1. **Capa abierta y gratuita (`0,00 €`):**
   - Toda la experiencia interactiva de simulación y exploración permanece **100 % pública sin registro ni pago**: formulario clásico completo (`/api/catalog`, `/api/presets`, `/api/simulate`, `/api/optimize`, vista previa en `/api/report`, `/api/catastro/*`) y **Asistente Guiado multi-turno** (`POST /api/assistant/message`) con estimación preliminar gratuita y comparativa de 6 escenarios.
2. **Capa de desbloqueo de alto valor (`19,00 €` pago único por Informe Final):**
   - Únicamente si el cliente decide descargar/imprimir el **Informe Final oficial completo** (tanto desde el **Asistente Guiado** como desde el **Simulador Clásico** mediante `POST /api/assistant/sessions/from-simulation`), el usuario autenticado desbloquea vía **Stripe Checkout** (`POST /api/payments/checkout` + verificación `/api/payments/confirm` y webhook firmado HMAC-SHA256 `/api/payments/webhook`) el dossier técnico-financiero completo (JSON estructurado + documento HTML5 imprimible/PDF con flujo de caja anual a 25 años, desglose partida a partida con mediciones, ayudas/IRPF/CAEs/IBI, optimizador de 6 escenarios y checklist cronológico de trámites).
   - El importe se gobierna mediante las variables de entorno `REPORT_PRICE_CENTS` y `REPORT_CURRENCY`, permitiendo ajustar campañas, promociones o revisiones de tarifa sin modificar código fuente.

---

## 2. Propuesta de Valor Basada en la Economía Real del Simulador

El precio de **19,00 €** no se fija de forma arbitraria: se fundamenta en la magnitud de los presupuestos reales del motor (`simulador/catalog.py` + `simulador/engine.py`), el volumen de ayudas públicas desbloqueadas y el coste económico de los errores técnicos que el informe completo permite evitar.

### 2.1 Escenarios Verificados en el Motor del Simulador (`get_presets()` + `run_simulation()`)

| Escenario (`preset`) | Inversión total (CAPEX + ICIO neto) | Ayudas y deducciones totales | Cobertura sobre inversión | Coste neto propietario | Liquidez puente requerida | Ahorro Año 1 | Payback c/ ayudas (vs s/ ayudas) | VAN (c/ ayudas) | TIR |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `piso_urbano` (85 m², Zona C, E→C, España General, 0% fin.) | 14.345,28 € | 11.021,67 € | 76,8 % | 3.323,61 € | 14.345,28 € | 1.144,42 € | 3,20 años (vs 11,89) | 19.990,37 € | 21,64 % |
| `rural_unifamiliar` (120 m², Zona D, F→B, PREE 5000, 40% fin.) | 47.254,56 € | 38.720,97 € | 81,9 % | 8.533,59 € | 28.352,74 € | 4.179,10 € | 1,53 años (vs 11,23) | 79.094,05 € | 37,22 % |
| `unifamiliar_solar_pro` (150 m², Zona E, G→C, España General, 60% fin.) | 60.929,70 € | 35.413,20 € | 58,1 % | 25.516,50 € | 24.371,88 € | 7.220,20 € | 1,31 años (vs 6,63) | 130.098,81 € | 54,23 % |
| `reforma_integral_habitabilidad` (110 m², Zona D, F→B, Navarra Foral, 50% fin.) | 60.928,68 € | 36.098,35 € | 59,2 % | 24.830,33 € | 30.464,34 € | 3.902,56 € | 1,79 años (vs 15,23) | 55.575,80 € | 21,17 % |

*Nota:* Todos los importes anteriores proceden directamente de la ejecución de `run_simulation()` sobre los 4 escenarios base definidos en `simulador/catalog.py`.

### 2.2 Costes Unitarios y Regímenes Territoriales Modelados

El catálogo paramétrico (`simulador/catalog.py`) contempla 7 partidas con costes unitarios reales de mercado:
- **Envolvente:** SATE/insuflado en fachada (`115,0 €/m²` unifamiliar · `95,0 €/m²` piso), aislamiento de cubierta (`65,0 €/m²`), ventanas RPT + bajo emisivo (`490,0 €/m²`).
- **Climatización y ventilación:** Aerotermia alta eficiencia (`9.800 €` unifamiliar · `7.400 €` piso), ventilación mecánica con recuperador de calor (`3.600 €`).
- **Renovables:** Solar fotovoltaica (`1.350 €/kWp`, `4,0 kWp` unifamiliar / `2,0 kWp` piso por defecto).
- **Habitabilidad (no subvencionable):** Acondicionamiento interior (`14.000 €` base / `16.000 €` en reforma integral, `elegible_subvencion=False`).

Y cruza dichos costes con los cuatro marcos normativos del motor:
- **`espana_general` (NextGen / PRTR):** tramos EPNR `≥30%` (`40%`, tope `3.000 €`), `≥45%` (`50%`, tope `11.600 €`), `≥60%` (`65%`, tope `18.800 €`); bono FV `450 €/kWp` (tope `2.700 €`); CAE `0,11 €/kWh`.
- **`rural_reto_demografico` (<5.000 hab. · PREE 5000):** `50% / 65% / 80%` con topes de `9.000 € / 16.500 € / 24.000 €`; bono FV `600 €/kWp` (tope `3.600 €`); CAE `0,12 €/kWh`.
- **`navarra_foral`:** `40% / 55% / 70%` con topes de `8.000 € / 15.000 € / 22.000 €`; bono FV `550 €/kWp` (tope `3.000 €`); CAE `0,11 €/kWh`.
- **`personalizado`:** porcentaje y tope manual configurable para convocatorias municipales o autonómicas específicas (`CAE 0,10 €/kWh`).

Además integra deducción estatal de **IRPF** (`20%` hasta `5.000 €` base, `40%` hasta `7.500 €` base, `60%` hasta `15.000 €` base —hasta `9.000 €` de deducción— sobre base neta descontando subvenciones), monetización de **CAEs** (tope `15%` de inversión elegible), tope global del `90%` en ayudas directas y bonificaciones municipales de **IBI** (`450 €/año × 50% × 3 años = 675 €` por defecto) e **ICIO** (tipo `4%`, bonificación por defecto `50%`, configurable hasta `95%`).

### 2.3 Cuantificación del Riesgo Evitado frente al Coste del Informe (`19,00 €`)

Como documenta `docs/cps/ANALISIS-SISTEMICO-CPS.md`, el propietario que toma decisiones con estimaciones planas (`m² × €/m²`) se expone a cuatro fallos costosos que el informe completo desactiva de forma explícita:

| Riesgo / Error típico sin análisis completo | Impacto económico real en el motor | Cómo lo resuelve el Informe Completo |
| :--- | :--- | :--- |
| **Quedarse bajo el escalón EPNR (`<30%`, `44%` vs `45%`, `59%` vs `60%`)** | Pérdida de **3.000 € a 24.000 €** de subvención directa y caída del tramo de IRPF (del 60%/40% al 20% o 0%). | Optimización combinatoria (`optimize_scenarios()`) identificando el paquete exacto que supera el umbral con menor CAPEX. |
| **Aplicar IRPF sobre el presupuesto bruto sin restar subvenciones** | Sobreestimación fiscal de hasta **3.000 € – 9.000 €** en la planificación de tesorería. | Aplicación automática de la regla anti-doble-cómputo (`base = max(0, elegible - subvención)`). |
| **Confundir reforma interior con obra energética subvencionable** | Desviación de **14.000 € – 16.000 €** en expectativas de ayuda sobre partidas de habitabilidad. | Separación estricta de elegibilidad por partida y recálculo de cobertura real. |
| **Brecha de liquidez puente y errores cronológicos de trámite** | Tensión de caja de **14.345 € – 30.464 €** durante 12–24 meses, o inadmisión total de la ayuda por iniciar obras sin CEE previo / pagar en metálico / no firmar convenio CAE previo. | Flujo de caja a 25 años, alerta de liquidez puente exacta y **checklist cronológico de trámites** por criticidad (`Alta` / `Media`). |

### 2.4 Benchmark de Mercado y Ratio Coste / Valor

- **Consultoría o estudio energético previo tradicional:** `250 € – 600 €` (sin optimización iterativa inmediata).
- **Emisión aislada de un Certificado de Eficiencia Energética (CEE):** `80 € – 200 €` (no incluye flujo de caja a 25 años, IRPF neto, CAEs ni comparativa multicriterio).
- **Informe Completo Simulador CPS:** **`19,00 €`** (`REPORT_PRICE_CENTS=1900`), lo que representa:
  - Entre el **0,03 % y el 0,13 %** de la inversión total (`14.345 € – 60.930 €`).
  - Entre el **0,05 % y el 0,17 %** de las ayudas y beneficios fiscales estimados (`11.022 € – 38.721 €`).
  - Un retorno potencial superior a **150×** frente a evitar un único error de tramo o de elegibilidad (`≥ 3.000 €`).
  - Un precio **psicológicamente por debajo de la barrera de fricción B2C (`< 20 €`)**, facilitando la compra impulsiva racional tras recibir la estimación preliminar gratuita.

---

## 3. Estructura de Tarificación y Tramos Propuestos

Se recomienda una arquitectura escalonada en **cuatro niveles**. El **Nivel 0** y el **Nivel 1** están íntegramente operativos en la versión actual del código; los **Niveles 2 y 3** constituyen la hoja de ruta comercial recomendada sobre la misma base técnica.

| Nivel / Modalidad | Precio recomendado | Estado en repositorio | Público objetivo | Qué incluye |
| :--- | :--- | :--- | :--- | :--- |
| **Nivel 0 — Estimación Preliminar y Simulador Clásico** | **0,00 €** (Gratis) | **Implementado** | Propietarios en fase exploratoria | Chat multi-turno, resolución de dudas de catálogo/requisitos, consulta catastral (SEC y Navarra), comparación preliminar de escenarios, estimación agregada gratuita y uso completo del simulador clásico sin login. |
| **Nivel 1 — Informe Completo de Viabilidad (Pago Único)** | **19,00 €** / informe (`REPORT_PRICE_CENTS=1900`) | **Implementado (por defecto)** | Propietarios con decisión de rehabilitación activa | Desbloqueo persistente por sesión tras registro y pago Stripe: desglose completo por partidas, subvenciones, IRPF, CAEs, IBI/ICIO, matriz de optimización multi-escenario, flujo de caja año a año (hasta 25 años), análisis de liquidez puente, checklist cronológico de trámites y documento HTML imprimible/PDF. |
| **Nivel 2 — Pack Multi-Escenario Propietario** | **39,00 €** (hasta 3 informes · `13,00 €/inf.`) | **Propuesta comercial (roadmap)** | Propietarios comparando 2–3 presupuestos de contratistas o distintas viviendas | 3 créditos de informe completo para iterar ofertas reales de gremios, variaciones de financiación o distintas alternativas envolvente vs instalaciones con un ahorro del 31,6 % respecto a 3 compras sueltas. |
| **Nivel 3 — Plan Profesional (Técnicos, Agentes Rehabilitadores y Ayuntamientos)** | **49,00 €/mes** o **390,00 €/año** | **Propuesta comercial (roadmap)** | Arquitectos, aparejadores, ingenierías, agencias inmobiliarias y oficinas municipales | Informes completos ilimitados, gestión de múltiples expedientes por cliente, comparativa por regímenes territoriales y exportación con cabecera técnica / marca blanca para adjuntar a memorias previas. |

*Nota sobre tramos comerciales futuros:* En esta entrega (M1–M3) se implementa el pago único por informe completo (`Nivel 1`, configurable vía `REPORT_PRICE_CENTS` y `REPORT_CURRENCY`), dejando documentados los Niveles 2 y 3 como evolución natural sin añadir complejidad prematura al checkout actual.

---

## 4. Unit Economics de Stripe y Análisis de Sensibilidad

### 4.1 Desglose Unitario del Informe a `19,00 €`

*(Cifras comerciales orientativas basadas en tarifas estándar públicas de Stripe Europa y tratamiento estándar de IVA español del 21 %; no constituyen asesoramiento fiscal.)*

| Concepto (1 venta de Nivel 1) | Tarjeta EEE estándar (`1,5% + 0,25 €`) | Tarjeta No-EEE / Internacional (`3,25% + 0,25 €`) |
| :--- | ---: | ---: |
| **PVP cobrado al usuario (IVA 21 % incluido)** | 19,00 € | 19,00 € |
| Base imponible sin IVA (19,00 / 1,21) | 15,70 € | 15,70 € |
| IVA repercutido (21 %) | 3,30 € | 3,30 € |
| Comisión Stripe estimada | -0,54 € (2,84 %) | -0,87 € (4,58 %) |
| Coste marginal LLM opcional (Groq, si `usar_ia=True`) | -0,01 € | -0,01 € |
| **Margen neto de contribución tras IVA y pasarela** | **15,15 € (96,5 % s/ base)** | **14,82 € (94,4 % s/ base)** |
| *Ingreso neto antes de impuestos (si régimen exento/B2B)* | *18,45 €* | *18,12 €* |

El coste fijo de `0,25 €` por transacción en Stripe penaliza fuertemente los micro-tickets (`< 10 €`), mientras que a **19,00 €** la comisión total de pasarela se mantiene por debajo del **3 %** en tarjetas europeas.

### 4.2 Matriz de Sensibilidad de Precio

| PVP candidato | Comisión Stripe EEE (`1,5% + 0,25 €`) | % Pasarela s/ PVP | Ingreso neto tras IVA y Stripe | Percepción del propietario y riesgo comercial |
| ---: | ---: | ---: | ---: | :--- |
| **9,00 €** | 0,39 € | 4,33 % | 7,05 € | Mayor peso porcentual de la tarifa fija Stripe; riesgo de percibir el informe como "genérico" o de bajo rigor técnico. |
| **14,00 €** | 0,46 € | 3,29 % | 11,11 € | Opción válida para campañas promocionales o convenios municipales, pero sacrifica ~27 % de margen por venta frente a 19 €. |
| **19,00 € (Recomendado)** | **0,54 €** | **2,84 %** | **15,16 €** | **Punto óptimo:** bajo umbral psicológico `< 20 €`, pasarela `< 3 %`, alta credibilidad técnica y margen suficiente para captación SEM/SEO. |
| **29,00 €** | 0,69 € | 2,38 % | 23,28 € | Supera la barrera psicológica de compra rápida B2C sin visita previa de un técnico; probable caída de conversión si el usuario solo busca validar un presupuesto. |
| **39,00 €** | 0,84 € | 2,15 % | 31,39 € | Mejor reservado al **Pack Multi-Escenario (3 informes)** que a un único expediente individual. |

**Conclusión de sensibilidad:** **`19,00 €` (`REPORT_PRICE_CENTS=1900`)** maximiza el equilibrio entre conversión desde el chat gratuito, eficiencia de comisiones Stripe (`2,84 %`) y margen unitario de contribución (`15,16 €` netos tras IVA estimado), manteniendo además un umbral de `14,00 €` viable para códigos o campañas estacionales mediante configuración de entorno.

---

## 5. Guía Operativa de Configuración del Precio

El precio no está fijado en código rígido: `api/config.py` lee dinámicamente las variables de entorno en cada petición, permitiendo ajustar la tarifa en segundos en desarrollo local o en producción (Railway):

```dotenv
# Ejemplo en .env o variables de entorno de Railway:
REPORT_PRICE_CENTS=1900
REPORT_CURRENCY=eur
```

1. **Cambiar el importe:** modificar `REPORT_PRICE_CENTS` al nuevo importe en céntimos (por ejemplo `1400` para `14,00 €` o `2400` para `24,00 €`) y `REPORT_CURRENCY` si aplica.
2. **Verificación inmediata:** consultar `GET /api/payments/config`, que devuelve en tiempo real:
   ```json
   {
     "price_cents": 1900,
     "price_eur": 19.0,
     "currency": "eur",
     "stripe_configured": true
   }
   ```
3. **Propagación automática:** tanto la creación de sesiones de Stripe Checkout (`POST /api/payments/checkout`) como las respuestas informativas del asistente conversacional y la interfaz web consumen este valor configurado de forma centralizada.
