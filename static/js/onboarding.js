document.addEventListener("DOMContentLoaded", () => {
  const params = new URLSearchParams(window.location.search);
  const editMode = params.get("edit") === "1";

  // Skip Page 1 automatically for returning Remember-Me drivers
  const remembered = ParkLine.getRememberedProfile();
  if (remembered && !editMode) {
    window.location.replace("/dashboard");
    return;
  }

  const form = document.getElementById("onboarding-form");
  const errorBox = document.getElementById("onboard-error");
  const submitBtn = document.getElementById("onboard-submit");

  // Prefill existing saved profile when editing
  const saved = ParkLine.getSavedProfile();
  if (saved) {
    document.getElementById("full_name").value = saved.full_name || "";
    document.getElementById("mobile").value = saved.mobile || "";
    document.getElementById("plate_number").value = saved.plate_number || "";
    const radio = form.querySelector(`input[name="vehicle_type"][value="${saved.vehicle_type || "4W"}"]`);
    if (radio) radio.checked = true;
    document.getElementById("is_ev").checked = Boolean(saved.is_ev);
    document.getElementById("remember_me").checked = Boolean(saved.remember_me);
    document.getElementById("autopay_enabled").checked = Boolean(saved.autopay_enabled);
  }

  async function loadSnapshot() {
    const res = await ParkLine.api("/api/slots");
    if (!res.ok) return;

    const slots = res.slots || [];
    const tariffs = res.tariffs || {};

    const open2w = slots.filter((s) => s.wheel_type === "2W" && s.status === "AVAILABLE" && !s.sensor_occupied);
    const open4w = slots.filter((s) => s.wheel_type === "4W" && s.status === "AVAILABLE" && !s.sensor_occupied);
    const openEv = slots.filter((s) => s.is_ev_charger && s.status === "AVAILABLE" && !s.sensor_occupied);

    document.getElementById("entry-live-badge").textContent = `${open2w.length + open4w.length} / 10 Free`;
    document.getElementById("entry-availability-summary").innerHTML = `
      <div class="ledger-row">
        <span>2W Bays Available</span>
        <strong class="mono">${open2w.length} / 5</strong>
      </div>
      <div class="ledger-row">
        <span>4W Bays Available</span>
        <strong class="mono">${open4w.length} / 5</strong>
      </div>
      <div class="ledger-row">
        <span>EV Charger Bays Free</span>
        <strong class="mono">${openEv.length} / 4</strong>
      </div>
      <div class="ledger-row is-muted">
        <span>Grace Period</span>
        <span class="mono">${tariffs.grace_period_minutes || 15} min free</span>
      </div>
    `;

    const ratePills = document.getElementById("entry-rate-pills");
    if (ratePills) {
      ratePills.innerHTML = `
        <span class="badge badge-amber">2W ₹${tariffs.rate_2w_per_hour}/hr</span>
        <span class="badge badge-amber">4W ₹${tariffs.rate_4w_per_hour}/hr</span>
        <span class="badge badge-sage">EV ₹${tariffs.ev_rate_per_kwh}/kWh</span>
        <span class="badge">${tariffs.is_peak_now ? `Peak ${tariffs.peak_multiplier}×` : "Standard Rate"}</span>
      `;
    }

    const gate = res.gate || {};
    const gatePill = document.getElementById("entry-gate-pill");
    const gateNote = document.getElementById("entry-gate-note");
    if (gatePill) {
      const warn = Boolean(gate.entry_gate_warning);
      gatePill.textContent = warn
        ? `Entry Gate: ${gate.entry_gate_status} (Check)`
        : `Entry Gate: ${gate.entry_gate_status} · Verified`;
      gatePill.className = warn ? "badge badge-danger" : "badge badge-sage";
    }
    if (gateNote && gate.last_entry_reason) {
      gateNote.textContent = gate.last_entry_reason;
    }
  }

  loadSnapshot();

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    errorBox.classList.add("hidden");

    const full_name = document.getElementById("full_name").value.trim();
    const mobile = document.getElementById("mobile").value.trim();
    const plate_number = document.getElementById("plate_number").value.trim().toUpperCase().replace(/\s+/g, "");
    const vehicle_type = form.querySelector('input[name="vehicle_type"]:checked')?.value || "4W";
    const is_ev = document.getElementById("is_ev").checked;
    const remember_me = document.getElementById("remember_me").checked;
    const autopay_enabled = document.getElementById("autopay_enabled").checked;

    submitBtn.disabled = true;
    submitBtn.textContent = "Checking In...";

    const res = await ParkLine.api("/api/onboard", {
      method: "POST",
      body: JSON.stringify({
        full_name,
        mobile,
        plate_number,
        vehicle_type,
        is_ev,
        autopay_enabled,
      }),
    });

    submitBtn.disabled = false;
    submitBtn.textContent = "Find Nearest Available Bay →";

    if (!res.ok) {
      errorBox.textContent = res.error || "Unable to complete onboarding.";
      errorBox.classList.remove("hidden");
      return;
    }

    ParkLine.saveProfile(res.driver, remember_me);
    window.location.href = "/dashboard";
  });
});
