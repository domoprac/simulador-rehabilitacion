# Análisis Sistémico CPS — Simulador de Rehabilitación

**Repositorio origen:** `https://github.com/domoprac/santacara-presupuestos`  
**Proyecto generalizado (nombre provisional):** `simulador-rehabilitacion`  
**Propósito:** Herramienta de cálculo financiero para optimizar partidas de obra, subvenciones públicas y plazos de amortización en el acondicionamiento de vivienda.

---

## 0. Auditoría Técnica del Repositorio Origen (`santacara-presupuestos`)

Antes de generalizar, se inspeccionaron íntegramente los 4 archivos reales del repositorio origen (`README.md`, `requirements.txt`, `agentes.py`, `app.py`). El prototipo original presentaba **acoplamientos geográficos, normativos, de datos y errores funcionales** que impedían su uso como herramienta general de producción:

| Archivo | Elemento auditado | Hallazgo real en el código origen | Impacto / Riesgo |
| :--- | :--- | :--- | :--- |
| `app.py` | Título, icono y textos UI | `page_title="Visor Santacara"`, título `"🏡 Santacara Sostenible: Plan de Rehabilitación"`, métricas `"Neto Vecino"`. | Identidad rígida atada a un municipio y caso único (Casa del Médico en Santacara). |
| `app.py` | Entradas catastrales por defecto | `muni="220"`, `pol="7"`, `par="1097"` hardcodeados en la barra lateral de Streamlit. | Fuera de Navarra el concepto municipio/polígono/parcela numérica no coincide con la referencia catastral estatal (14/20 caracteres). |
| `app.py` / `agentes.py` | Ausencia de partidas de obra | El presupuesto se calcula únicamente como `m2 * p_ref`, sin desglose por capítulos (envolvente, ventanas, climatización, fotovoltaica, habitabilidad). | Imposible optimizar qué partidas ejecutar, distinguir partidas subvencionables de obra no elegible o ajustar costes reales. |
| `app.py` / `agentes.py` | Ausencia de amortización y flujo financiero | Solo muestra `Inversión Bruta`, `Subvención` y `Neto Vecino`; no hay ahorro energético anual, inflación energética, financiación, liquidez puente, Payback, VAN ni TIR. | No responde a la pregunta crítica del propietario: cuándo se recupera la inversión ni cómo financiar el desfase hasta cobrar la subvención. |
| `agentes.py` | `AgenteNavarra.obtener_superficie_catastro` | Web scraping con `BeautifulSoup` sobre `https://catastro.navarra.es/ref_catastral/unidades.aspx?C={cod_muni}&PO={pol}&PA={par}&lang=es`, buscando `"Construida"` o `"Total"` en `<td>` y con fallback silencioso a `110.0`. | Falla fuera de Navarra, frágil ante cambios HTML y enmascara errores devolviendo `110.0` m² sin aviso. |
| `agentes.py` | `AgenteNavarra.obtener_precio_referencia` | Apunta a `https://raw.githubusercontent.com/domoprac/vivienda-pueblo-dinamica/main/presupuesto_base.json` (devuelve **HTTP 404 Not Found**) y cae en fallback silencioso a `1200.0` €/m². | Dependencia externa rota que invisibiliza cualquier cálculo por partidas. |
| `agentes.py` | `AgenteNavarra.calcular_subvenciones` | Regla binaria simplista: `porc = 0.70 if l_act >= 'E' and l_obj <= 'B' else 0.20` (comparación alfabética de caracteres ASCII, donde `'G' > 'E'` funciona por casualidad pero no modela consumo EPNR ni topes legales) + fijo `3000.0 €` por placas. | Sobreestima o infraestima ayudas reales (NextGen P3/P4 tienen umbrales del 30% / 45% / 60% de ahorro en energía primaria no renovable y topes máximos en €; además falta IRPF 20/40/60%, CAEs, IBI/ICIO). |
| `agentes.py` | Placeholders y credenciales | `self.api_key = "en archivo .evi"` literal en el código; el prompt a Groq menciona `"Subvención Y"`, `"Documento X"` y fecha fija `"31 de diciembre de 2026"` como consultor del `"Ayuntamiento de Santacara, Navarra"`. | El informe IA falla siempre si no se edita el código fuente e instruye texto ficticio de plantilla. |
| `requirements.txt` | Stack acoplado | `streamlit`, `requests`, `beautifulsoup4`, `groq` sin versiones fijadas ni servidor web API/JSON ni suite de tests. | Sin separación entre motor de cálculo, API REST y capa de presentación; sin validación automatizada. |

