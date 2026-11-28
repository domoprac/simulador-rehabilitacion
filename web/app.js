(function () {
  "use strict";

  const state = {
    presets: [],
    currentInput: null,
    lastResult: null,
    lastOptimize: null,
    lastReport: null,
    activeTab: "partidas",
    charts: {
      waterfall: null,
      cashflow: null,
      optimizer: null,
    },
    debounceTimer: null,
  };

  const fmtEUR = (v) =>
    new Intl.NumberFormat("es-ES", {
      style: "currency",
      currency: "EUR",
      maximumFractionDigits: 0,
    }).format(Number(v || 0));

  const fmtNum = (v, dec = 1) =>
    new Intl.NumberFormat("es-ES", {
      minimumFractionDigits: dec,
      maximumFractionDigits: dec,
    }).format(Number(v || 0));

  const el = (id) => document.getElementById(id);

  function readFormIntoInput() {
    if (!state.currentInput) return null;
    const inp = state.currentInput;
    inp.nombre_proyecto = el("nombre-proyecto").value.trim() || "Vivienda en rehabilitación";
    inp.superficie_m2 = Math.max(15, Number(el("superficie-m2").value) || 120);
    inp.tipo_vivienda = el("tipo-vivienda").value;
    inp.zona_climatica = el("zona-climatica").value;
    inp.letra_actual = el("letra-actual").value;
    inp.regimen_territorial = el("regimen-territorial").value;
    inp.subvencion_personalizada_pct =
      inp.regimen_territorial === "personalizado" ? Number(el("subv-pers-pct").value) || 0 : null;
    inp.tope_personalizado_eur =
      inp.regimen_territorial === "personalizado" ? Number(el("tope-pers-eur").value) || 0 : null;
    inp.aplicar_irpf = el("aplicar-irpf").checked;
    inp.aplicar_caes = el("aplicar-caes").checked;
    inp.meses_cobro_subvencion = Math.max(1, Math.min(36, Number(el("meses-cobro").value) || 15));
    inp.bonificacion_icio_pct = Math.max(0, Math.min(95, Number(el("bonif-icio").value) || 0));
    inp.ibi_anual_actual = Math.max(0, Number(el("ibi-actual").value) || 0);
    inp.bonificacion_ibi_pct = Math.max(0, Math.min(100, Number(el("bonif-ibi").value) || 0));
    inp.anos_bonificacion_ibi = Math.max(0, Math.min(10, Number(el("anos-ibi").value) || 0));
    inp.financiado_pct = Math.max(0, Math.min(100, Number(el("financiado-pct").value) || 0));
    inp.interes_prestamo_pct = Math.max(0, Number(el("interes-pct").value) || 0);
    inp.plazo_prestamo_anos = Math.max(1, Number(el("plazo-anos").value) || 10);
    inp.precio_kwh_termico = Math.max(0.02, Number(el("precio-termico").value) || 0.11);
    inp.precio_kwh_electrico = Math.max(0.05, Number(el("precio-electrico").value) || 0.20);
    inp.inflacion_energia_pct = Math.max(0, Number(el("inflacion-pct").value) || 0);
    inp.tasa_descuento_pct = Math.max(0, Number(el("tasa-desc-pct").value) || 0);
    inp.horizonte_anos = Math.max(5, Math.min(40, Number(el("horizonte-anos").value) || 25));
    return inp;
  }

  function writeInputToForm(inp) {
    el("nombre-proyecto").value = inp.nombre_proyecto;
    el("superficie-m2").value = inp.superficie_m2;
    el("tipo-vivienda").value = inp.tipo_vivienda;
    el("zona-climatica").value = inp.zona_climatica;
    el("letra-actual").value = inp.letra_actual;
    el("regimen-territorial").value = inp.regimen_territorial;
    const isCustom = inp.regimen_territorial === "personalizado";
    el("custom-regimen-fields").hidden = !isCustom;
    if (isCustom) {
      el("subv-pers-pct").value = inp.subvencion_personalizada_pct ?? 50;
      el("tope-pers-eur").value = inp.tope_personalizado_eur ?? 15000;
    }
    el("aplicar-irpf").checked = Boolean(inp.aplicar_irpf);
    el("aplicar-caes").checked = Boolean(inp.aplicar_caes);
    el("meses-cobro").value = inp.meses_cobro_subvencion;
    el("bonif-icio").value = inp.bonificacion_icio_pct;
    el("ibi-actual").value = inp.ibi_anual_actual;
    el("bonif-ibi").value = inp.bonificacion_ibi_pct;
    el("anos-ibi").value = inp.anos_bonificacion_ibi;
    el("financiado-pct").value = inp.financiado_pct;
    el("interes-pct").value = inp.interes_prestamo_pct;
    el("plazo-anos").value = inp.plazo_prestamo_anos;
    el("precio-termico").value = inp.precio_kwh_termico;
    el("precio-electrico").value = inp.precio_kwh_electrico;
    el("inflacion-pct").value = inp.inflacion_energia_pct;
    el("tasa-desc-pct").value = inp.tasa_descuento_pct;
    el("horizonte-anos").value = inp.horizonte_anos;
  }

  function renderPartidasTable() {
    const tbody = el("partidas-tbody");
    tbody.innerHTML = "";
    state.currentInput.partidas.forEach((p, idx) => {
      const tr = document.createElement("tr");
      if (!p.activa) tr.classList.add("row-inactive");

      const sub = p.activa ? p.cantidad * p.coste_unitario : 0;
      const badgeClass = p.elegible_subvencion ? "badge-tag" : "badge-tag badge-muted";
      const badgeLabel = p.elegible_subvencion ? "Elegible" : "Habitabilidad";

      tr.innerHTML = `
        <td><input type="checkbox" data-idx="${idx}" class="partida-toggle" ${p.activa ? "checked" : ""} aria-label="Activar ${p.nombre}"></td>
        <td>
          <strong>${p.nombre}</strong>
          <div class="muted-note">${p.descripcion || ""}</div>
        </td>
        <td><span class="${badgeClass}">${badgeLabel}</span></td>
        <td><input type="number" data-idx="${idx}" class="partida-cantidad" min="0" step="0.5" value="${p.cantidad}" aria-label="Cantidad ${p.nombre}"> <span class="muted-note">${p.unidad}</span></td>
        <td><input type="number" data-idx="${idx}" class="partida-precio" min="0" step="10" value="${p.coste_unitario}" aria-label="Coste unitario ${p.nombre}"></td>
        <td class="num"><strong>${fmtEUR(sub)}</strong></td>
        <td class="num">${p.activa ? fmtNum(p.ahorro_epnr_pct * 100, 0) + "%" : "—"}</td>
      `;
      tbody.appendChild(tr);
    });

    tbody.querySelectorAll(".partida-toggle").forEach((chk) => {
      chk.addEventListener("change", (e) => {
        const i = Number(e.target.dataset.idx);
        state.currentInput.partidas[i].activa = e.target.checked;
        renderPartidasTable();
        scheduleSimulation();
      });
    });

    tbody.querySelectorAll(".partida-cantidad").forEach((inp) => {
      inp.addEventListener("input", (e) => {
        const i = Number(e.target.dataset.idx);
        state.currentInput.partidas[i].cantidad = Math.max(0, Number(e.target.value) || 0);
        scheduleSimulation();
      });
    });

    tbody.querySelectorAll(".partida-precio").forEach((inp) => {
      inp.addEventListener("input", (e) => {
        const i = Number(e.target.dataset.idx);
        state.currentInput.partidas[i].coste_unitario = Math.max(0, Number(e.target.value) || 0);
        scheduleSimulation();
      });
    });
  }

  function renderKPIs(res) {
    el("print-title").textContent = `Informe de Rehabilitación — ${res.nombre_proyecto}`;
    el("kpi-bruta").textContent = fmtEUR(res.inversion_total);
    el("kpi-bruta-sub").textContent = `Elegible ${fmtEUR(res.inversion_elegible)} · Habitab. ${fmtEUR(res.inversion_habitabilidad)}`;

    el("kpi-ayudas").textContent = fmtEUR(res.ayudas_y_fiscales_total);
    el("kpi-ayudas-sub").textContent = `${fmtNum(res.cobertura_ayudas_pct, 1)}% sobre inversión total`;

    el("kpi-neta").textContent = fmtEUR(res.inversion_neta_propietario);
    el("kpi-neta-sub").textContent = `Ahorro Año 1: ${fmtEUR(res.ahorro_anual_ano1)}/año`;

    el("kpi-payback").textContent =
      res.payback_simple_con_ayudas !== null ? `${fmtNum(res.payback_simple_con_ayudas, 1)} años` : `>${state.currentInput.horizonte_anos} años`;
    el("kpi-payback-sub").textContent =
      res.payback_simple_sin_ayudas !== null
        ? `Sin ayudas: ${fmtNum(res.payback_simple_sin_ayudas, 1)} años`
        : "Sin ayudas no amortiza";

    el("kpi-van").textContent = fmtEUR(res.van_con_ayudas);
    el("kpi-tir").textContent =
      res.tir_con_ayudas_pct !== null ? `TIR: ${fmtNum(res.tir_con_ayudas_pct, 1)}% (Desc. ${state.currentInput.tasa_descuento_pct}%)` : "TIR no definida";

    el("badge-letra-actual").textContent = res.letra_actual;
    el("badge-letra-final").textContent = res.letra_estimada;
    el("cee-metrics-text").textContent =
      `Ahorro EPNR ${fmtNum(res.ahorro_epnr_pct, 1)}% (${fmtNum(res.consumo_base_epnr_kwh_m2, 0)} → ${fmtNum(res.consumo_final_epnr_kwh_m2, 0)} kWh/m²·a) · ${fmtNum(res.co2_evitado_kg_ano, 0)} kg CO₂/a`;

    el("kpi-liquidez").textContent = fmtEUR(res.liquidez_puente_requerida);
    el("kpi-cuota").textContent =
      res.importe_financiado > 0
        ? `Préstamo ${fmtEUR(res.importe_financiado)} · ${fmtEUR(res.cuota_anual_prestamo)}/año`
        : "Sin financiación bancaria";

    const alertsEl = el("alerts-container");
    if (res.alertas && res.alertas.length > 0) {
      alertsEl.hidden = false;
      alertsEl.innerHTML = res.alertas.map((a) => `<div class="alert-item">${a}</div>`).join("");
    } else {
      alertsEl.hidden = true;
      alertsEl.innerHTML = "";
    }
  }

  function renderSubsidies(res) {
    const box = el("subsidies-list");
    if (!res.desglose_ayudas || res.desglose_ayudas.length === 0) {
      box.innerHTML = `<p class="muted-note">No hay subvenciones ni incentivos fiscales activos para esta configuración.</p>`;
      return;
    }
    box.innerHTML = res.desglose_ayudas
      .map(
        (d) => `
      <article class="subsidy-card">
        <div class="subsidy-top">
          <span><strong>${d.nombre}</strong></span>
          <strong>${fmtEUR(d.monto)}</strong>
        </div>
        <div class="subsidy-meta">${d.concepto}</div>
        <div class="subsidy-meta"><strong>Cobro:</strong> ${d.plazo_orientativo} · <strong>Trámite:</strong> ${d.tramite}</div>
      </article>`
      )
      .join("");
  }

  function renderWaterfallChart(res) {
    if (typeof Chart === "undefined") return;
    const ctx = el("chart-waterfall").getContext("2d");
    const labels = ["Bruta", "Subvención", "FV + CAEs", "IRPF", "IBI", "Neta Real"];
    const values = [
      res.inversion_total,
      -res.subvencion_principal,
      -(res.bono_autoconsumo + res.ingresos_caes),
      -res.deduccion_irpf,
      -res.bonificacion_ibi_total,
      res.inversion_neta_propietario,
    ];
    const colors = ["#0e1716", "#0f5c4a", "#1f7a63", "#2b9378", "#5eb29b", "#465350"];

    if (state.charts.waterfall) state.charts.waterfall.destroy();
    state.charts.waterfall = new Chart(ctx, {
      type: "bar",
      data: {
        labels,
        datasets: [
          {
            label: "Euros (€)",
            data: values,
            backgroundColor: colors,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          y: {
            ticks: {
              callback: (v) => `${Number(v).toLocaleString("es-ES")} €`,
            },
          },
        },
      },
    });
  }

  function renderCashflow(res) {
    const tbody = el("cashflow-tbody");
    tbody.innerHTML = res.flujo_caja
      .map(
        (r) => `
      <tr>
        <td><strong>${r.anio}</strong></td>
        <td class="num">${fmtEUR(r.ahorro_energetico)}</td>
        <td class="num">${fmtEUR(r.subvencion_cobrada)}</td>
        <td class="num">${fmtEUR(r.bonificacion_fiscal)}</td>
        <td class="num">${fmtEUR(r.cuota_prestamo)}</td>
        <td class="num">${fmtEUR(r.mantenimiento_y_reposicion)}</td>
        <td class="num">${fmtEUR(r.flujo_neto_anual)}</td>
        <td class="num"><strong>${fmtEUR(r.flujo_acumulado_con_ayudas)}</strong></td>
        <td class="num">${fmtEUR(r.flujo_acumulado_sin_ayudas)}</td>
      </tr>`
      )
      .join("");

    if (typeof Chart === "undefined") return;
    const ctx = el("chart-cashflow").getContext("2d");
    const labels = res.flujo_caja.map((r) => `Año ${r.anio}`);
    const conAyudas = res.flujo_caja.map((r) => r.flujo_acumulado_con_ayudas);
    const sinAyudas = res.flujo_caja.map((r) => r.flujo_acumulado_sin_ayudas);

    if (state.charts.cashflow) state.charts.cashflow.destroy();
    state.charts.cashflow = new Chart(ctx, {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: "Acumulado con ayudas y fiscales (€)",
            data: conAyudas,
            borderColor: "#0f5c4a",
            backgroundColor: "rgba(15, 92, 74, 0.12)",
            fill: true,
            tension: 0.2,
          },
          {
            label: "Acumulado sin subvenciones (€)",
            data: sinAyudas,
            borderColor: "#465350",
            borderDash: [6, 4],
            fill: false,
            tension: 0.2,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          y: {
            ticks: { callback: (v) => `${Number(v).toLocaleString("es-ES")} €` },
          },
        },
      },
    });
  }

  function renderOptimizer(opt) {
    state.lastOptimize = opt;
    const tbody = el("optimizer-tbody");
    tbody.innerHTML = opt.escenarios
      .map((s) => {
        const badge = s.etiqueta_optimo ? `<span class="badge-tag badge-opt">${s.etiqueta_optimo}</span>` : "—";
        const pb = s.payback_simple_con_ayudas !== null ? `${fmtNum(s.payback_simple_con_ayudas, 1)} a` : "No amort.";
        return `
        <tr>
          <td><strong>${s.nombre}</strong><div class="muted-note">${s.descripcion}</div></td>
          <td>${badge}</td>
          <td class="num">${fmtEUR(s.inversion_total)}</td>
          <td class="num">${fmtEUR(s.subvenciones_total)}</td>
          <td class="num"><strong>${fmtEUR(s.inversion_neta)}</strong></td>
          <td class="num">${fmtNum(s.ahorro_epnr_pct, 1)}% (${s.letra_estimada})</td>
          <td class="num">${pb}</td>
          <td class="num">${fmtEUR(s.van_con_ayudas)}</td>
          <td class="num"><button type="button" class="btn btn-secondary btn-sm apply-scenario-btn" data-id="${s.id}">Aplicar</button></td>
        </tr>`;
      })
      .join("");

    tbody.querySelectorAll(".apply-scenario-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sc = opt.escenarios.find((x) => x.id === btn.dataset.id);
        if (!sc) return;
        const activeSet = new Set(sc.partidas_activas_ids);
        state.currentInput.partidas.forEach((p) => {
          p.activa = activeSet.has(p.id);
        });
        renderPartidasTable();
        runAllUpdates();
        switchTab("partidas");
      });
    });

    if (typeof Chart === "undefined") return;
    const ctx = el("chart-optimizer").getContext("2d");
    if (state.charts.optimizer) state.charts.optimizer.destroy();
    state.charts.optimizer = new Chart(ctx, {
      type: "bar",
      data: {
        labels: opt.escenarios.map((s) => s.nombre),
        datasets: [
          {
            label: "Inversión neta (€)",
            data: opt.escenarios.map((s) => s.inversion_neta),
            backgroundColor: "#0e1716",
          },
          {
            label: "VAN 25 años (€)",
            data: opt.escenarios.map((s) => s.van_con_ayudas),
            backgroundColor: "#0f5c4a",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          y: {
            ticks: { callback: (v) => `${Number(v).toLocaleString("es-ES")} €` },
          },
        },
      },
    });
  }

  function renderReport(rep) {
    state.lastReport = rep;
    el("report-title").textContent = rep.titulo;
    el("report-summary").textContent = rep.resumen_ejecutivo;
    el("report-diagnosis").textContent = rep.diagnostico_financiero;

    if (rep.narrativa_ia) {
      el("report-ia-box").hidden = false;
      el("report-ia-text").textContent = rep.narrativa_ia;
    } else {
      el("report-ia-box").hidden = true;
    }

    el("checklist-tbody").innerHTML = rep.checklist_tramites
      .map(
        (c) => `
      <tr>
        <td><strong>${c.fase}</strong></td>
        <td>${c.hito}</td>
        <td>${c.responsable}</td>
        <td><span class="badge-tag">${c.criticidad}</span></td>
        <td>${c.detalle}</td>
      </tr>`
      )
      .join("");
  }

  async function runAllUpdates() {
    const payload = readFormIntoInput();
    if (!payload) return;
    try {
      const [simRes, optRes, repRes] = await Promise.all([
        fetch("/api/simulate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }),
        fetch("/api/optimize", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }),
        fetch("/api/report", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ input: payload, usar_ia: false }),
        }),
      ]);

      if (simRes.ok) {
        const res = await simRes.json();
        state.lastResult = res;
        renderKPIs(res);
        renderSubsidies(res);
        renderWaterfallChart(res);
        renderCashflow(res);
      }
      if (optRes.ok) {
        renderOptimizer(await optRes.json());
      }
      if (repRes.ok) {
        renderReport(await repRes.json());
      }
    } catch (err) {
      console.error("Error al simular:", err);
    }
  }

  function scheduleSimulation() {
    clearTimeout(state.debounceTimer);
    state.debounceTimer = setTimeout(runAllUpdates, 120);
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.dataset.tab === tabName;
      b.classList.toggle("is-active", active);
      b.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      const active = p.id === `tab-${tabName}`;
      p.hidden = !active;
      p.classList.toggle("is-active", active);
    });
  }

  function bindEvents() {
    el("preset-select").addEventListener("change", (e) => {
      const preset = state.presets.find((p) => p.id === e.target.value);
      if (!preset) return;
      state.currentInput = JSON.parse(JSON.stringify(preset.input));
      writeInputToForm(state.currentInput);
      renderPartidasTable();
      runAllUpdates();
    });

    el("regimen-territorial").addEventListener("change", () => {
      el("custom-regimen-fields").hidden = el("regimen-territorial").value !== "personalizado";
      scheduleSimulation();
    });

    const fieldIds = [
      "nombre-proyecto",
      "superficie-m2",
      "tipo-vivienda",
      "zona-climatica",
      "letra-actual",
      "subv-pers-pct",
      "tope-pers-eur",
      "aplicar-irpf",
      "aplicar-caes",
      "meses-cobro",
      "bonif-icio",
      "ibi-actual",
      "bonif-ibi",
      "anos-ibi",
      "financiado-pct",
      "interes-pct",
      "plazo-anos",
      "precio-termico",
      "precio-electrico",
      "inflacion-pct",
      "tasa-desc-pct",
      "horizonte-anos",
    ];
    fieldIds.forEach((fid) => {
      const node = el(fid);
      if (node) {
        node.addEventListener("input", scheduleSimulation);
        node.addEventListener("change", scheduleSimulation);
      }
    });

    el("btn-recalcular-mediciones").addEventListener("click", () => {
      const m2 = Math.max(15, Number(el("superficie-m2").value) || 120);
      const tipo = el("tipo-vivienda").value;
      const multFach = tipo === "unifamiliar" ? 1.15 : 0.55;
      const multCub = tipo === "unifamiliar" ? 0.75 : 0.35;
      state.currentInput.partidas.forEach((p) => {
        if (p.id === "envolvente_sate") p.cantidad = Math.round(m2 * multFach * 10) / 10;
        if (p.id === "cubierta_aislamiento") p.cantidad = Math.round(m2 * multCub * 10) / 10;
        if (p.id === "ventanas_eficientes") p.cantidad = Math.round(m2 * 0.16 * 10) / 10;
      });
      renderPartidasTable();
      runAllUpdates();
    });

    el("btn-validar-ref").addEventListener("click", async () => {
      const ref = el("ref-catastral").value.trim();
      if (!ref) return;
      const resp = await fetch(`/api/catastro/validar?referencia=${encodeURIComponent(ref)}`);
      const data = await resp.json();
      el("ref-feedback").textContent = data.valida
        ? `Referencia válida: ${data.tipo}`
        : "Referencia no válida (debe tener 14 o 20 caracteres alfanuméricos).";
    });

    el("btn-navarra-catastro").addEventListener("click", async () => {
      const m = Number(el("nav-muni").value) || 220;
      const po = Number(el("nav-pol").value) || 7;
      const pa = Number(el("nav-par").value) || 1097;
      el("navarra-feedback").textContent = "Consultando Catastro de Navarra...";
      const resp = await fetch(`/api/catastro/navarra?municipio=${m}&poligono=${po}&parcela=${pa}`);
      const data = await resp.json();
      el("navarra-feedback").textContent = data.mensaje;
      if (data.encontrado && data.superficie_m2) {
        el("superficie-m2").value = data.superficie_m2;
        scheduleSimulation();
      }
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    el("btn-refresh-report").addEventListener("click", runAllUpdates);
    el("btn-print").addEventListener("click", () => window.print());
    el("btn-report-print").addEventListener("click", () => window.print());

    el("btn-export-json").addEventListener("click", () => {
      const payload = readFormIntoInput();
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "escenario-rehabilitacion.json";
      a.click();
      URL.revokeObjectURL(url);
    });

    el("input-import-json").addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const parsed = JSON.parse(String(reader.result));
          if (parsed && Array.isArray(parsed.partidas)) {
            state.currentInput = parsed;
            writeInputToForm(state.currentInput);
            renderPartidasTable();
            runAllUpdates();
          }
        } catch (err) {
          console.error("JSON inválido", err);
        }
      };
      reader.readAsText(file);
    });
  }

  async function init() {
    bindEvents();
    const resp = await fetch("/api/presets");
    const data = await resp.json();
    state.presets = data.presets || [];
    const sel = el("preset-select");
    state.presets.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = p.nombre;
      sel.appendChild(opt);
    });

    if (state.presets.length > 0) {
      state.currentInput = JSON.parse(JSON.stringify(state.presets[0].input));
      writeInputToForm(state.currentInput);
      renderPartidasTable();
      await runAllUpdates();
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
