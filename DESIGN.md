# Design System: Simulador de Rehabilitación
**Project ID:** `domoprac/simulador-rehabilitacion` · App en producción (`https://simulador-rehabilitacion-production.up.railway.app`) y landing de proyecto (`simulador-rehabilitacion/index.html`)

> **Diferenciación visual:** Este sistema define la identidad propia del **Simulador de Rehabilitación** («Piedra Caliza, Pizarra Arquitectónica y Terracota»), deliberadamente distinta de la portada master de CPS Proyectos (`#f5f6f3` / `#0f5c4a` / aristas rectas). Tanto la aplicación FastAPI como su landing en `cpsproyectos.com/simulador-rehabilitacion/` comparten exactamente esta paleta, tipografía y lenguaje visual.

## 1. Visual Theme & Atmosphere

Cálido, técnico-arquitectónico y financiero («Limestone, Architectural Slate & Terracotta»). Evoca materiales constructivos tradicionales rehabilitados —piedra caliza, arena mineral y ladrillo terracota— combinados con la precisión analítica de una herramienta de cálculo económico en azul pizarra. Su atmósfera equilibra cercanía residencial para propietarios con densidad de datos clara y auditabilidad para técnicos y ayuntamientos.

- **Personalidad:** Cálida, legible, orientada a decisión patrimonial y eficiencia energética.
- **Densidad y elevación:** Elevación sutil y contenida (`whisper-soft architectural shadows`, `0 2px 10px rgba(22, 33, 51, 0.045)` en la app y `0 4px 18px rgba(22, 33, 51, 0.05)` en la landing) acompañada de bordes suaves y finos de `1px`.
- **Geometría:** Esquinas suavemente redondeadas (`subtly rounded corners`: `8px` en bloques/tarjetas de la app, `10px` en tarjetas de la landing, `6px` en botones, insignias y avisos), rompiendo con los ángulos rectos estrictos del escaparate master.

## 2. Color Palette & Roles

| Nombre descriptivo | Código Hex / RGBA | Rol funcional |
| :--- | :--- | :--- |
| **Warm Limestone** | `#faf7f2` | Fondo general de la aplicación y de la landing, fondo de cabeceras de tabla y base de tarjetas de ayuda. |
| **Architectural Sand** | `#f1ebe1` | Superficies secundarias: barra resumen de salto CEE/liquidez, selector de modo, tarjetas de análisis CPS y bandas alternas de la landing. |
| **Pure Plaster White** | `#ffffff` | Tarjetas principales de contenido, panel lateral de parámetros, inputs numéricos y modal de autenticación. |
| **Deep Architectural Slate** | `#162133` | Color oscuro estructural: inicio del degradado de KPI destacado, burbujas de usuario en el chat, pestaña de modo activa y banda oscura CPS en la landing. |
| **Technical Cobalt Slate** | `#1e4b7a` | Segundo tono del degradado en tarjetas KPI destacadas y serie secundaria de gráficos Chart.js (*Acumulado sin subvenciones*). |
| **Slate Ink** | `#17202e` | Color principal de tipografía de títulos, valores KPI y texto de lectura. |
| **Muted Graphite Slate** | `#556173` | Texto secundario, etiquetas de campos, notas metodológicas y descripciones de partidas. |
| **Brick Terracotta** | `#b84a27` | Color de marca e interacción primaria: franja superior de `3px` en cabecera, badge `CPS PROYECTOS`, botones primarios, subrayado de pestaña activa, acentos de escenarios óptimos y serie principal de ahorro/VAN en gráficos. |
| **Burnt Terracotta Hover** | `#96381b` | Estado *hover* y *focus* de botones primarios. |
| **Terracotta Wash** | `rgba(184, 74, 39, 0.10)` | Fondo suave para insignias de partidas elegibles, etiquetas de salto CEE, banner promocional del asistente y avisos informativos. |
| **Efficiency Sage** | `#246b56` | Color auxiliar en cascadas financieras Chart.js para representar tramos intermedios de retorno energético positivo. |
| **Amber Liquidity Warning** | `#d97706` / `#fff8eb` / `#78350f` | Borde (`4px` izquierdo), fondo cálido y texto para alertas de liquidez puente, datos faltantes en el chat e insignia de letra CEE inicial. |
| **Validation Crimson** | `#b91c1c` / `#fef2f2` / `#7f1d1d` | Banner de errores en peticiones del asistente o formularios de acceso. |
| **Slate Hairline** | `rgba(23, 32, 46, 0.12)` | Bordes estándar de tarjetas, filas de tabla y separadores. |
| **Strong Slate Hairline** | `rgba(23, 32, 46, 0.24)` | Bordes de inputs, selects, modales y botones secundarios. |