---

## 1. Fase 1 CPS — Definición del Problema, Why × 5, Actores y Límites

### Enunciado del problema
> ¿Cómo transformar un prototipo local de estimación rápida para un edificio municipal de Navarra en una herramienta financiera general, auditable y en producción que permita a propietarios, técnicos y ayuntamientos optimizar partidas de rehabilitación, maximizar ayudas públicas y evaluar la amortización real de la vivienda?

### Problema raíz (Why × 5)

| Nivel | Pregunta | Respuesta |
| :--- | :--- | :--- |
| 1 | ¿Por qué no se rehabilitan muchas viviendas pese a existir ayudas de hasta el 60-80%? | Porque el propietario desconoce el coste neto real, el plazo de recuperación y cuánto dinero debe adelantar antes de cobrar la subvención. |
| 2 | ¿Por qué los simuladores simples (`m² × €/m²`) inducen a error? | Porque mezclan obras de eficiencia energética (subvencionables y generadoras de ahorro) con obras de habitabilidad/reforma interior (no elegibles), y aplican porcentajes planos sin topes legales. |
| 3 | ¿Por qué falla la decisión aunque exista una subvención alta? | Por la **brecha de liquidez puente** (la obra se paga en el año 0 y las ayudas se cobran entre 12 y 24 meses después) y por la regla fiscal real del **IRPF** (solo deduce sobre la base pagada descontando la subvención percibida). |
| 4 | ¿Por qué el prototipo `santacara-presupuestos` no resolvía esto? | Porque nació acoplado a un caso municipal único, sin modelo de partidas, sin cálculo energético ni flujo de caja plurianual. |
| 5 | **Problema raíz** | Se trataba la rehabilitación como un **presupuesto estático por m²**, cuando en realidad es un **sistema financiero-energético dinámico con acoplamientos entre partidas, tramos de ahorro EPNR, fiscalidad y flujos de caja**. |

### Actores del sistema

#### Actores directos
| Actor | Rol en el sistema | Objetivo / Criterio de decisión |
| :--- | :--- | :--- |
| **Propietario / Promotor** | Invierte capital propio o financiado y habita/explota la vivienda. | Minimizar desembolso inicial neto, asegurar liquidez puente y acortar el payback. |
| **Técnico / Arquitecto / Agente rehabilitador** | Diseña paquetes de partidas y emite el CEE inicial y final. | Alcanzar el salto de consumo EPNR mínimo que desbloquea cada tramo de ayuda sin sobredimensionar CAPEX. |
| **Administración pública (Estado / CCAA / Ayuntamiento)** | Gestiona programas NextGen/PREE, deducciones IRPF y bonificaciones IBI/ICIO. | Maximizar ahorro energético y descarbonización por euro público invertido. |

#### Actores indirectos
| Actor | Influencia sobre el sistema |
| :--- | :--- |
| **Entidad financiera** | Tipo de interés, plazo (años) y porcentaje financiado del préstamo verde o hipotecario. |
| **Mercado energético y de construcción** | Evolución del precio kWh (€/kWh), inflación energética y costes unitarios de obra (€/m²). |
| **Sucesores / CAEs (Certificados de Ahorro Energético)** | Monetización adicional del kWh final ahorrado mediante sujetos obligados/delegados. |

### Límites y escalas del sistema
- **Dentro del modelo (`simulador/`)**: catálogo paramétrico de partidas (envolvente, instalaciones térmicas, FV/batería, habitabilidad), consumo base por zona climática CTE y letra CEE, ahorro energético multiplicativo, regímenes territoriales configurables, deducción IRPF con regla anti-doble-cómputo, financiación sistema francés, liquidez puente, Payback simple/descontado, VAN, TIR y optimizador de paquetes.
- **Fuera del modelo (variables de entorno/contexto)**: variaciones de ordenanza municipal concreta de IBI/ICIO no configuradas por el usuario, elegibilidad subjetiva por renta (vulnerabilidad económica severa hasta 100%, integrable en futuras iteraciones), y disponibilidad presupuestaria instantánea de cada convocatoria autonómica.
- **Escalas**: **Micro** (vivienda unifamiliar o piso individual), **Meso** (edificio plurifamiliar o vivienda rural municipal), **Macro** (comparativa paramétrica entre regímenes territoriales).

