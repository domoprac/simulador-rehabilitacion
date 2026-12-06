(function () {
  "use strict";

  const STORAGE_KEYS = {
    authToken: "cps_auth_token",
    sessionId: "cps_assistant_session_id",
    pendingOrderId: "cps_pending_order_id",
    guideDismissed: "cps_guide_dismissed",
    classicSessionId: "cps_classic_session_id",
    classicFingerprint: "cps_classic_fingerprint",
    checkoutOrigin: "cps_checkout_origin",
  };

  function storageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      if (value === null || value === undefined || value === "") {
        window.localStorage.removeItem(key);
      } else {
        window.localStorage.setItem(key, String(value));
      }
    } catch (_) {
      // Ignore storage quota/privacy mode errors
    }
  }

  function storageRemove(key) {
    try {
      window.localStorage.removeItem(key);
    } catch (_) {
      // Ignore storage errors
    }
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatAssistantText(text) {
    const safe = escapeHtml(text);
    return safe
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/\r?\n/g, "<br>");
  }

  const state = {
    presets: [],
    currentInput: null,
    lastResult: null,
    lastOptimize: null,
    lastReport: null,
    activeTab: "partidas",
    mode: "classic",
    charts: {
      waterfall: null,
      cashflow: null,
      optimizer: null,
    },
    debounceTimer: null,
    auth: {
      user: null,
      token: storageGet(STORAGE_KEYS.authToken) || null,
      modalMode: "login",
      pendingPostAuthCheckout: null,
    },
    paymentConfig: {
      loaded: false,
      price_cents: 1900,
      price_eur: 19.0,
      currency: "eur",
      stripe_configured: false,
    },
    classicReport: {
      sessionId: storageGet(STORAGE_KEYS.classicSessionId) || null,
      fingerprint: storageGet(STORAGE_KEYS.classicFingerprint) || null,
      unlocked: false,
      fullReport: null,
    },
    assistant: {
      sessionId: storageGet(STORAGE_KEYS.sessionId) || null,
      pendingOrderId: storageGet(STORAGE_KEYS.pendingOrderId) || null,
      pendingPaymentConfirm: null,
      messages: [],
      collectedParams: {},
      catastroResult: null,
      preliminaryEstimate: null,
      scenarioComparison: null,
      reportUnlocked: false,
      reportPriceCents: 1900,
      reportCurrency: "eur",
      fullReport: null,
      sending: false,
    },
  };

  const fmtEUR = (v) =>
    new Intl.NumberFormat("es-ES", {
      style: "currency",
      currency: "EUR",
      maximumFractionDigits: 0,
    }).format(Number(v || 0));

  const fmtCurrency = (cents, currency = "eur") => {
    const code = String(currency || "eur").toUpperCase();
    try {
      return new Intl.NumberFormat("es-ES", {
        style: "currency",
        currency: code,
      }).format(Number(cents || 0) / 100);
    } catch (_) {
      return `${fmtNum(Number(cents || 0) / 100, 2)} ${code}`;
    }
  };

  const fmtNum = (v, dec = 1) =>
    new Intl.NumberFormat("es-ES", {
      minimumFractionDigits: dec,
      maximumFractionDigits: dec,
    }).format(Number(v || 0));

  const el = (id) => document.getElementById(id);

  function extractErrorDetail(data) {
    if (!data) return "";
    if (typeof data === "string") return data;
    if (typeof data.detail === "string") return data.detail;
    if (Array.isArray(data.detail) && data.detail.length > 0) {
      return data.detail
        .map((item) => (item && item.msg ? String(item.msg) : String(item)))
        .join(" · ");
    }
    if (typeof data.message === "string") return data.message;
    return "";
  }

  function mapHttpError(status, detail, context = "") {
    if (status === 401) {
      if (context === "login") return detail || "Correo o contraseña incorrectos.";
      return "Inicia sesión para continuar con tu informe.";
    }
    if (status === 402) {
      return "Informe bloqueado: completa el pago para desbloquear el informe completo.";
    }
    if (status === 403) {
      return "Esta sesión o pedido pertenece a otra cuenta de usuario.";
    }
    if (status === 404) {
      return "No se encontró la sesión o el pedido solicitado.";
    }
    if (status === 409) {
      if (context === "register") return "Ya existe una cuenta registrada con ese correo electrónico.";
      if (context === "checkout") return "Este informe ya está desbloqueado. Cargando informe completo...";
      return detail || "Conflicto con el estado actual.";
    }
    if (status === 422) {
      return detail || "Revisa los datos introducidos (hay campos inválidos o incompletos).";
    }
    if (status === 502) {
      return "Error temporal de comunicación con Stripe. Inténtalo de nuevo en unos segundos.";
    }
    if (status === 503) {
      return "La pasarela de pago Stripe no está configurada en este servidor.";
    }
    return detail || "No se pudo completar la operación. Inténtalo de nuevo.";
  }

  async function apiFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (!headers.has("Accept")) {
      headers.set("Accept", "application/json");
    }
    if (state.auth.token && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${state.auth.token}`);
    }
    const resp = await fetch(url, {
      ...options,
      headers,
      credentials: "same-origin",
    });
    const contentType = resp.headers.get("content-type") || "";
    let data = null;
    let text = "";
    if (contentType.includes("application/json")) {
      try {
        data = await resp.json();
      } catch (_) {
        data = null;
      }
    } else {
      try {
        text = await resp.text();
      } catch (_) {
        text = "";
      }
    }
    const detail = extractErrorDetail(data) || (text && !text.startsWith("<!") ? text : "");
    return {
      ok: resp.ok,
      status: resp.status,
      data,
      text,
      detail,
    };
  }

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
    updateSidebarSummaries(inp);
    return inp;
  }

  function updateSidebarSummaries(inp) {
    if (!inp) return;
    const fiscalMeta = el("summary-fiscal-meta");
    if (fiscalMeta) {
      const irpfTxt = inp.aplicar_irpf ? "IRPF" : "Sin IRPF";
      const caesTxt = inp.aplicar_caes ? "CAEs" : "Sin CAEs";
      fiscalMeta.textContent = `${irpfTxt} + ${caesTxt} · ICIO ${Number(inp.bonificacion_icio_pct || 0)}% · IBI ${Number(inp.bonificacion_ibi_pct || 0)}%`;
    }
    const financeMeta = el("summary-finance-meta");
    if (financeMeta) {
      financeMeta.textContent = `${Number(inp.financiado_pct || 0)}% financ. · ${Number(inp.plazo_prestamo_anos || 10)}a · ${Number(inp.horizonte_anos || 25)}a horiz.`;
    }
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
    updateSidebarSummaries(inp);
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
        <td><input type="checkbox" data-idx="${idx}" class="partida-toggle" ${p.activa ? "checked" : ""} aria-label="Activar ${escapeHtml(p.nombre)}"></td>
        <td>
          <strong>${escapeHtml(p.nombre)}</strong>
          <div class="muted-note">${escapeHtml(p.descripcion || "")}</div>
        </td>
        <td><span class="${badgeClass}">${badgeLabel}</span></td>
        <td><input type="number" data-idx="${idx}" class="partida-cantidad" min="0" step="0.5" value="${Number(p.cantidad) || 0}" aria-label="Cantidad ${escapeHtml(p.nombre)}"> <span class="muted-note">${escapeHtml(p.unidad)}</span></td>
        <td><input type="number" data-idx="${idx}" class="partida-precio" min="0" step="10" value="${Number(p.coste_unitario) || 0}" aria-label="Coste unitario ${escapeHtml(p.nombre)}"></td>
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
      alertsEl.innerHTML = res.alertas.map((a) => `<div class="alert-item">${escapeHtml(a)}</div>`).join("");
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
          <span><strong>${escapeHtml(d.nombre)}</strong></span>
          <strong>${fmtEUR(d.monto)}</strong>
        </div>
        <div class="subsidy-meta">${escapeHtml(d.concepto)}</div>
        <div class="subsidy-meta"><strong>Cobro:</strong> ${escapeHtml(d.plazo_orientativo)} · <strong>Trámite:</strong> ${escapeHtml(d.tramite)}</div>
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
    const colors = ["#162133", "#b84a27", "#1e4b7a", "#246b56", "#d97706", "#556173"];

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
            borderColor: "#b84a27",
            backgroundColor: "rgba(184, 74, 39, 0.13)",
            fill: true,
            tension: 0.2,
          },
          {
            label: "Acumulado sin subvenciones (€)",
            data: sinAyudas,
            borderColor: "#1e4b7a",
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
        const badge = s.etiqueta_optimo ? `<span class="badge-tag badge-opt">${escapeHtml(s.etiqueta_optimo)}</span>` : "—";
        const pb = s.payback_simple_con_ayudas !== null ? `${fmtNum(s.payback_simple_con_ayudas, 1)} a` : "No amort.";
        return `
        <tr>
          <td><strong>${escapeHtml(s.nombre)}</strong><div class="muted-note">${escapeHtml(s.descripcion)}</div></td>
          <td>${badge}</td>
          <td class="num">${fmtEUR(s.inversion_total)}</td>
          <td class="num">${fmtEUR(s.subvenciones_total)}</td>
          <td class="num"><strong>${fmtEUR(s.inversion_neta)}</strong></td>
          <td class="num">${fmtNum(s.ahorro_epnr_pct, 1)}% (${escapeHtml(s.letra_estimada)})</td>
          <td class="num">${pb}</td>
          <td class="num">${fmtEUR(s.van_con_ayudas)}</td>
          <td class="num"><button type="button" class="btn btn-secondary btn-sm apply-scenario-btn" data-id="${escapeHtml(s.id)}">Aplicar</button></td>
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
            backgroundColor: "#162133",
          },
          {
            label: "VAN 25 años (€)",
            data: opt.escenarios.map((s) => s.van_con_ayudas),
            backgroundColor: "#b84a27",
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

    const allChecklist = Array.isArray(rep.checklist_tramites) ? rep.checklist_tramites : [];
    const unlockedCurrent = isClassicReportUnlockedForCurrent();
    const visibleChecklist = unlockedCurrent ? allChecklist : allChecklist.slice(0, 3);

    const previewBadge = el("checklist-preview-badge");
    if (previewBadge) {
      previewBadge.textContent = unlockedCurrent
        ? `Completo (${allChecklist.length})`
        : `Vista previa (${visibleChecklist.length} de ${allChecklist.length})`;
    }
    const previewNote = el("checklist-preview-note");
    if (previewNote) {
      previewNote.hidden = unlockedCurrent;
    }

    el("checklist-tbody").innerHTML = visibleChecklist
      .map(
        (c) => `
      <tr>
        <td><strong>${escapeHtml(c.fase)}</strong></td>
        <td>${escapeHtml(c.hito)}</td>
        <td>${escapeHtml(c.responsable)}</td>
        <td><span class="badge-tag">${escapeHtml(c.criticidad)}</span></td>
        <td>${escapeHtml(c.detalle)}</td>
      </tr>`
      )
      .join("");
  }

  async function runAllUpdates() {
    const payload = readFormIntoInput();
    if (!payload) return;
    updateClassicPaywallUI();
    try {
      const [simRes, optRes, repRes] = await Promise.all([
        fetch("/api/simulate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(payload),
        }),
        fetch("/api/optimize", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(payload),
        }),
        fetch("/api/report", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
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
      b.tabIndex = active ? 0 : -1;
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
      const resp = await fetch(`/api/catastro/validar?referencia=${encodeURIComponent(ref)}`, {
        credentials: "same-origin",
      });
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
      const resp = await fetch(`/api/catastro/navarra?municipio=${m}&poligono=${po}&parcela=${pa}`, {
        credentials: "same-origin",
      });
      const data = await resp.json();
      el("navarra-feedback").textContent = data.mensaje;
      if (data.encontrado && data.superficie_m2) {
        el("superficie-m2").value = data.superficie_m2;
        scheduleSimulation();
      }
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      btn.addEventListener("keydown", (e) => {
        const tabs = Array.from(document.querySelectorAll(".tab-btn"));
        const index = tabs.indexOf(btn);
        let nextIndex = index;
        if (e.key === "ArrowRight") nextIndex = (index + 1) % tabs.length;
        else if (e.key === "ArrowLeft") nextIndex = (index - 1 + tabs.length) % tabs.length;
        else if (e.key === "Home") nextIndex = 0;
        else if (e.key === "End") nextIndex = tabs.length - 1;
        else return;
        e.preventDefault();
        tabs[nextIndex].focus();
        switchTab(tabs[nextIndex].dataset.tab);
      });
    });

    el("btn-refresh-report").addEventListener("click", runAllUpdates);
    el("btn-print").addEventListener("click", handleClassicReportAction);
    el("btn-report-print").addEventListener("click", handleClassicReportAction);
    el("btn-classic-checkout")?.addEventListener("click", handleClassicCheckoutClick);
    el("btn-classic-open-html")?.addEventListener("click", handleOpenClassicReportHtml);

    // Onboarding guide & spotlight
    el("btn-toggle-guide")?.addEventListener("click", () => {
      const guide = el("onboarding-guide");
      setGuideVisible(Boolean(guide && guide.hidden));
    });
    el("btn-dismiss-guide")?.addEventListener("click", () => setGuideVisible(false));
    document.querySelectorAll(".guide-action-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const action = btn.dataset.guideAction;
        if (action === "assistant") {
          switchMode("assistant");
          el("assistant-input")?.focus();
        } else if (action === "optimizer") {
          switchTab("optimizador");
          el("tab-optimizador")?.scrollIntoView({ behavior: "smooth", block: "start" });
        } else if (action === "report") {
          switchTab("informe");
          el("classic-paywall-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      });
    });

    el("spotlight-assistant-form")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = el("spotlight-assistant-input");
      const query = (input?.value || "").trim();
      switchMode("assistant");
      if (query) {
        if (input) input.value = "";
        sendAssistantMessage(query);
      } else {
        el("assistant-input")?.focus();
      }
    });
    document.querySelectorAll(".spotlight-chip-btn").forEach((chip) => {
      chip.addEventListener("click", () => {
        const prompt = chip.dataset.prompt || "";
        switchMode("assistant");
        if (prompt) {
          sendAssistantMessage(prompt);
        }
      });
    });
    el("btn-floating-assistant")?.addEventListener("click", () => {
      switchMode("assistant");
      el("assistant-input")?.focus();
    });
    el("btn-back-to-classic")?.addEventListener("click", () => switchMode("classic"));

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

    // Mode switching
    el("btn-mode-classic")?.addEventListener("click", () => switchMode("classic"));
    el("btn-mode-assistant")?.addEventListener("click", () => {
      switchMode("assistant");
      el("assistant-input")?.focus();
    });
    el("btn-banner-open-assistant")?.addEventListener("click", () => {
      switchMode("assistant");
      el("assistant-input")?.focus();
    });

    // Auth modal & topbar
    el("btn-open-auth")?.addEventListener("click", () => openAuthModal("login"));
    el("btn-paywall-auth")?.addEventListener("click", () => openAuthModal("login"));
    el("btn-close-auth")?.addEventListener("click", closeAuthModal);
    el("auth-modal")?.addEventListener("click", (e) => {
      if (e.target === el("auth-modal")) closeAuthModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && el("auth-modal") && !el("auth-modal").hidden) {
        closeAuthModal();
      }
    });
    el("auth-tab-login")?.addEventListener("click", () => setAuthModalMode("login"));
    el("auth-tab-register")?.addEventListener("click", () => setAuthModalMode("register"));
    el("auth-form")?.addEventListener("submit", handleAuthSubmit);
    el("btn-logout")?.addEventListener("click", handleLogout);

    // Assistant controls
    el("btn-new-session")?.addEventListener("click", resetAssistantSession);
    el("assistant-form")?.addEventListener("submit", handleAssistantSubmit);
    el("assistant-input")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        el("assistant-form").requestSubmit();
      }
    });
    document.querySelectorAll(".prompt-chip-btn").forEach((chip) => {
      chip.addEventListener("click", () => {
        const prompt = chip.dataset.prompt || "";
        if (!prompt) return;
        el("assistant-input").value = prompt;
        sendAssistantMessage(prompt);
      });
    });
    el("btn-apply-to-classic")?.addEventListener("click", applyAssistantToClassic);

    // Paywall & Report
    el("btn-paywall-checkout")?.addEventListener("click", handleCheckoutClick);
    el("btn-paywall-retry-confirm")?.addEventListener("click", () => confirmPendingPayment());
    el("btn-print-assistant-report")?.addEventListener("click", () => window.print());
    el("btn-report-html-link")?.addEventListener("click", handleOpenReportHtml);
  }

  /* =====================================================================
   * Feature F9: Mode Switch, Auth, Assistant, Catastro, Paywall & Report
   * ===================================================================== */

  const MISSING_FIELD_LABELS = {
    superficie_m2: "Superficie (m²)",
    tipo_vivienda: "Tipo de vivienda (piso o unifamiliar)",
    zona_climatica: "Provincia o zona climática",
    medidas: "Medidas de mejora (SATE, ventanas, aerotermia, etc.)",
  };

  const REGIMEN_LABELS = {
    espana_general: "España General",
    rural_reto_demografico: "Rural (<5.000 hab.)",
    navarra_foral: "Navarra Foral",
    personalizado: "Personalizado",
  };

  const WELCOME_MESSAGE =
    "¡Hola! Soy el asistente de rehabilitación de **CPS Proyectos**. Cuéntame cómo es tu vivienda (superficie en m², provincia o referencia catastral y qué obras quieres hacer) y te calcularé al instante la estimación gratuita de ayudas, comparativa de escenarios o resolveré dudas sobre el catálogo.";

  function computeClassicFingerprint(inp) {
    if (!inp) return "";
    try {
      return JSON.stringify(inp);
    } catch (_) {
      return "";
    }
  }

  function isClassicReportUnlockedForCurrent() {
    if (!state.classicReport.unlocked || !state.classicReport.sessionId || !state.currentInput) {
      return false;
    }
    return computeClassicFingerprint(state.currentInput) === state.classicReport.fingerprint;
  }

  function setGuideVisible(visible) {
    const guide = el("onboarding-guide");
    const toggleBtn = el("btn-toggle-guide");
    if (guide) guide.hidden = !visible;
    if (toggleBtn) toggleBtn.setAttribute("aria-expanded", String(Boolean(visible)));
    storageSet(STORAGE_KEYS.guideDismissed, visible ? "0" : "1");
  }

  function initGuide() {
    const dismissed = storageGet(STORAGE_KEYS.guideDismissed) === "1";
    setGuideVisible(!dismissed);
  }

  function setClassicPaywallNotice(msg, isWarning = false) {
    const box = el("classic-paywall-status");
    if (!box) return;
    if (!msg) {
      box.hidden = true;
      box.textContent = "";
      box.classList.remove("is-warning");
    } else {
      box.textContent = msg;
      box.classList.toggle("is-warning", Boolean(isWarning));
      box.hidden = false;
    }
  }

  function updateClassicPaywallUI() {
    const priceCents = state.paymentConfig.price_cents || 1900;
    const currency = state.paymentConfig.currency || "eur";
    const formattedPrice = fmtCurrency(priceCents, currency);
    const shortPrice = `${fmtNum(priceCents / 100, priceCents % 100 === 0 ? 0 : 2)} €`;

    const unlocked = isClassicReportUnlockedForCurrent();
    document.body.classList.toggle("classic-report-locked", !unlocked);

    const priceBadge = el("classic-paywall-price");
    if (priceBadge) priceBadge.textContent = formattedPrice;

    const lockedBox = el("classic-locked-box");
    const unlockedBox = el("classic-unlocked-box");
    if (lockedBox) lockedBox.hidden = unlocked;
    if (unlockedBox) unlockedBox.hidden = !unlocked;

    const btnClassicCheckout = el("btn-classic-checkout");
    if (btnClassicCheckout) {
      btnClassicCheckout.textContent = `Desbloquear Informe Final vía Stripe · ${formattedPrice}`;
    }

    const btnPrint = el("btn-print");
    if (btnPrint) {
      btnPrint.textContent = unlocked ? "Abrir Informe PDF" : `Informe Final · ${shortPrice}`;
    }

    const btnTabReport = el("btn-report-print");
    if (btnTabReport) {
      btnTabReport.textContent = unlocked
        ? "Abrir Informe Oficial (HTML / PDF)"
        : `Desbloquear Informe (${shortPrice})`;
    }
  }

  function updateAssistantStepper() {
    const stepper = el("assistant-stepper");
    if (!stepper) return;
    const hasEstimate = Boolean(state.assistant.preliminaryEstimate || state.assistant.scenarioComparison);
    const unlocked = Boolean(state.assistant.reportUnlocked && state.assistant.fullReport);

    const s1 = stepper.querySelector('[data-step="1"]');
    const s2 = stepper.querySelector('[data-step="2"]');
    const s3 = stepper.querySelector('[data-step="3"]');

    [s1, s2, s3].forEach((node) => {
      if (node) node.classList.remove("is-active", "is-done");
    });

    if (unlocked) {
      s1?.classList.add("is-done");
      s2?.classList.add("is-done");
      s3?.classList.add("is-done");
    } else if (hasEstimate) {
      s1?.classList.add("is-done");
      s2?.classList.add("is-active");
    } else {
      s1?.classList.add("is-active");
    }
  }

  function switchMode(mode) {
    const isAssistant = mode === "assistant";
    state.mode = isAssistant ? "assistant" : "classic";

    const classicView = el("classic-view");
    const assistantView = el("assistant-view");
    if (classicView) classicView.hidden = isAssistant;
    if (assistantView) assistantView.hidden = !isAssistant;
    document.body.classList.toggle("is-assistant-mode", isAssistant);

    const btnClassic = el("btn-mode-classic");
    const btnAssistant = el("btn-mode-assistant");
    if (btnClassic) {
      btnClassic.classList.toggle("is-active", !isAssistant);
      btnClassic.setAttribute("aria-pressed", String(!isAssistant));
    }
    if (btnAssistant) {
      btnAssistant.classList.toggle("is-active", isAssistant);
      btnAssistant.setAttribute("aria-pressed", String(isAssistant));
    }
  }

  function setAuthState(user, token) {
    state.auth.user = user || null;
    if (token !== undefined) {
      state.auth.token = token || null;
      if (state.auth.token) {
        storageSet(STORAGE_KEYS.authToken, state.auth.token);
      } else {
        storageRemove(STORAGE_KEYS.authToken);
      }
    }
    updateAuthUI();
  }

  function updateAuthUI() {
    const user = state.auth.user;
    const btnOpen = el("btn-open-auth");
    const chip = el("auth-user-chip");
    const emailEl = el("auth-user-email");

    if (btnOpen) btnOpen.hidden = Boolean(user);
    if (chip) chip.hidden = !user;
    if (emailEl) {
      emailEl.textContent = user ? (user.nombre ? `${user.nombre} · ${user.email}` : user.email) : "";
    }
    updatePaywallUI();
  }

  function setAuthModalMode(mode) {
    const isReg = mode === "register";
    state.auth.modalMode = isReg ? "register" : "login";
    el("auth-tab-login")?.classList.toggle("is-active", !isReg);
    el("auth-tab-register")?.classList.toggle("is-active", isReg);
    el("auth-tab-login")?.setAttribute("aria-pressed", String(!isReg));
    el("auth-tab-register")?.setAttribute("aria-pressed", String(isReg));
    const nombreField = el("auth-nombre-field");
    if (nombreField) nombreField.hidden = !isReg;
    const passInput = el("auth-password");
    if (passInput) {
      passInput.setAttribute("autocomplete", isReg ? "new-password" : "current-password");
      passInput.minLength = isReg ? 8 : 1;
      passInput.placeholder = isReg ? "Mínimo 8 caracteres" : "Introduce tu contraseña";
    }
    const submitBtn = el("btn-auth-submit");
    if (submitBtn) submitBtn.textContent = isReg ? "Crear cuenta" : "Iniciar sesión";
    const errBox = el("auth-error");
    if (errBox) {
      errBox.hidden = true;
      errBox.textContent = "";
    }
  }

  function openAuthModal(mode = "login") {
    setAuthModalMode(mode);
    const modal = el("auth-modal");
    if (modal) {
      modal.hidden = false;
      el("auth-email")?.focus();
    }
  }

  function closeAuthModal() {
    const modal = el("auth-modal");
    if (modal) modal.hidden = true;
  }

  async function handleAuthSubmit(e) {
    e.preventDefault();
    const errBox = el("auth-error");
    const submitBtn = el("btn-auth-submit");
    const isReg = state.auth.modalMode === "register";
    const email = (el("auth-email")?.value || "").trim();
    const password = el("auth-password")?.value || "";
    const nombre = (el("auth-nombre")?.value || "").trim();

    if (errBox) {
      errBox.hidden = true;
      errBox.textContent = "";
    }
    if (submitBtn) submitBtn.disabled = true;

    try {
      const endpoint = isReg ? "/api/auth/register" : "/api/auth/login";
      const body = isReg ? { email, password, nombre } : { email, password };
      const res = await apiFetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });

      if (!res.ok) {
        if (errBox) {
          errBox.textContent = mapHttpError(res.status, res.detail, isReg ? "register" : "login");
          errBox.hidden = false;
        }
        return;
      }

      setAuthState(res.data?.user || null, res.data?.access_token || null);
      if (el("auth-password")) el("auth-password").value = "";
      closeAuthModal();

      if (state.assistant.pendingPaymentConfirm) {
        await confirmPendingPayment();
      } else if (state.auth.pendingPostAuthCheckout === "classic") {
        state.auth.pendingPostAuthCheckout = null;
        await handleClassicCheckoutClick();
      } else if (state.auth.pendingPostAuthCheckout === "assistant") {
        state.auth.pendingPostAuthCheckout = null;
        await handleCheckoutClick();
      } else if (state.assistant.sessionId) {
        await restoreAssistantSession(state.assistant.sessionId, { silentNotFound: true });
      }
      if (state.classicReport.sessionId && !state.classicReport.unlocked) {
        await checkClassicUnlockedStatus(state.classicReport.sessionId);
      }
    } catch (err) {
      if (errBox) {
        errBox.textContent = "Error de red al autenticar. Inténtalo de nuevo.";
        errBox.hidden = false;
      }
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  async function handleLogout() {
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } catch (_) {
      // Clear local auth even if server call fails
    }
    setAuthState(null, null);
    state.classicReport.unlocked = false;
    state.classicReport.fullReport = null;
    updateClassicPaywallUI();
    clearAssistantSessionDisplay();
    setPaywallNotice("Sesión cerrada. Inicia sesión para acceder a informes desbloqueados.", false);
    if (state.assistant.sessionId) {
      await restoreAssistantSession(state.assistant.sessionId, { silentNotFound: true });
    }
  }

  async function fetchCurrentUser() {
    const res = await apiFetch("/api/auth/me");
    if (res.ok && res.data) {
      setAuthState(res.data, state.auth.token);
      return res.data;
    }
    if (res.status === 401) {
      setAuthState(null, null);
    }
    return null;
  }

  async function fetchPaymentConfig() {
    try {
      const res = await apiFetch("/api/payments/config");
      if (res.ok && res.data) {
        state.paymentConfig = {
          loaded: true,
          price_cents: Number(res.data.price_cents || 1900),
          price_eur: Number(res.data.price_eur || 19.0),
          currency: String(res.data.currency || "eur"),
          stripe_configured: Boolean(res.data.stripe_configured),
        };
        state.assistant.reportPriceCents = state.paymentConfig.price_cents;
        state.assistant.reportCurrency = state.paymentConfig.currency;
        updatePaywallUI();
        updateClassicPaywallUI();
      }
    } catch (_) {
      // Keep default config
    }
  }

  function showAssistantError(msg) {
    const box = el("assistant-error");
    if (!box) return;
    if (!msg) {
      box.hidden = true;
      box.textContent = "";
    } else {
      box.textContent = msg;
      box.hidden = false;
    }
  }

  function setPaywallNotice(msg, isWarning = false) {
    const box = el("paywall-status-msg");
    if (!box) return;
    if (!msg) {
      box.hidden = true;
      box.textContent = "";
      box.classList.remove("is-warning");
    } else {
      box.textContent = msg;
      box.classList.toggle("is-warning", Boolean(isWarning));
      box.hidden = false;
    }
  }

  function updateSessionBadge() {
    const badge = el("assistant-session-badge");
    if (!badge) return;
    if (state.assistant.sessionId) {
      badge.textContent = `Sesión ${state.assistant.sessionId.slice(0, 8)}`;
      badge.className = "badge-tag";
    } else {
      badge.textContent = "Nueva sesión";
      badge.className = "badge-tag badge-muted";
    }
  }

  function renderAssistantMessages(messages) {
    const thread = el("assistant-messages");
    if (!thread) return;

    const list = Array.isArray(messages) && messages.length > 0
      ? messages
      : [{ role: "assistant", content: WELCOME_MESSAGE }];

    thread.innerHTML = list
      .map((m) => {
        const isUser = m.role === "user";
        const cls = isUser ? "chat-msg chat-msg-user" : "chat-msg chat-msg-assistant";
        const label = isUser ? "Tú" : "Asistente CPS";
        const bodyHtml = isUser ? escapeHtml(m.content) : formatAssistantText(m.content);
        return `<article class="${cls}"><span class="chat-msg-meta">${label}</span><div>${bodyHtml}</div></article>`;
      })
      .join("");

    thread.scrollTop = thread.scrollHeight;
  }

  function renderMissingAndParams(needsMoreInfo, missingFields, collectedParams) {
    const missingBox = el("assistant-missing-box");
    const paramsBox = el("assistant-params-chips");

    if (missingBox) {
      const fields = Array.isArray(missingFields) ? missingFields : [];
      if (needsMoreInfo && fields.length > 0) {
        const chips = fields
          .map((f) => `<span class="missing-chip">${escapeHtml(MISSING_FIELD_LABELS[f] || f)}</span>`)
          .join("");
        missingBox.innerHTML = `<strong>Faltan datos para calcular con precisión:</strong><div class="missing-chip-list">${chips}</div>`;
        missingBox.hidden = false;
      } else {
        missingBox.hidden = true;
        missingBox.innerHTML = "";
      }
    }

    if (paramsBox) {
      const p = collectedParams || {};
      const chips = [];
      if (p.superficie_m2) chips.push(`Superficie: ${fmtNum(p.superficie_m2, 0)} m²`);
      if (p.tipo_vivienda) chips.push(`Tipología: ${p.tipo_vivienda}`);
      if (p.zona_climatica) chips.push(`Zona CTE: ${p.zona_climatica}`);
      if (p.ubicacion) chips.push(`Ubicación: ${p.ubicacion}`);
      if (p.regimen_territorial) {
        chips.push(`Régimen: ${REGIMEN_LABELS[p.regimen_territorial] || p.regimen_territorial}`);
      }
      if (p.letra_actual) chips.push(`CEE inicial: ${p.letra_actual}`);
      if (Array.isArray(p.medidas_ids) && p.medidas_ids.length > 0) {
        chips.push(`Medidas: ${p.medidas_ids.join(", ")}`);
      }
      if (p.referencia_catastral) chips.push(`Ref.: ${p.referencia_catastral}`);
      if (p.navarra_parcela && p.navarra_parcela.cod_muni) {
        chips.push(
          `Parcela Nav.: ${p.navarra_parcela.cod_muni}-${p.navarra_parcela.poligono}-${p.navarra_parcela.parcela}`
        );
      }

      if (chips.length > 0) {
        paramsBox.innerHTML = chips.map((c) => `<span class="param-chip">${escapeHtml(c)}</span>`).join("");
        paramsBox.hidden = false;
      } else {
        paramsBox.hidden = true;
        paramsBox.innerHTML = "";
      }
    }
  }

  function renderCatastroCard(cat) {
    const card = el("assistant-catastro-card");
    const badge = el("assistant-catastro-badge");
    const body = el("assistant-catastro-body");
    if (!card || !badge || !body) return;

    if (!cat) {
      card.hidden = true;
      body.innerHTML = "";
      return;
    }

    const found = Boolean(cat.encontrado);
    badge.textContent = found ? "Localizado" : cat.valida === false ? "Ref. inválida" : "Sin datos";
    badge.className = found ? "badge-tag" : "badge-tag badge-muted";

    const items = [];
    if (cat.referencia) {
      items.push(["Referencia", `${cat.referencia}${cat.tipo ? ` (${cat.tipo})` : ""}`]);
    }
    if (cat.parcela_navarra) {
      const pn = cat.parcela_navarra;
      items.push(["Parcela Navarra", `Muni ${pn.cod_muni} · Pol ${pn.poligono} · Par ${pn.parcela}`]);
    }
    if (cat.superficie_m2 !== null && cat.superficie_m2 !== undefined) {
      items.push(["Superficie", `${fmtNum(cat.superficie_m2, 1)} m²`]);
    }
    if (cat.uso) items.push(["Uso", cat.uso]);
    if (cat.municipio || cat.provincia) {
      const loc = [cat.municipio, cat.provincia].filter(Boolean).join(" · ");
      items.push(["Localización", loc]);
    }
    if (cat.fuente) items.push(["Fuente", cat.fuente]);

    const rowsHtml = items
      .map(
        ([k, v]) =>
          `<div><span class="mini-kpi-label">${escapeHtml(k)}</span><div><strong>${escapeHtml(v)}</strong></div></div>`
      )
      .join("");
    const msgHtml = cat.mensaje ? `<div class="catastro-msg">${escapeHtml(cat.mensaje)}</div>` : "";
    body.innerHTML = rowsHtml + msgHtml;
    card.hidden = false;
  }

  function renderPreliminaryEstimate(est) {
    const card = el("assistant-estimate-card");
    const body = el("assistant-estimate-body");
    const ceeBadge = el("assistant-cee-badge");
    if (!card || !body) return;

    if (!est) {
      card.hidden = true;
      body.innerHTML = "";
      return;
    }

    if (ceeBadge) {
      ceeBadge.textContent = `CEE ${est.letra_actual || "?"} → ${est.letra_estimada || "?"}`;
    }

    const paybackText =
      est.payback_simple_con_ayudas !== null && est.payback_simple_con_ayudas !== undefined
        ? `${fmtNum(est.payback_simple_con_ayudas, 1)} años`
        : "Superior al horizonte";

    const kpis = [
      ["Inversión Bruta", fmtEUR(est.inversion_total), false],
      ["Ayudas y Fiscales", fmtEUR(est.ayudas_y_fiscales_total), true],
      ["Inversión Neta Propietario", fmtEUR(est.inversion_neta_propietario), false],
      ["Cobertura de Ayudas", `${fmtNum(est.cobertura_ayudas_pct, 1)} %`, false],
      ["Ahorro EPNR / Demanda", `${fmtNum(est.ahorro_epnr_pct, 1)}% / ${fmtNum(est.ahorro_demanda_pct, 1)}%`, false],
      ["Ahorro Energía Año 1", `${fmtEUR(est.ahorro_anual_ano1)}/año`, false],
      ["Payback con Ayudas", paybackText, false],
    ];

    body.innerHTML = kpis
      .map(
        ([label, val, accent]) =>
          `<div class="mini-kpi-item${accent ? " is-accent" : ""}"><span class="mini-kpi-label">${escapeHtml(label)}</span><strong class="mini-kpi-val">${escapeHtml(val)}</strong></div>`
      )
      .join("");
    card.hidden = false;
  }

  function renderScenarioComparison(comp) {
    const card = el("assistant-comparison-card");
    const highlightsEl = el("assistant-comparison-highlights");
    const tbody = el("assistant-comparison-tbody");
    if (!card || !highlightsEl || !tbody) return;

    if (!comp || !Array.isArray(comp.escenarios) || comp.escenarios.length === 0) {
      card.hidden = true;
      highlightsEl.innerHTML = "";
      tbody.innerHTML = "";
      return;
    }

    const pills = [
      ["Mejor Payback", comp.mejor_payback?.nombre || "—"],
      ["Mayor VAN 25a", comp.mejor_van?.nombre || "—"],
      ["Mayor Cobertura", comp.mayor_cobertura?.nombre || "—"],
    ];
    highlightsEl.innerHTML = pills
      .map(
        ([lbl, val]) =>
          `<div class="highlight-pill"><span>${escapeHtml(lbl)}</span><strong>${escapeHtml(val)}</strong></div>`
      )
      .join("");

    tbody.innerHTML = comp.escenarios
      .map((s) => {
        const optTag = s.etiqueta_optimo
          ? ` <div><span class="badge-tag badge-opt">${escapeHtml(s.etiqueta_optimo)}</span></div>`
          : "";
        const pb =
          s.payback_simple_con_ayudas !== null && s.payback_simple_con_ayudas !== undefined
            ? `${fmtNum(s.payback_simple_con_ayudas, 1)} a`
            : "No amort.";
        return `
          <tr>
            <td><strong>${escapeHtml(s.nombre)}</strong>${optTag}</td>
            <td class="num">${fmtEUR(s.inversion_total)}</td>
            <td class="num">${fmtEUR(s.subvenciones_total)}</td>
            <td class="num"><strong>${fmtEUR(s.inversion_neta)}</strong></td>
            <td class="num">${fmtNum(s.ahorro_epnr_pct, 1)}% (${escapeHtml(s.letra_estimada)})</td>
            <td class="num">${escapeHtml(pb)}</td>
            <td class="num">${fmtEUR(s.van_con_ayudas)}</td>
          </tr>
        `;
      })
      .join("");
    card.hidden = false;
  }

  function updatePaywallUI() {
    const priceCents = state.assistant.reportPriceCents || state.paymentConfig.price_cents || 1900;
    const currency = state.assistant.reportCurrency || state.paymentConfig.currency || "eur";
    const formattedPrice = fmtCurrency(priceCents, currency);

    const priceLabel = el("paywall-price-label");
    if (priceLabel) priceLabel.textContent = formattedPrice;

    const lockedBox = el("paywall-locked-box");
    const unlockedBox = el("paywall-unlocked-box");
    const btnAuth = el("btn-paywall-auth");
    const btnCheckout = el("btn-paywall-checkout");

    const isUnlocked = Boolean(state.assistant.reportUnlocked && state.assistant.fullReport);
    if (lockedBox) lockedBox.hidden = isUnlocked;
    if (unlockedBox) unlockedBox.hidden = !isUnlocked;

    if (!isUnlocked) {
      const loggedIn = Boolean(state.auth.user);
      if (btnAuth) btnAuth.hidden = loggedIn;
      if (btnCheckout) {
        btnCheckout.hidden = !loggedIn;
        btnCheckout.textContent = `Desbloquear informe completo · ${formattedPrice}`;
      }
      if (loggedIn && state.paymentConfig.loaded && !state.paymentConfig.stripe_configured && !el("paywall-status-msg")?.textContent) {
        setPaywallNotice(
          "Stripe no está configurado actualmente en este servidor (STRIPE_SECRET_KEY vacío).",
          true
        );
      }
    }
    updateAssistantStepper();
  }

  function renderFullReport(payload) {
    const container = el("assistant-full-report-container");
    if (!container || !payload) return;

    const rep = payload.report || {};
    const sim = payload.simulation || {};
    const inp = payload.input || {};
    const opt = payload.optimization || {};
    const cat = payload.catastro || null;

    if (el("assistant-print-title")) {
      el("assistant-print-title").textContent = rep.titulo || "Informe Completo de Rehabilitación";
    }

    const htmlLink = el("btn-report-html-link");
    if (htmlLink && state.assistant.sessionId) {
      htmlLink.href = `/api/assistant/sessions/${encodeURIComponent(state.assistant.sessionId)}/report/html`;
    }

    const alertsHtml =
      Array.isArray(rep.alertas_liquidez) && rep.alertas_liquidez.length > 0
        ? `<div class="alerts-container">${rep.alertas_liquidez
            .map((a) => `<div class="alert-item">${escapeHtml(a)}</div>`)
            .join("")}</div>`
        : "";

    const iaHtml = rep.narrativa_ia
      ? `<div class="ia-box"><h4>Síntesis narrativa</h4><p>${formatAssistantText(rep.narrativa_ia)}</p></div>`
      : "";

    const pbText =
      sim.payback_simple_con_ayudas !== null && sim.payback_simple_con_ayudas !== undefined
        ? `${fmtNum(sim.payback_simple_con_ayudas, 1)} años`
        : "Superior al horizonte";
    const tirText =
      sim.tir_con_ayudas_pct !== null && sim.tir_con_ayudas_pct !== undefined
        ? `${fmtNum(sim.tir_con_ayudas_pct, 1)} %`
        : "N/D";

    const simKpis = [
      ["Inversión Total (c/ ICIO)", fmtEUR(sim.inversion_total)],
      ["Inversión Elegible / Habitab.", `${fmtEUR(sim.inversion_elegible)} / ${fmtEUR(sim.inversion_habitabilidad)}`],
      ["ICIO Neto", fmtEUR(sim.icio_neto)],
      ["Subvención Principal", fmtEUR(sim.subvencion_principal)],
      ["Bono Autoconsumo / CAEs", `${fmtEUR(sim.bono_autoconsumo)} / ${fmtEUR(sim.ingresos_caes)}`],
      ["IRPF / Bonificación IBI", `${fmtEUR(sim.deduccion_irpf)} / ${fmtEUR(sim.bonificacion_ibi_total)}`],
      ["Total Ayudas y Fiscales", fmtEUR(sim.ayudas_y_fiscales_total)],
      ["Inversión Neta Propietario", fmtEUR(sim.inversion_neta_propietario)],
      ["Liquidez Puente Máxima", fmtEUR(sim.liquidez_puente_requerida)],
      ["Payback con Ayudas", pbText],
      ["VAN / TIR con Ayudas", `${fmtEUR(sim.van_con_ayudas)} · ${tirText}`],
      ["Calificación CEE", `${sim.letra_actual || "?"} → ${sim.letra_estimada || "?"} (${fmtNum(sim.ahorro_epnr_pct, 1)}% EPNR)`],
    ];

    const partidaMap = new Map((inp.partidas || []).map((ip) => [ip.id, ip]));
    const partidasRows = (sim.desglose_partidas || [])
      .filter((p) => p.activa)
      .map((p) => {
        const orig = partidaMap.get(p.id);
        return `
      <tr>
        <td><strong>${escapeHtml(p.nombre)}</strong></td>
        <td>${p.elegible_subvencion ? "Elegible" : "Habitabilidad"}</td>
        <td class="num">${fmtNum(orig ? orig.cantidad : 0, 1)} ${escapeHtml(orig ? orig.unidad : "")}</td>
        <td class="num">${fmtEUR(p.subtotal)}</td>
      </tr>`;
      })
      .join("");

    const ayudasRows = (sim.desglose_ayudas || [])
      .map(
        (a) => `
      <article class="subsidy-card">
        <div class="subsidy-top"><span><strong>${escapeHtml(a.nombre)}</strong></span><strong>${fmtEUR(a.monto)}</strong></div>
        <div class="subsidy-meta">${escapeHtml(a.concepto)}</div>
        <div class="subsidy-meta"><strong>Cobro:</strong> ${escapeHtml(a.plazo_orientativo)} · <strong>Trámite:</strong> ${escapeHtml(a.tramite)}</div>
      </article>`
      )
      .join("");

    const checklistRows = (rep.checklist_tramites || [])
      .map(
        (c) => `
      <tr>
        <td><strong>${escapeHtml(c.fase)}</strong></td>
        <td>${escapeHtml(c.hito)}</td>
        <td>${escapeHtml(c.responsable)}</td>
        <td><span class="badge-tag">${escapeHtml(c.criticidad)}</span></td>
        <td>${escapeHtml(c.detalle)}</td>
      </tr>`
      )
      .join("");

    const cashflowRows = (sim.flujo_caja || [])
      .map(
        (r) => `
      <tr>
        <td><strong>${Number(r.anio)}</strong></td>
        <td class="num">${fmtEUR(r.ahorro_energetico)}</td>
        <td class="num">${fmtEUR(r.subvencion_cobrada)}</td>
        <td class="num">${fmtEUR(r.bonificacion_fiscal)}</td>
        <td class="num">${fmtEUR(r.flujo_neto_anual)}</td>
        <td class="num"><strong>${fmtEUR(r.flujo_acumulado_con_ayudas)}</strong></td>
      </tr>`
      )
      .join("");

    const optRows = (opt.escenarios || [])
      .map(
        (s) => `
      <tr>
        <td><strong>${escapeHtml(s.nombre)}</strong>${s.etiqueta_optimo ? ` <span class="badge-tag badge-opt">${escapeHtml(s.etiqueta_optimo)}</span>` : ""}</td>
        <td class="num">${fmtEUR(s.inversion_total)}</td>
        <td class="num">${fmtEUR(s.subvenciones_total)}</td>
        <td class="num"><strong>${fmtEUR(s.inversion_neta)}</strong></td>
        <td class="num">${fmtEUR(s.van_con_ayudas)}</td>
      </tr>`
      )
      .join("");

    const catHtml = cat
      ? `<div class="full-report-section">
          <h4>Datos Catastrales Registrados</h4>
          <p class="muted-note">${escapeHtml(cat.mensaje || "")}${cat.referencia ? ` · Ref.: ${escapeHtml(cat.referencia)}` : ""}${cat.superficie_m2 ? ` · ${fmtNum(cat.superficie_m2, 1)} m²` : ""}</p>
        </div>`
      : "";

    container.innerHTML = `
      <div class="full-report-section">
        <h4>${escapeHtml(rep.titulo || "Informe Ejecutivo")}</h4>
        <p class="muted-note">Proyecto: ${escapeHtml(inp.nombre_proyecto || "")} · Superficie: ${fmtNum(inp.superficie_m2, 0)} m² · Zona ${escapeHtml(inp.zona_climatica || "")} · Generado: ${escapeHtml(payload.generated_at || "")}</p>
        <p>${escapeHtml(rep.resumen_ejecutivo || "")}</p>
        <p>${escapeHtml(rep.diagnostico_financiero || "")}</p>
        ${iaHtml}
        ${alertsHtml}
      </div>

      <div class="full-report-section">
        <h4>Indicadores Financieros y Energéticos Completos</h4>
        <div class="full-report-kpis">
          ${simKpis
            .map(
              ([k, v]) =>
                `<div class="mini-kpi-item"><span class="mini-kpi-label">${escapeHtml(k)}</span><strong class="mini-kpi-val">${escapeHtml(v)}</strong></div>`
            )
            .join("")}
        </div>
      </div>

      <div class="full-report-section">
        <h4>Desglose de Partidas Activas</h4>
        <div class="table-wrap">
          <table class="data-table data-table-compact">
            <thead><tr><th>Partida</th><th>Tipo</th><th class="num">Medición</th><th class="num">Subtotal</th></tr></thead>
            <tbody>${partidasRows || '<tr><td colspan="4" class="muted-note">Sin partidas activas.</td></tr>'}</tbody>
          </table>
        </div>
      </div>

      <div class="full-report-section">
        <h4>Detalle de Subvenciones e Incentivos</h4>
        <div class="subsidies-list">${ayudasRows || '<p class="muted-note">Sin incentivos aplicables.</p>'}</div>
      </div>

      <div class="full-report-section">
        <h4>Flujo de Caja (Horizonte ${Number(inp.horizonte_anos || 25)} años)</h4>
        <div class="table-wrap">
          <table class="data-table data-table-compact">
            <thead><tr><th>Año</th><th class="num">Ahorro</th><th class="num">Subvención</th><th class="num">Fiscal</th><th class="num">Flujo neto</th><th class="num">Acum. c/ ayudas</th></tr></thead>
            <tbody>${cashflowRows}</tbody>
          </table>
        </div>
      </div>

      <div class="full-report-section">
        <h4>Checklist Cronológico de Trámites</h4>
        <div class="table-wrap">
          <table class="data-table data-table-compact">
            <thead><tr><th>Fase</th><th>Hito</th><th>Responsable</th><th>Criticidad</th><th>Detalle</th></tr></thead>
            <tbody>${checklistRows}</tbody>
          </table>
        </div>
      </div>

      ${
        optRows
          ? `<div class="full-report-section">
              <h4>Resumen del Optimizador de Escenarios</h4>
              <div class="table-wrap">
                <table class="data-table data-table-compact">
                  <thead><tr><th>Escenario</th><th class="num">Bruta</th><th class="num">Ayudas</th><th class="num">Neta</th><th class="num">VAN</th></tr></thead>
                  <tbody>${optRows}</tbody>
                </table>
              </div>
            </div>`
          : ""
      }
      ${catHtml}
    `;
  }

  async function loadFullReport(sessionId) {
    if (!sessionId) return false;
    const usarIa = Boolean(el("assistant-usar-ia")?.checked);
    const res = await apiFetch(
      `/api/assistant/sessions/${encodeURIComponent(sessionId)}/report?usar_ia=${usarIa ? "true" : "false"}`
    );

    if (res.ok && res.data) {
      state.assistant.reportUnlocked = true;
      state.assistant.fullReport = res.data;
      renderFullReport(res.data);
      setPaywallNotice("");
      if (el("btn-paywall-retry-confirm")) el("btn-paywall-retry-confirm").hidden = true;
      updatePaywallUI();
      return true;
    }

    if (res.status === 401 || res.status === 402 || res.status === 403) {
      state.assistant.reportUnlocked = false;
      state.assistant.fullReport = null;
      setPaywallNotice(mapHttpError(res.status, res.detail), res.status === 402);
      updatePaywallUI();
      return false;
    }

    setPaywallNotice(mapHttpError(res.status, res.detail), true);
    return false;
  }

  function applyAssistantTurnResponse(data, { isRestore = false } = {}) {
    if (!data) return;
    if (data.session_id) {
      state.assistant.sessionId = data.session_id;
      storageSet(STORAGE_KEYS.sessionId, data.session_id);
      updateSessionBadge();
    }

    state.assistant.collectedParams = data.collected_params || {};
    state.assistant.reportUnlocked = Boolean(data.report_unlocked);
    if (data.report_price_cents) state.assistant.reportPriceCents = Number(data.report_price_cents);
    if (data.report_currency) state.assistant.reportCurrency = String(data.report_currency);

    const intent = data.intent || data.last_intent || "";
    const keepPriorResults =
      !isRestore &&
      (intent === "consulta_catalogo" || intent === "ayuda" || intent === "consulta_catastro");

    if (data.catastro_result !== null && data.catastro_result !== undefined) {
      state.assistant.catastroResult = data.catastro_result;
    } else if (isRestore) {
      state.assistant.catastroResult = null;
    }
    renderCatastroCard(state.assistant.catastroResult);

    if (data.preliminary_estimate !== null && data.preliminary_estimate !== undefined) {
      state.assistant.preliminaryEstimate = data.preliminary_estimate;
    } else if (!keepPriorResults) {
      state.assistant.preliminaryEstimate = null;
    }
    renderPreliminaryEstimate(state.assistant.preliminaryEstimate);

    if (data.scenario_comparison !== null && data.scenario_comparison !== undefined) {
      state.assistant.scenarioComparison = data.scenario_comparison;
    } else if (!keepPriorResults) {
      state.assistant.scenarioComparison = null;
    }
    renderScenarioComparison(state.assistant.scenarioComparison);

    renderMissingAndParams(
      Boolean(data.needs_more_info),
      data.missing_fields || [],
      state.assistant.collectedParams
    );
    updatePaywallUI();
  }

  function clearAssistantSessionDisplay() {
    state.assistant.messages = [];
    state.assistant.collectedParams = null;
    state.assistant.catastroResult = null;
    state.assistant.preliminaryEstimate = null;
    state.assistant.scenarioComparison = null;
    state.assistant.reportUnlocked = false;
    state.assistant.fullReport = null;

    if (el("btn-paywall-retry-confirm")) el("btn-paywall-retry-confirm").hidden = true;
    if (el("assistant-full-report-container")) el("assistant-full-report-container").innerHTML = "";
    renderAssistantMessages([]);
    renderMissingAndParams(false, [], null);
    renderCatastroCard(null);
    renderPreliminaryEstimate(null);
    renderScenarioComparison(null);
    updatePaywallUI();
    updateAssistantStepper();
  }

  async function restoreAssistantSession(sessionId, { silentNotFound = false } = {}) {
    if (!sessionId) {
      clearAssistantSessionDisplay();
      updateSessionBadge();
      return false;
    }

    const res = await apiFetch(`/api/assistant/sessions/${encodeURIComponent(sessionId)}`);
    if (!res.ok) {
      if (res.status === 404) {
        storageRemove(STORAGE_KEYS.sessionId);
        state.assistant.sessionId = null;
        updateSessionBadge();
        clearAssistantSessionDisplay();
        if (!silentNotFound) {
          showAssistantError("La consulta guardada ya no existe. Hemos iniciado una nueva sesión.");
        }
        return false;
      }
      if (res.status === 401 || res.status === 403) {
        clearAssistantSessionDisplay();
        showAssistantError(
          res.status === 401
            ? "Esta consulta pertenece a una cuenta registrada. Inicia sesión para recuperarla o pulsa «Nueva consulta»."
            : "Esta sesión pertenece a otra cuenta de usuario. Pulsa «Nueva consulta» para iniciar otra."
        );
        return false;
      }
      showAssistantError(mapHttpError(res.status, res.detail));
      return false;
    }

    const detail = res.data;
    showAssistantError("");
    state.assistant.messages = Array.isArray(detail.messages) ? detail.messages : [];
    renderAssistantMessages(state.assistant.messages);
    applyAssistantTurnResponse(detail, { isRestore: true });

    if (detail.report_unlocked) {
      await loadFullReport(detail.session_id);
    } else {
      state.assistant.fullReport = null;
      updatePaywallUI();
    }
    return true;
  }

  async function sendAssistantMessage(rawText) {
    const text = String(rawText || "").trim();
    if (!text || state.assistant.sending) return;

    showAssistantError("");
    state.assistant.sending = true;
    const sendBtn = el("btn-assistant-send");
    const inputEl = el("assistant-input");
    if (sendBtn) sendBtn.disabled = true;

    const optimisticHistory = [...state.assistant.messages, { role: "user", content: text }];
    renderAssistantMessages(optimisticHistory);
    if (inputEl) inputEl.value = "";

    try {
      const payload = {
        session_id: state.assistant.sessionId || null,
        message: text,
        usar_ia: Boolean(el("assistant-usar-ia")?.checked),
      };
      const res = await apiFetch("/api/assistant/message", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        renderAssistantMessages(state.assistant.messages);
        if (inputEl && !inputEl.value) inputEl.value = text;
        showAssistantError(mapHttpError(res.status, res.detail));
        if (res.status === 401) openAuthModal("login");
        return;
      }

      const data = res.data;
      state.assistant.messages = [
        ...optimisticHistory,
        {
          role: "assistant",
          content: data.reply,
          metadata: {
            intent: data.intent,
            needs_more_info: data.needs_more_info,
            missing_fields: data.missing_fields,
          },
        },
      ];
      renderAssistantMessages(state.assistant.messages);
      applyAssistantTurnResponse(data, { isRestore: false });

      if (data.report_unlocked) {
        await loadFullReport(data.session_id);
      }
    } catch (_) {
      renderAssistantMessages(state.assistant.messages);
      if (inputEl && !inputEl.value) inputEl.value = text;
      showAssistantError("Error de conexión al enviar la consulta. Inténtalo de nuevo.");
    } finally {
      state.assistant.sending = false;
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  function handleAssistantSubmit(e) {
    e.preventDefault();
    const inputEl = el("assistant-input");
    if (!inputEl) return;
    sendAssistantMessage(inputEl.value);
  }

  function resetAssistantSession() {
    storageRemove(STORAGE_KEYS.sessionId);
    storageRemove(STORAGE_KEYS.pendingOrderId);
    state.assistant.sessionId = null;
    state.assistant.pendingOrderId = null;
    state.assistant.pendingPaymentConfirm = null;

    showAssistantError("");
    setPaywallNotice("");
    clearAssistantSessionDisplay();
    updateSessionBadge();
    el("assistant-input")?.focus();
  }

  function applyAssistantToClassic() {
    if (!state.currentInput) return;

    if (state.assistant.fullReport && state.assistant.fullReport.input) {
      state.currentInput = JSON.parse(JSON.stringify(state.assistant.fullReport.input));
    } else {
      const p = state.assistant.collectedParams || {};
      const cat = state.assistant.catastroResult || {};
      const inp = state.currentInput;
      const sup = Number(p.superficie_m2 || cat.superficie_m2 || inp.superficie_m2 || 120);
      const tipo = p.tipo_vivienda || inp.tipo_vivienda || "unifamiliar";

      inp.superficie_m2 = Math.max(15, Math.min(5000, Math.round(sup * 100) / 100));
      inp.tipo_vivienda = tipo;
      if (p.zona_climatica) inp.zona_climatica = p.zona_climatica;
      if (p.letra_actual) inp.letra_actual = p.letra_actual;
      if (p.regimen_territorial) inp.regimen_territorial = p.regimen_territorial;
      if (p.nombre_proyecto) {
        inp.nombre_proyecto = p.nombre_proyecto;
      } else if (p.ubicacion) {
        inp.nombre_proyecto = `Rehabilitación ${tipo} en ${p.ubicacion} (${Math.round(inp.superficie_m2)} m²)`;
      }
      if (p.financiado_pct !== null && p.financiado_pct !== undefined) inp.financiado_pct = Number(p.financiado_pct);
      if (p.interes_prestamo_pct !== null && p.interes_prestamo_pct !== undefined) {
        inp.interes_prestamo_pct = Number(p.interes_prestamo_pct);
      }
      if (p.plazo_prestamo_anos !== null && p.plazo_prestamo_anos !== undefined) {
        inp.plazo_prestamo_anos = Number(p.plazo_prestamo_anos);
      }
      if (p.aplicar_irpf !== null && p.aplicar_irpf !== undefined) inp.aplicar_irpf = Boolean(p.aplicar_irpf);
      if (p.aplicar_caes !== null && p.aplicar_caes !== undefined) inp.aplicar_caes = Boolean(p.aplicar_caes);
      if (p.subvencion_personalizada_pct !== null && p.subvencion_personalizada_pct !== undefined) {
        inp.subvencion_personalizada_pct = Number(p.subvencion_personalizada_pct);
      }
      if (p.tope_personalizado_eur !== null && p.tope_personalizado_eur !== undefined) {
        inp.tope_personalizado_eur = Number(p.tope_personalizado_eur);
      }
      if (p.referencia_catastral) {
        inp.referencia_catastral = p.referencia_catastral;
      }

      const multFach = tipo === "unifamiliar" ? 1.15 : 0.55;
      const multCub = tipo === "unifamiliar" ? 0.75 : 0.35;
      const selected = Array.isArray(p.medidas_ids) && p.medidas_ids.length > 0 ? new Set(p.medidas_ids) : null;
      inp.partidas.forEach((item) => {
        if (item.id === "envolvente_sate") item.cantidad = Math.round(inp.superficie_m2 * multFach * 10) / 10;
        if (item.id === "cubierta_aislamiento") item.cantidad = Math.round(inp.superficie_m2 * multCub * 10) / 10;
        if (item.id === "ventanas_eficientes") item.cantidad = Math.round(inp.superficie_m2 * 0.16 * 10) / 10;
        if (item.id === "fotovoltaica" && p.fotovoltaica_kwp !== null && p.fotovoltaica_kwp !== undefined) {
          item.cantidad = Number(p.fotovoltaica_kwp);
        }
        if (item.id === "habitabilidad_reforma" && p.habitabilidad_coste !== null && p.habitabilidad_coste !== undefined) {
          item.coste_unitario = Number(p.habitabilidad_coste);
        }
        if (selected) {
          item.activa = selected.has(item.id);
        }
      });
    }

    writeInputToForm(state.currentInput);
    if (state.currentInput.referencia_catastral && el("ref-catastral")) {
      el("ref-catastral").value = state.currentInput.referencia_catastral;
    }
    renderPartidasTable();
    runAllUpdates();
    switchMode("classic");
    switchTab("partidas");
  }

  async function handleCheckoutClick() {
    if (!state.assistant.sessionId) {
      setPaywallNotice("Primero envía una consulta al asistente para generar tu estimación.", true);
      return;
    }
    if (!state.auth.user) {
      state.auth.pendingPostAuthCheckout = "assistant";
      openAuthModal("login");
      return;
    }

    const btn = el("btn-paywall-checkout");
    if (btn) btn.disabled = true;
    setPaywallNotice("Preparando pasarela de pago Stripe...", false);

    try {
      const sid = state.assistant.sessionId;
      const origin = window.location.origin;
      const successUrl = `${origin}/?session_id=${encodeURIComponent(sid)}&origin=assistant&payment=success&stripe_session_id={CHECKOUT_SESSION_ID}`;
      const cancelUrl = `${origin}/?session_id=${encodeURIComponent(sid)}&origin=assistant&payment=cancel`;
      storageSet(STORAGE_KEYS.checkoutOrigin, "assistant");

      const res = await apiFetch("/api/payments/checkout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: sid,
          success_url: successUrl,
          cancel_url: cancelUrl,
        }),
      });

      if (res.status === 409) {
        setPaywallNotice(mapHttpError(409, res.detail, "checkout"), false);
        await loadFullReport(sid);
        return;
      }

      if (!res.ok) {
        setPaywallNotice(mapHttpError(res.status, res.detail, "checkout"), true);
        if (res.status === 401) openAuthModal("login");
        return;
      }

      const data = res.data || {};
      if (data.order_id) {
        state.assistant.pendingOrderId = data.order_id;
        storageSet(STORAGE_KEYS.pendingOrderId, data.order_id);
      }
      storageSet(STORAGE_KEYS.sessionId, sid);

      if (data.checkout_url) {
        window.location.assign(data.checkout_url);
      } else {
        setPaywallNotice("Stripe no devolvió URL de pago. Inténtalo de nuevo.", true);
      }
    } catch (_) {
      setPaywallNotice("Error de conexión al iniciar el pago con Stripe.", true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function confirmPendingPayment() {
    const pending = state.assistant.pendingPaymentConfirm || {
      stripe_session_id: null,
      order_id: state.assistant.pendingOrderId || null,
    };
    const body = {};
    if (pending.stripe_session_id) body.stripe_session_id = pending.stripe_session_id;
    if (pending.order_id) body.order_id = pending.order_id;

    if (!body.stripe_session_id && !body.order_id) {
      return false;
    }

    const retryBtn = el("btn-paywall-retry-confirm");
    if (retryBtn) retryBtn.disabled = true;
    setPaywallNotice("Verificando pago con Stripe...", false);

    try {
      const res = await apiFetch("/api/payments/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });

      if (res.ok && res.data && res.data.unlocked) {
        state.assistant.pendingPaymentConfirm = null;
        state.assistant.pendingOrderId = null;
        storageRemove(STORAGE_KEYS.pendingOrderId);
        if (retryBtn) retryBtn.hidden = true;

        const targetSid = res.data.assistant_session_id || state.assistant.sessionId;
        const originHint = pending.origin || storageGet(STORAGE_KEYS.checkoutOrigin) || "assistant";
        storageRemove(STORAGE_KEYS.checkoutOrigin);

        if (originHint === "classic" && targetSid) {
          state.classicReport.sessionId = targetSid;
          storageSet(STORAGE_KEYS.classicSessionId, targetSid);
          await hydrateUnlockedClassicSession(targetSid);
          switchMode("classic");
          switchTab("informe");
          setClassicPaywallNotice("");
          return true;
        }

        if (targetSid) {
          state.assistant.sessionId = targetSid;
          storageSet(STORAGE_KEYS.sessionId, targetSid);
          state.assistant.fullReport = null;
          await restoreAssistantSession(targetSid, { silentNotFound: true });
          if (!state.assistant.fullReport) {
            await loadFullReport(targetSid);
          }
        }
        if (state.assistant.reportUnlocked) {
          setPaywallNotice("");
        }
        return true;
      }

      if (res.status === 402) {
        setPaywallNotice(
          "El pago aún figura pendiente de confirmación en Stripe. Puedes reintentar la verificación.",
          true
        );
        if (retryBtn) retryBtn.hidden = false;
        return false;
      }

      setPaywallNotice(mapHttpError(res.status, res.detail), true);
      if (res.status === 401) openAuthModal("login");
      return false;
    } catch (_) {
      setPaywallNotice("Error de red al confirmar el pago. Pulsa reintentar.", true);
      if (retryBtn) retryBtn.hidden = false;
      return false;
    } finally {
      if (retryBtn) retryBtn.disabled = false;
    }
  }

  async function handleOpenReportHtml(e) {
    e.preventDefault();
    const sid = state.assistant.sessionId;
    if (!sid) return;

    const usarIa = Boolean(el("assistant-usar-ia")?.checked);
    const url = `/api/assistant/sessions/${encodeURIComponent(sid)}/report/html?usar_ia=${usarIa ? "true" : "false"}`;
    const res = await apiFetch(url, {
      headers: { Accept: "text/html" },
    });

    if (!res.ok) {
      setPaywallNotice(mapHttpError(res.status, res.detail), true);
      return;
    }

    const blob = new Blob([res.text], { type: "text/html;charset=utf-8" });
    const blobUrl = URL.createObjectURL(blob);
    const win = window.open(blobUrl, "_blank", "noopener");
    if (!win) {
      const a = document.createElement("a");
      a.href = blobUrl;
      a.download = `informe-rehabilitacion-${sid.slice(0, 8)}.html`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    }
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
  }

  async function openReportHtmlForSession(sid, onError) {
    if (!sid) return;
    const usarIa = Boolean(el("assistant-usar-ia")?.checked);
    const url = `/api/assistant/sessions/${encodeURIComponent(sid)}/report/html?usar_ia=${usarIa ? "true" : "false"}`;
    const res = await apiFetch(url, {
      headers: { Accept: "text/html" },
    });
    if (!res.ok) {
      if (typeof onError === "function") onError(mapHttpError(res.status, res.detail));
      return;
    }
    const blob = new Blob([res.text], { type: "text/html;charset=utf-8" });
    const blobUrl = URL.createObjectURL(blob);
    const win = window.open(blobUrl, "_blank", "noopener");
    if (!win) {
      const a = document.createElement("a");
      a.href = blobUrl;
      a.download = `informe-rehabilitacion-${sid.slice(0, 8)}.html`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    }
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
  }

  async function handleOpenClassicReportHtml() {
    if (!isClassicReportUnlockedForCurrent()) {
      setClassicPaywallNotice("Desbloquea primero el Informe Final para esta configuración.", true);
      return;
    }
    await openReportHtmlForSession(state.classicReport.sessionId, (err) => setClassicPaywallNotice(err, true));
  }

  function handleClassicReportAction() {
    if (isClassicReportUnlockedForCurrent()) {
      handleOpenClassicReportHtml();
      return;
    }
    switchMode("classic");
    switchTab("informe");
    el("classic-paywall-card")?.scrollIntoView({ behavior: "smooth", block: "center" });
    setClassicPaywallNotice(
      "Usar el simulador es 100 % gratis. Desbloquea el Informe Final abajo si deseas descargar el dossier oficial PDF/HTML.",
      false
    );
  }

  async function checkClassicUnlockedStatus(sid) {
    if (!sid || !state.auth.user) return false;
    const res = await apiFetch(`/api/payments/status/${encodeURIComponent(sid)}`);
    if (res.ok && res.data && res.data.unlocked) {
      return await hydrateUnlockedClassicSession(sid);
    }
    return false;
  }

  async function hydrateUnlockedClassicSession(sid) {
    if (!sid) return false;
    const res = await apiFetch(`/api/assistant/sessions/${encodeURIComponent(sid)}/report`);
    if (!res.ok || !res.data) {
      return false;
    }
    state.classicReport.sessionId = sid;
    state.classicReport.unlocked = true;
    state.classicReport.fullReport = res.data;
    if (res.data.input) {
      state.currentInput = JSON.parse(JSON.stringify(res.data.input));
      const fp = computeClassicFingerprint(state.currentInput);
      state.classicReport.fingerprint = fp;
      storageSet(STORAGE_KEYS.classicSessionId, sid);
      storageSet(STORAGE_KEYS.classicFingerprint, fp);
      writeInputToForm(state.currentInput);
      renderPartidasTable();
      await runAllUpdates();
    }
    updateClassicPaywallUI();
    if (state.lastReport) renderReport(state.lastReport);
    return true;
  }

  async function handleClassicCheckoutClick() {
    const payload = readFormIntoInput();
    if (!payload) return;

    if (!state.auth.user) {
      state.auth.pendingPostAuthCheckout = "classic";
      setClassicPaywallNotice(
        "Crea una cuenta gratuita o inicia sesión para guardar tu Informe Final y acceder a Stripe.",
        false
      );
      openAuthModal("register");
      return;
    }

    const btn = el("btn-classic-checkout");
    if (btn) btn.disabled = true;
    setClassicPaywallNotice("Preparando tu Informe Final y pasarela Stripe...", false);

    try {
      const fp = computeClassicFingerprint(payload);
      const sessRes = await apiFetch("/api/assistant/sessions/from-simulation", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input: payload }),
      });

      if (!sessRes.ok || !sessRes.data?.session_id) {
        setClassicPaywallNotice(mapHttpError(sessRes.status, sessRes.detail), true);
        return;
      }

      const sid = sessRes.data.session_id;
      state.classicReport.sessionId = sid;
      state.classicReport.fingerprint = fp;
      state.classicReport.unlocked = Boolean(sessRes.data.report_unlocked);
      storageSet(STORAGE_KEYS.classicSessionId, sid);
      storageSet(STORAGE_KEYS.classicFingerprint, fp);
      storageSet(STORAGE_KEYS.checkoutOrigin, "classic");

      if (sessRes.data.report_unlocked) {
        await hydrateUnlockedClassicSession(sid);
        return;
      }

      const origin = window.location.origin;
      const successUrl = `${origin}/?session_id=${encodeURIComponent(sid)}&origin=classic&payment=success&stripe_session_id={CHECKOUT_SESSION_ID}`;
      const cancelUrl = `${origin}/?session_id=${encodeURIComponent(sid)}&origin=classic&payment=cancel`;

      const chkRes = await apiFetch("/api/payments/checkout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: sid,
          success_url: successUrl,
          cancel_url: cancelUrl,
        }),
      });

      if (chkRes.status === 409) {
        await hydrateUnlockedClassicSession(sid);
        return;
      }

      if (!chkRes.ok) {
        setClassicPaywallNotice(mapHttpError(chkRes.status, chkRes.detail, "checkout"), true);
        if (chkRes.status === 401) openAuthModal("login");
        return;
      }

      const chkData = chkRes.data || {};
      if (chkData.order_id) {
        state.assistant.pendingOrderId = chkData.order_id;
        storageSet(STORAGE_KEYS.pendingOrderId, chkData.order_id);
      }

      if (chkData.checkout_url) {
        window.location.assign(chkData.checkout_url);
      } else {
        setClassicPaywallNotice("Stripe no devolvió URL de pago. Inténtalo de nuevo.", true);
      }
    } catch (_) {
      setClassicPaywallNotice("Error de conexión al iniciar el pago con Stripe.", true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function initAssistantAndAuth() {
    const params = new URLSearchParams(window.location.search);
    const modeParam = params.get("mode");
    const originParam = params.get("origin");
    const urlSessionId = params.get("session_id");
    const paymentParam = params.get("payment");
    const rawStripeSid = params.get("stripe_session_id");
    const validStripeSid =
      rawStripeSid && rawStripeSid !== "{CHECKOUT_SESSION_ID}" ? rawStripeSid : null;

    const isClassicReturn = originParam === "classic";

    if (urlSessionId && !isClassicReturn) {
      state.assistant.sessionId = urlSessionId;
      storageSet(STORAGE_KEYS.sessionId, urlSessionId);
    } else if (urlSessionId && isClassicReturn) {
      state.classicReport.sessionId = urlSessionId;
      storageSet(STORAGE_KEYS.classicSessionId, urlSessionId);
    }

    if (modeParam === "assistant" || (!isClassicReturn && (urlSessionId || paymentParam))) {
      switchMode("assistant");
    }

    renderAssistantMessages([]);
    updateSessionBadge();

    await Promise.all([fetchPaymentConfig(), fetchCurrentUser()]);

    if (!isClassicReturn && state.assistant.sessionId) {
      await restoreAssistantSession(state.assistant.sessionId, { silentNotFound: true });
    }
    if (state.classicReport.sessionId && state.auth.user && paymentParam !== "success") {
      await checkClassicUnlockedStatus(state.classicReport.sessionId);
    }

    if (paymentParam === "cancel") {
      if (isClassicReturn) {
        switchMode("classic");
        switchTab("informe");
        setClassicPaywallNotice("Pago cancelado. Puedes seguir usando todo el simulador gratis.", false);
      } else {
        setPaywallNotice("Pago cancelado. Tu estimación preliminar sigue disponible.", false);
      }
    } else if (paymentParam === "success") {
      const effectiveOrigin = isClassicReturn ? "classic" : (storageGet(STORAGE_KEYS.checkoutOrigin) || "assistant");
      state.assistant.pendingPaymentConfirm = {
        stripe_session_id: validStripeSid,
        order_id: state.assistant.pendingOrderId || null,
        origin: effectiveOrigin,
      };
      if (effectiveOrigin === "classic") {
        switchMode("classic");
        switchTab("informe");
      }
      if (state.auth.user) {
        await confirmPendingPayment();
      } else {
        if (effectiveOrigin === "classic") {
          setClassicPaywallNotice(
            "Inicia sesión con tu cuenta para confirmar el pago y descargar el Informe Final.",
            true
          );
        } else {
          setPaywallNotice(
            "Inicia sesión con tu cuenta para confirmar el pago y desbloquear el informe completo.",
            true
          );
        }
        openAuthModal("login");
      }
    }

    if (paymentParam || rawStripeSid || originParam) {
      const cleanParams = new URLSearchParams(window.location.search);
      cleanParams.delete("payment");
      cleanParams.delete("stripe_session_id");
      cleanParams.delete("session_id");
      cleanParams.delete("origin");
      if (state.mode === "assistant") cleanParams.set("mode", "assistant");
      const qs = cleanParams.toString();
      const cleanUrl = `${window.location.pathname}${qs ? `?${qs}` : ""}${window.location.hash}`;
      try {
        window.history.replaceState({}, "", cleanUrl);
      } catch (_) {
        // Ignore history restriction
      }
    }
  }

  async function initClassic() {
    const resp = await fetch("/api/presets", { credentials: "same-origin" });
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

  async function init() {
    bindEvents();
    initGuide();
    updateClassicPaywallUI();
    const params = new URLSearchParams(window.location.search);
    const isClassicReturn = params.get("origin") === "classic";
    if (params.get("mode") === "assistant" || (!isClassicReturn && (params.get("session_id") || params.get("payment")))) {
      switchMode("assistant");
    }
    await Promise.all([initClassic(), initAssistantAndAuth()]);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
