document.addEventListener("DOMContentLoaded", () => {
  const gateCard = document.getElementById("admin-gate-card");
  const workspace = document.getElementById("admin-workspace");
  const headerActions = document.getElementById("admin-header-actions");
  const loginForm = document.getElementById("admin-login-form");
  const loginError = document.getElementById("admin-login-error");
  const lockBtn = document.getElementById("admin-lock-btn");
  const tariffForm = document.getElementById("admin-tariff-form");
  const closeGateBtn = document.getElementById("admin-close-gate-btn");
  const checkEntryGateBtn = document.getElementById("admin-check-entry-gate-btn");
  const faultEntryGateBtn = document.getElementById("admin-fault-entry-gate-btn");
  const slotsGrid = document.getElementById("admin-slots-grid");

  let unlocked = !workspace.classList.contains("hidden");
  let tariffDirty = false;
  let pollTimer = null;
  let currentEntryFault = false;

  // Preserve admin kWh drafts and feedback badges across live 3s polls
  const dirtyKwhDrafts = new Map();
  const savedKwhFeedback = new Map();

  tariffForm.querySelectorAll("input, select").forEach((el) => {
    el.addEventListener("input", () => {
      tariffDirty = true;
    });
  });

  function setLockedUI(isLocked) {
    unlocked = !isLocked;
    gateCard.classList.toggle("hidden", !isLocked);
    workspace.classList.toggle("hidden", isLocked);
    headerActions.classList.toggle("hidden", isLocked);
    if (isLocked && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function updateKpis(slots, gate, tariffs) {
    const availableCount = slots.filter((s) => s.status === "AVAILABLE").length;
    const occupiedCount = slots.filter((s) => s.status === "OCCUPIED").length;
    const totalKwh = slots.reduce((sum, s) => sum + Number(s.ev_kwh_delivered || 0), 0);
    const evRate = Number(tariffs?.ev_rate_per_kwh ?? 12);
    const totalEvFee = slots.reduce(
      (sum, s) => sum + Number(s.charging_fee ?? Number(s.ev_kwh_delivered || 0) * evRate),
      0
    );
    const alertCount = slots.filter((s) => s.unauthorized_alert).length + (gate.entry_gate_warning ? 1 : 0);

    document.getElementById("kpi-available").textContent = `${availableCount} / ${slots.length}`;
    document.getElementById("kpi-occupied").textContent = String(occupiedCount);
    document.getElementById("kpi-ev-kwh").textContent = `${totalKwh.toFixed(2)} kWh`;
    document.getElementById("kpi-ev-fee").textContent = `${ParkLine.formatMoney(totalEvFee)} live charging`;
    document.getElementById("kpi-alerts").textContent = String(alertCount);
    document.getElementById("kpi-alerts-sub").textContent =
      alertCount > 0 ? "Action required" : "All sensors normal";
  }

  function renderSlotCards(slots, tariffs) {
    const evRate = Number(tariffs?.ev_rate_per_kwh ?? 12);

    // Build cards once or update existing cards cleanly without clobbering focused inputs
    slots.forEach((slot) => {
      let card = slotsGrid.querySelector(`.admin-slot-card[data-slot-card="${slot.slot_id}"]`);
      if (!card) {
        card = document.createElement("div");
        card.className = "admin-slot-card";
        card.dataset.slotCard = slot.slot_id;
        card.innerHTML = `
          <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px;">
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <strong data-slot-title style="font-family: var(--font-display); font-size: 1.15rem;"></strong>
              <span class="badge" data-slot-rank></span>
              <span class="badge badge-royal-solid hidden" data-slot-ev-badge>EV</span>
            </div>
            <span class="badge" data-slot-status-badge></span>
          </div>
          <div class="field-hint" data-slot-occupancy></div>
          <div style="display: flex; gap: 6px; flex-wrap: wrap;" data-slot-actions>
            <button type="button" class="btn btn-outline btn-sm" data-toggle-status="${slot.slot_id}"></button>
            <button type="button" class="btn btn-sm" data-toggle-sensor="${slot.slot_id}"></button>
            <button type="button" class="btn btn-outline btn-sm hidden" data-add-time="${slot.slot_id}">+30m Stay</button>
          </div>
          <div class="ev-control-box hidden" data-ev-box>
            <div class="ev-control-row">
              <input
                class="input mono ev-kwh-input"
                type="number"
                step="0.01"
                min="0"
                inputmode="decimal"
                data-kwh-input="${slot.slot_id}"
                aria-label="EV kWh for ${slot.slot_id}"
                placeholder="0.00"
              />
              <button type="button" class="btn btn-primary btn-sm" data-kwh-save="${slot.slot_id}">Set kWh</button>
            </div>
            <div class="ev-fee-readout">
              <span data-ev-fee-text>0.00 kWh · ₹0.00</span>
              <span class="ev-saved-note" data-ev-saved-note></span>
            </div>
          </div>
          <div class="field-hint hidden" data-non-ev-note>Non-EV Bay</div>
        `;
        slotsGrid.appendChild(card);
      }

      card.classList.toggle("is-alert", Boolean(slot.unauthorized_alert));
      card.classList.toggle("is-occupied", !slot.unauthorized_alert && slot.status === "OCCUPIED");

      card.querySelector("[data-slot-title]").textContent = slot.slot_id;
      card.querySelector("[data-slot-rank]").textContent = `${slot.wheel_type} · R${slot.distance_rank}`;
      card.querySelector("[data-slot-ev-badge]").classList.toggle("hidden", !slot.is_ev_charger);

      const statusBadge = card.querySelector("[data-slot-status-badge]");
      statusBadge.textContent = slot.unauthorized_alert ? "UNAUTH ALERT" : slot.status;
      statusBadge.className = `badge ${
        slot.unauthorized_alert
          ? "badge-danger"
          : slot.status === "OCCUPIED"
          ? "badge-amber"
          : "badge-sage"
      }`;

      const occEl = card.querySelector("[data-slot-occupancy]");
      if (slot.session_plate) {
        occEl.innerHTML = `Plate: <strong class="mono">${slot.session_plate}</strong> · ${
          slot.session_autopay ? "AutoPay ON" : "Exit QR"
        }`;
      } else {
        occEl.textContent = slot.status === "OCCUPIED" ? "Manual / Walk-in Occupied" : "Bay Empty";
      }

      const statusBtn = card.querySelector(`[data-toggle-status="${slot.slot_id}"]`);
      statusBtn.dataset.nextStatus = slot.status === "AVAILABLE" ? "OCCUPIED" : "AVAILABLE";
      statusBtn.textContent = `Mark ${slot.status === "AVAILABLE" ? "Occupied" : "Available"}`;

      const sensorBtn = card.querySelector(`[data-toggle-sensor="${slot.slot_id}"]`);
      sensorBtn.dataset.nextSensor = slot.sensor_occupied ? "0" : "1";
      sensorBtn.className = `btn btn-sm ${slot.sensor_occupied ? "btn-amber" : "btn-outline"}`;
      sensorBtn.textContent = `Sensor: ${slot.sensor_occupied ? "1 (Car)" : "0 (Clear)"}`;

      const timeBtn = card.querySelector(`[data-add-time="${slot.slot_id}"]`);
      timeBtn.classList.toggle("hidden", !slot.current_session_id);

      const evBox = card.querySelector("[data-ev-box]");
      const nonEvNote = card.querySelector("[data-non-ev-note]");
      evBox.classList.toggle("hidden", !slot.is_ev_charger);
      nonEvNote.classList.toggle("hidden", Boolean(slot.is_ev_charger));

      if (slot.is_ev_charger) {
        const kwhInput = card.querySelector(`[data-kwh-input="${slot.slot_id}"]`);
        const isFocused = document.activeElement === kwhInput;
        if (!isFocused && !dirtyKwhDrafts.has(slot.slot_id)) {
          kwhInput.value = Number(slot.ev_kwh_delivered || 0).toFixed(2);
        }
        const kwhVal = Number(slot.ev_kwh_delivered || 0);
        const feeVal =
          slot.charging_fee !== undefined ? Number(slot.charging_fee) : kwhVal * evRate;
        card.querySelector("[data-ev-fee-text]").textContent = `${kwhVal.toFixed(2)} kWh · ${ParkLine.formatMoney(feeVal)}`;
        card.querySelector("[data-ev-saved-note]").textContent =
          savedKwhFeedback.get(slot.slot_id) || "";
      }
    });
  }

  function renderAdminState(data) {
    if (!data.ok) {
      if (data.locked) setLockedUI(true);
      return;
    }

    const info = data.backend_info || {};
    const cppMode = info.cpp_engine?.mode === "cpp" ? "C++17" : "Py Fallback";
    document.getElementById("admin-backend-badge").textContent = `${info.detail || info.backend} · ${cppMode}`;

    // Unauthorized alerts banner
    const alerts = data.unauthorized_alerts || [];
    const alertsBanner = document.getElementById("admin-alerts-banner");
    if (alerts.length > 0) {
      alertsBanner.classList.remove("hidden");
      alertsBanner.innerHTML = `<strong>Unauthorized Parking Alert:</strong> Motion sensor detected a vehicle in available bay(s): <span class="mono">${alerts.map((a) => a.slot_id).join(", ")}</span>.`;
    } else {
      alertsBanner.classList.add("hidden");
    }

    // Entry & Exit Gate visuals
    const gate = data.gate || {};
    currentEntryFault = Boolean(gate.entry_gate_fault);

    const entryWarnBanner = document.getElementById("admin-entry-gate-warning");
    if (gate.entry_gate_warning) {
      entryWarnBanner.classList.remove("hidden");
      entryWarnBanner.innerHTML = `<strong>Main Entry Gate Warning:</strong> ${gate.last_entry_reason || "Entry gate is open or failed post-entry closure verification."} Click <em>Verify &amp; Close Entry Gate</em> to reset.`;
    } else {
      entryWarnBanner.classList.add("hidden");
    }

    const entryVis = document.getElementById("admin-entry-gate-visual");
    const entryOpen = gate.entry_gate_status === "OPEN";
    entryVis.classList.toggle("is-open", entryOpen);
    document.getElementById("admin-entry-gate-status").textContent = entryOpen
      ? `OPEN (${gate.last_entry_plate || "Vehicle"})`
      : "CLOSED";
    document.getElementById("admin-entry-gate-reason").textContent = gate.last_entry_reason || "—";

    const entryVerifyBadge = document.getElementById("admin-entry-verify-badge");
    if (gate.entry_gate_warning) {
      entryVerifyBadge.textContent = "Entry: CHECK / OPEN";
      entryVerifyBadge.className = "badge badge-danger";
    } else {
      entryVerifyBadge.textContent = "Entry: CLOSED · Verified";
      entryVerifyBadge.className = "badge badge-sage";
    }
    faultEntryGateBtn.textContent = currentEntryFault ? "Clear Gate Fault" : "Simulate Gate Stuck";
    faultEntryGateBtn.className = currentEntryFault ? "btn btn-danger-outline btn-sm" : "btn btn-outline btn-sm";

    const gateVis = document.getElementById("admin-gate-visual");
    const isOpen = gate.exit_gate_status === "OPEN";
    gateVis.classList.toggle("is-open", isOpen);
    document.getElementById("admin-gate-status").textContent = isOpen
      ? `OPEN (${gate.last_gate_plate || "Vehicle"})`
      : "CLOSED";
    document.getElementById("admin-gate-reason").textContent = gate.last_gate_reason || "—";

    // Tariffs (avoid overwriting while admin is typing)
    const t = data.tariffs || {};
    document.getElementById("admin-peak-badge").textContent = t.is_peak_now
      ? `Peak ACTIVE (${t.peak_mode})`
      : `Off-Peak (${t.peak_mode})`;
    document.getElementById("admin-peak-badge").className = t.is_peak_now
      ? "badge badge-amber"
      : "badge badge-sage";

    if (!tariffDirty) {
      document.getElementById("t_rate_2w").value = t.rate_2w_per_hour;
      document.getElementById("t_rate_4w").value = t.rate_4w_per_hour;
      document.getElementById("t_ev_rate").value = t.ev_rate_per_kwh;
      document.getElementById("t_grace").value = t.grace_period_minutes;
      document.getElementById("t_peak_mult").value = t.peak_multiplier;
      document.getElementById("t_peak_mode").value = t.peak_mode;
    }

    const slots = data.slots || [];
    updateKpis(slots, gate, t);
    renderSlotCards(slots, t);

    // Recent sessions table
    const tbody = document.getElementById("admin-sessions-tbody");
    tbody.innerHTML = (data.recent_sessions || [])
      .map(
        (s) => `
      <tr>
        <td class="mono">#${s.id}</td>
        <td class="mono"><strong>${s.plate_number}</strong></td>
        <td class="mono">${s.slot_id}</td>
        <td>${s.vehicle_type}${s.is_ev_slot ? " EV" : ""}</td>
        <td>${s.autopay_enabled ? "AutoPay" : "QR/Card"}</td>
        <td class="mono">${s.duration_minutes}m</td>
        <td class="mono">${Number(s.ev_kwh || 0).toFixed(2)}</td>
        <td class="mono">${ParkLine.formatMoney(s.total_amount)}</td>
        <td><span class="badge ${s.status === "PAID" ? "badge-sage" : s.status === "EXIT_PENDING" ? "badge-amber" : ""}">${s.status}</span></td>
      </tr>
    `
      )
      .join("");
  }

  async function refreshAdminState() {
    if (!unlocked) return;
    const res = await ParkLine.api("/api/admin/state");
    renderAdminState(res);
  }

  async function saveSlotEvKwh(slotId) {
    const input = slotsGrid.querySelector(`[data-kwh-input="${slotId}"]`);
    const saveBtn = slotsGrid.querySelector(`[data-kwh-save="${slotId}"]`);
    if (!input || !saveBtn) return;

    const raw = input.value.trim();
    const kwh = Number(raw);
    if (raw === "" || Number.isNaN(kwh) || kwh < 0) {
      ParkLine.toast("Enter a valid non-negative kWh number (e.g. 0, 1.5, 12.5).", "danger");
      input.focus();
      return;
    }

    saveBtn.disabled = true;
    saveBtn.textContent = "Saving...";

    const res = await ParkLine.api(`/api/admin/slot/${slotId}/ev-kwh`, {
      method: "POST",
      body: JSON.stringify({ kwh }),
    });

    saveBtn.disabled = false;
    saveBtn.textContent = "Set kWh";

    if (!res.ok) {
      ParkLine.toast(res.error || "Failed to update kWh.", "danger");
      return;
    }

    dirtyKwhDrafts.delete(slotId);
    const fee = Number(res.charging_fee ?? 0);
    const savedVal = Number(res.energy_kwh ?? kwh);
    savedKwhFeedback.set(slotId, `Saved (${ParkLine.formatMoney(fee)})`);
    setTimeout(() => {
      savedKwhFeedback.delete(slotId);
      const noteEl = slotsGrid.querySelector(
        `.admin-slot-card[data-slot-card="${slotId}"] [data-ev-saved-note]`
      );
      if (noteEl) noteEl.textContent = "";
    }, 3500);

    ParkLine.toast(
      `Bay ${slotId}: ${savedVal.toFixed(2)} kWh saved (${ParkLine.formatMoney(fee)} EV fee).`,
      "sage"
    );
    await refreshAdminState();
  }

  // Track kWh draft edits & support Enter key submission
  slotsGrid.addEventListener("input", (e) => {
    const input = e.target.closest("[data-kwh-input]");
    if (input) {
      dirtyKwhDrafts.set(input.dataset.kwhInput, input.value);
    }
  });

  slotsGrid.addEventListener("keydown", (e) => {
    const input = e.target.closest("[data-kwh-input]");
    if (input && e.key === "Enter") {
      e.preventDefault();
      saveSlotEvKwh(input.dataset.kwhInput);
    }
  });

  // Event delegation for 10-slot controls
  slotsGrid.addEventListener("click", async (e) => {
    const statusBtn = e.target.closest("[data-toggle-status]");
    if (statusBtn) {
      const slotId = statusBtn.dataset.toggleStatus;
      const nextStatus = statusBtn.dataset.nextStatus;
      const res = await ParkLine.api(`/api/admin/slot/${slotId}/status`, {
        method: "POST",
        body: JSON.stringify({ status: nextStatus }),
      });
      if (res.ok) {
        dirtyKwhDrafts.delete(slotId);
        ParkLine.toast(`Bay ${slotId} marked ${nextStatus}.`);
        refreshAdminState();
      }
      return;
    }

    const sensorBtn = e.target.closest("[data-toggle-sensor]");
    if (sensorBtn) {
      const slotId = sensorBtn.dataset.toggleSensor;
      const nextSensor = Number(sensorBtn.dataset.nextSensor);
      const res = await ParkLine.api(`/api/admin/slot/${slotId}/sensor`, {
        method: "POST",
        body: JSON.stringify({ sensor_occupied: nextSensor }),
      });
      if (res.ok) {
        const evt = res.event || {};
        if (evt.type === "UNAUTHORIZED_ALERT") ParkLine.toast(evt.message, "danger");
        else if (evt.type === "AUTOPAY_GATE_OPENED") ParkLine.toast(evt.message, "sage");
        else if (evt.message) ParkLine.toast(evt.message);
        refreshAdminState();
      }
      return;
    }

    const kwhBtn = e.target.closest("[data-kwh-save]");
    if (kwhBtn) {
      await saveSlotEvKwh(kwhBtn.dataset.kwhSave);
      return;
    }

    const timeBtn = e.target.closest("[data-add-time]");
    if (timeBtn) {
      const slotId = timeBtn.dataset.addTime;
      const res = await ParkLine.api(`/api/admin/slot/${slotId}/add-time`, {
        method: "POST",
        body: JSON.stringify({ minutes: 30 }),
      });
      if (res.ok) {
        ParkLine.toast(`Added +30 simulated minutes to Bay ${slotId}.`, "sage");
        refreshAdminState();
      }
    }
  });

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    loginError.classList.add("hidden");
    const passcode = document.getElementById("admin-passcode").value.trim();
    const res = await ParkLine.api("/api/admin/login", {
      method: "POST",
      body: JSON.stringify({ passcode }),
    });
    if (!res.ok) {
      loginError.textContent = res.error || "Invalid passcode.";
      loginError.classList.remove("hidden");
      return;
    }
    document.getElementById("admin-passcode").value = "";
    setLockedUI(false);
    refreshAdminState();
    pollTimer = setInterval(refreshAdminState, 3000);
  });

  lockBtn.addEventListener("click", async () => {
    await ParkLine.api("/api/admin/logout", { method: "POST" });
    setLockedUI(true);
    ParkLine.toast("Admin simulator locked.");
  });

  tariffForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await ParkLine.api("/api/admin/tariffs", {
      method: "POST",
      body: JSON.stringify({
        rate_2w_per_hour: Number(document.getElementById("t_rate_2w").value),
        rate_4w_per_hour: Number(document.getElementById("t_rate_4w").value),
        ev_rate_per_kwh: Number(document.getElementById("t_ev_rate").value),
        grace_period_minutes: Number(document.getElementById("t_grace").value),
        peak_multiplier: Number(document.getElementById("t_peak_mult").value),
        peak_mode: document.getElementById("t_peak_mode").value,
      }),
    });
    if (res.ok) {
      tariffDirty = false;
      ParkLine.toast("Live tariff variables updated.", "sage");
      refreshAdminState();
    } else {
      ParkLine.toast(res.error || "Failed to save tariffs.", "danger");
    }
  });

  closeGateBtn.addEventListener("click", async () => {
    const res = await ParkLine.api("/api/admin/gate/close", { method: "POST" });
    if (res.ok) {
      ParkLine.toast("Exit gate reset to CLOSED.");
      refreshAdminState();
    }
  });

  checkEntryGateBtn.addEventListener("click", async () => {
    const res = await ParkLine.api("/api/admin/entry-gate/check", {
      method: "POST",
      body: JSON.stringify({ force_reset: true }),
    });
    if (res.ok) {
      ParkLine.toast("Main Entry Gate verified CLOSED.", "sage");
      refreshAdminState();
    }
  });

  faultEntryGateBtn.addEventListener("click", async () => {
    const nextFault = !currentEntryFault;
    const res = await ParkLine.api("/api/admin/entry-gate/fault", {
      method: "POST",
      body: JSON.stringify({ fault: nextFault }),
    });
    if (res.ok) {
      ParkLine.toast(
        nextFault ? "Simulated entry gate stuck OPEN fault." : "Cleared entry gate fault.",
        nextFault ? "danger" : "sage"
      );
      refreshAdminState();
    }
  });

  if (unlocked) {
    refreshAdminState();
    pollTimer = setInterval(refreshAdminState, 3000);
  }
});