---

## 2. Fase 2 CPS — Fenomenología, Bucles Causales y Diagrama Forrester

La rehabilitación financiera está gobernada por cuatro bucles sistémicos principales:

1. **Bucle R1 (Refuerzo — Efecto Escalón de Subvención):**  
   `Más partidas energéticas (envolvente + aerotermia)` → `Mayor ahorro % en EPNR` → `Salto a tramo superior (p. ej. 45% → 60% de ahorro)` → `Salto del % de ayuda pública (40% → 65-80%)` → `Menor coste neto para el propietario` → `Viabilidad de ejecutar un paquete más ambicioso`.
2. **Bucle B1 (Compensación — Rendimientos Decrecientes y Topes Legales):**  
   `Acumulación de partidas` → `Mayor ahorro bruto, pero menor ahorro marginal por cada euro añadido (efecto multiplicativo)` + `Superación del tope máximo de ayuda por vivienda` → `El coste marginal crece más rápido que la subvención` → `Se alarga el payback marginal` (evita sobredimensionar).
3. **Bucle B2 (Compensación — Tensión de Liquidez Puente y Regla Fiscal IRPF):**  
   `Mayor subvención esperada` → `Mayor desfase temporal entre pago de obra (Año 0) y cobro de ayuda (Meses 12-24)` + `Reducción de la base deducible de IRPF (CAPEX elegible - Subvención)` → `Necesidad de capital puente o préstamo temporal` → `Freno a paquetes de alto CAPEX si no hay financiación`.
4. **Bucle R2 (Refuerzo — Ahorro Energético Compuesto):**  
   `Menor demanda térmica + Autoconsumo FV` × `Inflación anual del precio de la energía` → `Ahorro anual creciente en €` → `Flujo de caja acumulado positivo más temprano` → `Mayor VAN y TIR`.

```mermaid
flowchart LR
  P["Partidas de Obra<br/>(CAPEX Elegible + Habitabilidad)"] -->|"+ Ahorro EPNR (multiplicativo)"| E["Reducción EPNR y Salto CEE"]
  E -->|"R1: Desbloqueo de Tramo"| S["Subvenciones Públicas + CAEs"]
  P -->|"B1: Topes Máximos €"| S
  P -->|"CAPEX - Subvención"| IRPF["Deducción IRPF (20% / 40% / 60%)"]
  S -->|"- Base Deducible"| IRPF
  P -->|"Salida Año 0"| LIQ["Necesidad Liquidez Puente"]
  S -->|"Entrada diferida Año 1-2"| CF["Flujo de Caja Acumulado"]
  E -->|"R2: Ahorro anual × Inflación"| CF
  FIN["Préstamo (Sistema Francés)"] -->|"- Cuota anual + Liquidez"| CF
  IRPF -->|"Entrada Año 1"| CF
  CF -->|"Payback / VAN / TIR"| OPT["Optimizador Multi-Escenario"]
```

---

## 3. Fase 3 CPS — Variables del Sistema (Stocks, Flujos y Parámetros)

| Tipo | Variable | Definición en `simulador/engine.py` |
| :--- | :--- | :--- |
| **Stock** | `flujo_acumulado(t)` (€) | Saldo acumulado desde el año `0` hasta `horizonte_anos` (`t = 0..25`), incorporando capital propio desembolsado, cobro diferido de subvenciones e IRPF, ahorro energético anual, cuota del préstamo, mantenimiento/reposición FV y bonificación IBI/ICIO. |
| **Stock** | `capital_vivo_prestamo(t)` (€) | Saldo pendiente del préstamo de rehabilitación bajo amortización francesa constante. |
| **Stock** | `liquidez_puente_requerida` (€) | Desembolso máximo que debe cubrir el promotor antes de percibir subvenciones e IRPF (`inversion_total - importe_financiado`). |
| **Flujo entrada** | `ahorro_energetico_anual(t)` (€/año) | Suma de ahorro térmico, ahorro eléctrico por climatización eficiente y autoconsumo/excedentes FV indexados por `(1 + inflacion_energia)^t`. |
| **Flujo entrada** | `subvenciones_energeticas` (€) | Ayuda principal por tramo EPNR + bono autoconsumo FV + CAEs monetizados (limitado a tope máximo por vivienda). |
| **Flujo entrada** | `deduccion_irpf` (€) | Deducción fiscal del 20%, 40% o 60% aplicada estrictamente sobre `max(0, capex_elegible_irpf - subvenciones_energeticas)` y sujeta al tope anual/plurianual del tramo. |
| **Flujo salida** | `cuota_anual_prestamo(t)` (€/año) | Cuota anual constante durante `plazo_prestamo_anos` + coste de reposición de inversor FV en el año 12 (si hay fotovoltaica). |
| **Parámetros** | `superficie_m2`, `zona_climatica` (`A`-`E`), `regimen_territorial`, `letra_actual`, `precio_kwh`, `tasa_descuento`, `inflacion_energia` | Variables exógenas de vivienda, clima, marco normativo y entorno macroeconómico. |

