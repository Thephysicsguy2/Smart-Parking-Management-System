document.addEventListener("DOMContentLoaded", () => {
  const noDriverBox = document.getElementById("dash-no-driver");
  const mainGrid = document.getElementById("dash-main");

  let profile = ParkLine.getSavedProfile();
  if (!profile) {
    noDriverBox.classList.remove("hidden");
    return;
  }

  mainGrid.classList.remove("hidden");

  let currentSession = null;
  let currentSlotId = null;
  let allSlots = [];
  let pollTimer = null;

  const switchForm = document.getElementById("switch-vehicle-form");
  const toggleSwitchBtn = document.getElementById("toggle-switch-btn");
  const cancelSwitchBtn = document.getElementById("cancel-switch-btn");
  const forgetBtn = document.getElementById("forget-driver-btn");
  const fallbackCard = document.getElementById("ev-fallback-card");
  const acceptFallbackBtn = document.getElementById("accept-fallback-btn");

  function renderProfileHeader() {
    document.getElementById("dash-driver-name").textContent = profile.full_name;
    document.getElementById("dash-plate").textContent = profile.plate_number;
    document.getElementById("dash-vtype").textContent =
      profile.vehicle_type === "2W" ? "2W · Two-Wheeler" : "4W · Four-Wheeler";
    document.getElementById("dash-mobile").textContent = `Mobile: ${profile.mobile}`;

    document.getElementById("dash-ev-badge").classList.toggle("hidden", !profile.is_ev);
    document.getElementById("dash-autopay-badge").classList.toggle("hidden", !profile.autopay_enabled);
  }

  function renderFloorMap(slots, assignedSlotId, gate) {
    const laneACol = document.getElementById("lane-a-col");
    const laneBCol = document.getElementById("lane-b-col");

    // Preserve lane header tags, clear previous slot tiles
    laneACol.querySelectorAll(".slot-tile").forEach((n) => n.remove());
    laneBCol.querySelectorAll(".slot-tile").forEach((n) => n.remove());

    const laneA = slots.filter((s) => s.lane === "A").sort((a, b) => a.distance_rank - b.distance_rank);
    const laneB = slots.filter((s) => s.lane === "B").sort((a, b) => a.distance_rank - b.distance_rank);

    function createTile(slot) {
      const isYours = assignedSlotId && slot.slot_id === assignedSlotId;
      const isAlert = Boolean(slot.unauthorized_alert);
      const isOcc = slot.status === "OCCUPIED";

      const tile = document.createElement("div");
      tile.className = "slot-tile";
      tile.dataset.slotId = slot.slot_id;
      if (isYours) tile.classList.add("is-yours");
      else if (isAlert) tile.classList.add("is-alert");
      else if (isOcc) tile.classList.add("is-occupied");

      const beaconHtml =
        isYours && slot.beacon_active
          ? `<span class="beacon-badge"><span class="beacon-dot"></span> Beacon</span>`
          : isYours
          ? `<span class="badge badge-sage">Your Bay</span>`
          : isAlert
          ? `<span class="badge badge-danger">Alert</span>`
          : `<span class="badge">${isOcc ? "Occupied" : "Open"}</span>`;

      const evTag = slot.is_ev_charger
        ? `<span class="badge badge-sage">EV</span>`
        : `<span class="field-hint">Std</span>`;

      tile.innerHTML = `
        <div class="slot-top">
          <span class="slot-id">${slot.slot_id}</span>
          ${beaconHtml}
        </div>
        <div class="slot-meta">
          <span class="mono">${slot.wheel_type} · Rank ${slot.distance_rank}</span>
          ${evTag}
        </div>
      `;
      return tile;
    }

    // flex-direction: column-reverse puts Rank 1 at bottom (nearest Entry QR) and Rank 5 at top
    laneA.forEach((s) => laneACol.appendChild(createTile(s)));
    laneB.forEach((s) => laneBCol.appendChild(createTile(s)));

    const exitMarker = document.getElementById("map-exit-marker");
    const entryMarker = document.getElementById("map-entry-marker");
    const gateBadge = document.getElementById("dash-gate-badge");
    const entryGateBadge = document.getElementById("dash-entry-gate-badge");
    const entryGateBanner = document.getElementById("dash-entry-gate-banner");
    if (gate) {
      const exitOpen = gate.exit_gate_status === "OPEN";
      exitMarker.classList.toggle("is-open", exitOpen);
      gateBadge.textContent = `Exit Gate: ${gate.exit_gate_status}`;
      gateBadge.className = exitOpen ? "badge badge-sage" : "badge";

      const entryOpen = gate.entry_gate_status === "OPEN";
      const entryWarn = Boolean(gate.entry_gate_warning);
      entryMarker.classList.toggle("is-open", entryOpen);

      if (entryOpen && !gate.entry_gate_fault) {
        entryGateBadge.textContent = "Entry Gate: OPEN";
        entryGateBadge.className = "badge badge-amber";
        entryGateBanner.className = "callout callout-amber";
        entryGateBanner.textContent =
          gate.last_entry_reason || "Main Entry Gate OPEN — drive inside to your bay; verifying closure...";
      } else if (entryWarn) {
        entryGateBadge.textContent = `Entry Gate: ${gate.entry_gate_status} (WARN)`;
        entryGateBadge.className = "badge badge-danger";
        entryGateBanner.className = "callout callout-danger";
        entryGateBanner.textContent =
          gate.last_entry_reason || "Warning: Main Entry Gate has not closed after entry.";
      } else {
        entryGateBadge.textContent = "Entry Gate: CLOSED · Verified";
        entryGateBadge.className = "badge badge-sage";
        entryGateBanner.className = "callout callout-sage";
        entryGateBanner.textContent =
          gate.last_entry_reason || "Main Entry Gate CLOSED & verified after check-in.";
      }
    }

    requestAnimationFrame(() => drawNavigationPath(assignedSlotId));
  }

  function drawNavigationPath(slotId) {
    const svg = document.getElementById("nav-svg-overlay");
    const stage = document.getElementById("map-stage");
    const entryEl = document.getElementById("map-entry-marker");
    if (!svg || !stage || !entryEl) return;

    svg.innerHTML = "";
    if (!slotId) return;

    const targetTile = stage.querySelector(`.slot-tile[data-slot-id="${slotId}"]`);
    if (!targetTile) return;

    const stageRect = stage.getBoundingClientRect();
    const entryRect = entryEl.getBoundingClientRect();
    const tileRect = targetTile.getBoundingClientRect();

    const startX = entryRect.left - stageRect.left + entryRect.width / 2;
    const startY = entryRect.top - stageRect.top + 6;
    const targetY = tileRect.top - stageRect.top + tileRect.height / 2;

    const isLeftLane = tileRect.left < entryRect.left;
    const targetX = isLeftLane
      ? tileRect.right - stageRect.left - 4
      : tileRect.left - stageRect.left + 4;

    const d = `M ${startX} ${startY} L ${startX} ${targetY} L ${targetX} ${targetY}`;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", d);
    path.setAttribute("class", "nav-path-line");

    const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("cx", String(targetX));
    dot.setAttribute("cy", String(targetY));
    dot.setAttribute("r", "6");
    dot.setAttribute("fill", "#014BAA");

    svg.appendChild(path);
    svg.appendChild(dot);
  }

  function updateAllocationView(res) {
    if (res.slots) allSlots = res.slots;

    if (res.status === "EV_FALLBACK_OFFER") {
      currentSlotId = null;
      currentSession = null;
      document.getElementById("dash-slot-heading").textContent = "EV Bays Full";
      document.getElementById("dash-beacon-pill").classList.add("hidden");
      document.getElementById("dash-status-banner").className = "callout callout-amber";
      document.getElementById("dash-status-banner").textContent =
        "No EV charger bay is open right now for your wheel type.";
      document.getElementById("ev-fallback-text").textContent = res.message;
      fallbackCard.classList.remove("hidden");
      renderFloorMap(allSlots, null, res.gate);
      return;
    }

    fallbackCard.classList.add("hidden");

    if (res.status === "FULL" || !res.ok) {
      currentSlotId = null;
      currentSession = null;
      document.getElementById("dash-slot-heading").textContent = "Ground Floor Full";
      document.getElementById("dash-beacon-pill").classList.add("hidden");
      document.getElementById("dash-status-banner").className = "callout callout-danger";
      document.getElementById("dash-status-banner").textContent =
        res.message || "We're sorry — all matching bays are currently occupied.";
      renderFloorMap(allSlots, null, res.gate);
      return;
    }

    currentSession = res.session;
    const slot = res.slot;
    currentSlotId = slot ? slot.slot_id : currentSession?.slot_id;

    document.getElementById("dash-slot-heading").textContent = `Bay ${currentSlotId}`;
    const beaconPill = document.getElementById("dash-beacon-pill");
    beaconPill.classList.toggle("hidden", !(slot && slot.beacon_active));

    const banner = document.getElementById("dash-status-banner");
    if (slot && slot.sensor_occupied) {
      banner.className = "callout callout-sage";
      banner.textContent = `Vehicle detected inside Bay ${currentSlotId}. Timer and billing are active.`;
    } else if (res.fallback_used) {
      banner.className = "callout callout-amber";
      banner.textContent = `Standard Bay ${currentSlotId} assigned (non-EV bay — ₹0 EV charging fee). Follow the path.`;
    } else {
      banner.className = "callout callout-sage";
      banner.textContent = `Nearest bay ${currentSlotId} locked via ACID transaction. Follow the glowing path.`;
    }

    if (slot) {
      document.getElementById("dash-lane-rank").textContent = `Lane ${slot.lane} · Rank ${slot.distance_rank}`;
      document.getElementById("dash-sensor-status").textContent = slot.sensor_occupied
        ? "1 · Vehicle Inside Bay"
        : "0 · En Route / Beacon Lit";
      document.getElementById("dash-ev-kwh").textContent = `${Number(slot.ev_kwh_delivered || 0).toFixed(2)} kWh`;
    }
    if (currentSession) {
      document.getElementById("dash-entry-time").textContent = currentSession.entry_time || "—";
      document.getElementById("dash-exit-cta").href = `/exit?plate=${encodeURIComponent(currentSession.plate_number)}`;
    }
    if (res.engine) {
      document.getElementById("dash-engine-tag").textContent =
        res.engine === "cpp" ? "C++ Engine + ACID" : "ACID Lock";
    }

    renderFloorMap(allSlots, currentSlotId, res.gate);
  }

  async function runPostEntryGateCheck(plateNumber) {
    setTimeout(async () => {
      const checkRes = await ParkLine.api("/api/entry-gate/verify-close", {
        method: "POST",
        body: JSON.stringify({ plate_number: plateNumber }),
      });
      if (checkRes.gate) {
        renderFloorMap(allSlots, currentSlotId, checkRes.gate);
      }
      if (checkRes.gate_closed) {
        ParkLine.toast("Main Entry Gate closed & verified after entry.", "sage");
      } else {
        ParkLine.toast(checkRes.error || "Warning: Entry gate failed to close.", "danger");
      }
    }, 1000);
  }

  async function allocateCurrentProfile(allowFallback = false) {
    renderProfileHeader();
    const res = await ParkLine.api("/api/allocate", {
      method: "POST",
      body: JSON.stringify({
        full_name: profile.full_name,
        mobile: profile.mobile,
        plate_number: profile.plate_number,
        vehicle_type: profile.vehicle_type,
        is_ev: profile.is_ev,
        autopay_enabled: profile.autopay_enabled,
        allow_fallback: allowFallback,
        defer_entry_close: true,
      }),
    });
    updateAllocationView(res);
    if (res.ok && res.status === "ALLOCATED") {
      runPostEntryGateCheck(profile.plate_number);
    }
  }

  async function pollLiveStatus() {
    if (!profile || !profile.plate_number) return;
    const res = await ParkLine.api(`/api/driver-status?plate=${encodeURIComponent(profile.plate_number)}`);
    if (!res.ok) return;

    allSlots = res.slots || [];

    if (res.active_session) {
      currentSession = res.active_session;
      currentSlotId = currentSession.slot_id;
      const slot = res.slot || allSlots.find((s) => s.slot_id === currentSlotId);

      if (currentSession.status === "EXIT_PENDING") {
        ParkLine.toast("Departure detected! Redirecting to Exit QR payment.", "sage");
        window.location.href = `/exit?plate=${encodeURIComponent(currentSession.plate_number)}`;
        return;
      }

      updateAllocationView({
        ok: true,
        status: "ALLOCATED",
        session: currentSession,
        slot,
        slots: allSlots,
        gate: res.gate,
        fallback_used: profile.is_ev && !currentSession.is_ev_slot,
      });
    } else if (res.latest_paid_session && currentSession && currentSession.id === res.latest_paid_session.id) {
      // AutoPay settled on sensor departure!
      clearInterval(pollTimer);
      ParkLine.toast("AutoPay cleared on departure! Exit Gate is OPEN.", "sage");
      window.location.href = `/exit?session_id=${res.latest_paid_session.id}`;
    } else {
      renderFloorMap(allSlots, currentSlotId, res.gate);
    }
  }

  // Switch Plate / Vehicle Handlers
  toggleSwitchBtn.addEventListener("click", () => {
    document.getElementById("switch_plate").value = profile.plate_number;
    const radio = switchForm.querySelector(`input[name="switch_vtype"][value="${profile.vehicle_type}"]`);
    if (radio) radio.checked = true;
    document.getElementById("switch_is_ev").checked = Boolean(profile.is_ev);
    document.getElementById("switch_autopay").checked = Boolean(profile.autopay_enabled);
    switchForm.classList.toggle("hidden");
  });

  cancelSwitchBtn.addEventListener("click", () => {
    switchForm.classList.add("hidden");
  });

  switchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const newPlate = document.getElementById("switch_plate").value.trim().toUpperCase().replace(/\s+/g, "");
    const newType = switchForm.querySelector('input[name="switch_vtype"]:checked')?.value || "4W";
    const newEv = document.getElementById("switch_is_ev").checked;
    const newAutopay = document.getElementById("switch_autopay").checked;

    const res = await ParkLine.api("/api/switch-vehicle", {
      method: "POST",
      body: JSON.stringify({
        old_plate: profile.plate_number,
        full_name: profile.full_name,
        mobile: profile.mobile,
        plate_number: newPlate,
        vehicle_type: newType,
        is_ev: newEv,
        autopay_enabled: newAutopay,
        allow_fallback: false,
        defer_entry_close: true,
      }),
    });

    if (!res.ok && res.status === "VEHICLE_STILL_IN_BAY") {
      ParkLine.toast(res.message, "danger");
      return;
    }

    profile = ParkLine.saveProfile(
      {
        ...profile,
        plate_number: newPlate,
        vehicle_type: newType,
        is_ev: newEv,
        autopay_enabled: newAutopay,
      },
      profile.remember_me
    );

    renderProfileHeader();
    switchForm.classList.add("hidden");
    updateAllocationView(res);
    if (res.ok && res.status === "ALLOCATED") {
      runPostEntryGateCheck(newPlate);
    }
    ParkLine.toast(`Updated active vehicle to ${newPlate}.`, "sage");
  });

  acceptFallbackBtn.addEventListener("click", () => {
    allocateCurrentProfile(true);
  });

  forgetBtn.addEventListener("click", () => {
    ParkLine.clearProfile();
    window.location.href = "/?edit=1";
  });

  window.addEventListener("resize", () => drawNavigationPath(currentSlotId));

  allocateCurrentProfile(false);
  pollTimer = setInterval(pollLiveStatus, 2500);
});