## 3. Typography Rules

- **Tipografía Principal (Display y Cuerpo):** `Plus Jakarta Sans` (pesos `400`, `500`, `600`, `700`, `800`), con *tracking* ajustado en titulares (`-0.02em` en la app, `-0.035em` en el hero de la landing).
- **Tipografía Monoespaciada Técnica:** `IBM Plex Mono` (pesos `500` y `600`) reservada para el distintivo de marca (`CPS PROYECTOS`) e identificadores técnicos.
- **Alineación numérica obligatoria:** `font-variant-numeric: tabular-nums` en todo el `body` para garantizar alineación vertical exacta en presupuestos (`€`), porcentajes, Payback, VAN, TIR y tablas anuales de flujo de caja.
- **Tamaños clave en la aplicación:** cuerpo base `15px` (`line-height: 1.5`), encabezados de bloque `1.08rem`, KPIs `clamp(1.2rem, 1.8vw, 1.55rem)`, tablas `0.86rem` (`0.81rem` en flujo de caja anual) y etiquetas `0.72rem`–`0.78rem` en mayúsculas con `letter-spacing: 0.03em`.

## 4. Component Stylings

- **Cabecera (`topbar` / `site-nav`):** Barra fija translúcida (`rgba(250, 247, 242, 0.96)` con `backdrop-filter`) rematada por una **franja superior de `3px` en `Brick Terracotta (#b84a27)`**. Incluye el badge monoespaciado en terracota, conmutador binario (`Simulador Clásico` / `Asistente Guiado` con indicador terracota), acceso rápido `? Guía` y botón de desbloqueo del Informe Final.
- **Guía rápida en 3 pasos, Spotlight y botón flotante (`.onboarding-guide`, `.assistant-spotlight`, `.assistant-fab`):** Tarjeta colapsable en 3 pasos que aclara desde el inicio qué es gratuito y cuándo se paga el informe final; bloque destacado del asistente con entrada rápida en lenguaje natural y 3 chips de inicio inmediato; y botón flotante inferior derecho en modo clásico.
- **Divulgación progresiva en barra lateral (`.panel-details`):** Los datos básicos de vivienda + régimen territorial permanecen abiertos; los bloques avanzados (`2. Opciones fiscales y municipales` y `3. Financiación y energía`) nacen plegados en `<details>` con resumen vivo de los valores activos.
- **Botones (`.btn`, `.btn-primary`, `.btn-secondary`, `.btn-ghost`):** Esquinas suavemente redondeadas (`6px`), tipografía semibold (`600`), salto de línea permitido (`white-space: normal`) para evitar desbordamientos en barra lateral o móvil.
  - Primario: relleno `#b84a27` con texto blanco puro.
  - Secundario: fondo blanco con borde `Strong Slate Hairline`.
  - Fantasma: fondo transparente con texto en `#b84a27`.