---

## 4. Fase 4 CPS — Criterios de Generalización (Mapeo 1-a-1 desde `santacara-presupuestos`)

Cada elemento acoplado del repositorio original tiene un criterio explícito de generalización implementado en el nuevo sistema:

| Elemento en `santacara-presupuestos` | Criterio de generalización en `simulador-rehabilitacion` | Módulo destino |
| :--- | :--- | :--- |
| Identidad `"Santacara Sostenible / Casa del Médico"` | Marca neutral orientada a vivienda general con 4 presets representativos (Vivienda Rural Unifamiliar, Piso Urbano Bloque, Unifamiliar con Cubierta Soleada, Reforma Integral Habitabilidad). | `simulador/catalog.py`, `web/index.html` |
| Clase `AgenteNavarra` acoplada a normativa única | Motor desacoplado con 4 regímenes territoriales paramétricos (`espana_general`, `rural_reto_demografico`, `navarra_foral`, `personalizado`) configurables por el usuario. | `simulador/catalog.py`, `simulador/engine.py` |
| Presupuesto plano `m2 * 1200` desde JSON 404 | Catálogo de 7 partidas estructuradas en 4 categorías (`envolvente`, `climatizacion`, `renovables`, `habitabilidad`) con cálculo por m² o importe fijo y separación estricta de elegibilidad. | `simulador/catalog.py`, `simulador/engine.py` |
| Regla `porc = 0.70 if l_act >= 'E' and l_obj <= 'B' else 0.20` | Modelo energético multiplicativo (`1 - ∏(1 - r_i)`) que calcula reducción de demanda, reducción de EPNR, nueva letra energética estimada y aplica tramos de subvención + topes + CAEs + IRPF + IBI/ICIO. | `simulador/engine.py` |
| Sin optimización ni plazos de amortización | Optimizador multi-escenario que compara paquetes combinatorios reales frente a la configuración actual y calcula Payback simple, Payback descontado, VAN y TIR. | `simulador/optimizer.py` |
| Scraping obligatorio Tracasa Navarra | Integración opcional: la superficie es editable manualmente; el asistente de Catastro ofrece consulta segura Navarra (validación numérica estricta) + validador de Referencia Catastral estatal (14/20 chars). | `simulador/catastro.py`, `api/main.py` |
| Clave Groq literal `"en archivo .evi"` y prompt `"Documento X / Subvención Y"` | Informe ejecutivo determinista completo siempre operativo (diagnóstico, alerta liquidez puente, checklist cronológico de trámites); enriquecimiento narrativo opcional vía `os.getenv("GROQ_API_KEY")`. | `simulador/report.py` |
| Interfaz monolítica Streamlit (`app.py`) | API REST tipada con FastAPI + interfaz web estática de producción (Chart.js, presets, tabla de partidas, optimizador, informe imprimible, export/import JSON). | `api/main.py`, `web/` |

---

## 5. Fase 5 CPS — Hoja de Ruta y Verificación

1. **Iteración 1 (Actual — Producción v1):** Motor financiero determinista, API REST, optimizador de escenarios, frontend web responsive, análisis sistémico CPS, suite de tests unitarios/integración y despliegue en Railway.
2. **Iteración 2 (Evolución futura):** Importación de presupuestos reales en CSV/BC3, cálculo de edificio plurifamiliar completo con reparto por coeficiente de participación, conexión directa con API pública de Sede Electrónica del Catastro estatal (SEC) y comparador de convocatorias autonómicas actualizables vía JSON.