- **Tarjetas KPI y Bloques (`.kpi-card`, `.card-block`, `.panel-block`, `.card`):** Fondo blanco puro (`#ffffff`), borde `1px` `Slate Hairline`, radio `8px` (`10px` en la landing) y sombra ligera. La tarjeta KPI principal de ayudas utiliza un degradado direccional de `#162133` a `#1e4b7a` con texto claro.
- **Insignias y Pills (`.cee-pill`, `.badge-tag`, `.param-chip`):**
  - Letra CEE inicial en ámbar (`#d97706`) y letra objetivo tras rehabilitación en terracota (`#b84a27`).
  - Etiquetas de elegibilidad en `Terracotta Wash` con texto `#b84a27`; partidas de habitabilidad en `Architectural Sand (#f1ebe1)` neutro; escenarios óptimos del optimizador en `Deep Architectural Slate (#162133)` con texto blanco.
- **Gráficos Chart.js (`web/app.js`):**
  - **Cascada financiera (`#chart-waterfall`):** barra de inversión bruta en `#162133`, deducciones de subvención/FV+CAEs/IRPF/IBI escalonadas en `#b84a27`, `#1e4b7a`, `#246b56` y `#d97706`, y barra final de inversión neta en `#556173`.
  - **Curva de amortización (`#chart-cashflow`):** línea continua con área translúcida en terracota (`#b84a27`, `rgba(184, 74, 39, 0.13)`) para el flujo acumulado con ayudas, frente a línea discontinua azul pizarra (`#1e4b7a`) para el escenario sin subvenciones.
  - **Optimizador (`#chart-optimizer`):** barras agrupadas comparando Inversión neta (`#162133`) frente a VAN a 25 años (`#b84a27`).
- **Asistente Guiado y Paywall Unificado de Informe Final:**
  - Barra de progreso superior en 3 pasos (`#assistant-stepper`) sobre el hilo de chat en `#faf7f2`.
  - Tanto en Modo Asistente como en Modo Clásico (`#classic-paywall-card`), usar el simulador, el optimizador y el checklist resumido es gratuito; únicamente el **Informe Final oficial (HTML / PDF imprimible con flujo de caja a 25 años)** se desbloquea mediante Stripe Checkout (`19,00 €`).
  - Modal de autenticación centrado sobre velo `rgba(22, 33, 51, 0.60)` con pestañas `Iniciar sesión` / `Crear cuenta`.
- **Inputs / Formularios:** Campos rectangulares limpios sobre `#ffffff` con borde `1px` `Strong Slate Hairline` y foco resaltado en `#b84a27`.

## 5. Layout Principles

- **App de Simulación (`web/index.html`):**
  - Contenedor máximo `1380px`.
  - **Modo Clásico:** rejilla de 2 columnas (`350px` panel izquierdo de configuración + `minmax(0, 1fr)` escenario de resultados con 5 KPIs, franja CEE/liquidez y 5 pestañas de trabajo).
  - **Modo Asistente:** rejilla asimétrica (`1.05fr` chat adhesivo `sticky` a la izquierda + `0.95fr` estimación preliminar gratuita, comparativa de escenarios y paywall Stripe a la derecha).
  - **Contención estricta en móvil (`<= 900px` / `<= 560px`):** `minmax(0, 1fr)` en todas las rejillas y `.table-wrap` con scroll horizontal interno para garantizar `0px` de desbordamiento horizontal de página en `390px`.
  - **Modo Impresión (`@media print`):** oculta controles `.no-print`, barra lateral y modales, despliega todas las pestañas con `break-inside: avoid` sobre fondo blanco limpio para generar PDF oficial.
- **Landing de Proyecto (`cpsproyectos/simulador-rehabilitacion/index.html`):**
  - Contenedor máximo `1200px` con hero sobre retícula sutil de plano arquitectónico (`44px × 44px` en `rgba(22, 33, 51, 0.035)` + halo terracota), fotografía 16:9 de vivienda rehabilitada, tabla de 4 escenarios reales verificados, banda oscura en `#162133` para los fundamentos CPS y caja CTA final con borde izquierdo de `5px` en terracota.
