document.addEventListener("DOMContentLoaded", () => {
  const params = new URLSearchParams(window.location.search);
  const saved = ParkLine.getSavedProfile();

  let targetPlate = params.get("plate") || saved?.plate_number || "";
  let targetSessionId = params.get("session_id") || "";

  const emptyBox = document.getElementById("exit-empty");
  const mainGrid = document.getElementById("exit-main");
  const lookupForm = document.getElementById("exit-lookup-form");

  let activeData = null;
  let pollTimer = null;

  function setPaymentTab(method) {
    const isUpi = method === "UPI_QR";
    document.getElementById("tab-upi").classList.toggle("is-active", isUpi);
    document.getElementById("tab-card").classList.toggle("is-active", !isUpi);
    document.getElementById("panel-upi").classList.toggle("hidden", !isUpi);
    document.getElementById("panel-card").classList.toggle("hidden", isUpi);
  }

  document.getElementById("tab-upi").addEventListener("click", () => setPaymentTab("UPI_QR"));
  document.getElementById("tab-card").addEventListener("click", () => setPaymentTab("CARD"));

  function renderExitView(data) {
    activeData = data;
    const s = data.session;
    const b = data.bill;
    const gate = data.gate || {};

    emptyBox.classList.add("hidden");
    mainGrid.classList.remove("hidden");

    document.getElementById("exit-plate").textContent = s.plate_number;
    document.getElementById("exit-slot-badge").textContent = `Bay ${s.slot_id}`;
    document.getElementById("exit-vtype-badge").textContent =
      s.vehicle_type === "2W" ? "2W · Two-Wheeler" : "4W · Four-Wheeler";
    document.getElementById("exit-ev-slot-badge").classList.toggle("hidden", !s.is_ev_slot);
    document.getElementById("exit-autopay-badge").classList.toggle("hidden", !s.autopay_enabled);

    document.getElementById("bill-entry-time").textContent = s.entry_time || "—";
    document.getElementById("bill-duration").textContent = `${b.duration_minutes} min`;
    document.getElementById("bill-grace").textContent = `-${b.grace_minutes} min`;
    document.getElementById("bill-hourly-rate").textContent = `₹${Number(b.hourly_rate).toFixed(0)}/hr`;
    document.getElementById("bill-billable-min").textContent = `${b.billable_minutes} min`;
    document.getElementById("bill-peak-mult").textContent = `${Number(b.applied_multiplier).toFixed(2)}×`;
    document.getElementById("bill-parking-fee").textContent = ParkLine.formatMoney(b.parking_fee);

    if (s.is_ev_slot) {
      document.getElementById("bill-ev-detail").textContent = `${Number(b.ev_kwh).toFixed(2)} kWh × ₹${Number(b.ev_rate).toFixed(2)}`;
    } else {
      document.getElementById("bill-ev-detail").textContent = "Non-EV Bay (₹0)";
    }
    document.getElementById("bill-ev-fee").textContent = ParkLine.formatMoney(b.ev_fee);
    document.getElementById("bill-total").textContent = ParkLine.formatMoney(b.total_amount);

    const engineLabel =
      b.engine === "cpp"
        ? "Calculated by C++17 pricing helper."
        : b.engine === "settled"
        ? "Final settled invoice."
        : "Calculated by Python pricing fallback.";
    document.getElementById("bill-engine-note").textContent = engineLabel;

    const isPaid = s.status === "PAID";
    const statusBadge = document.getElementById("exit-payment-status-badge");
    statusBadge.textContent = isPaid ? `PAID (${s.payment_method})` : s.status;
    statusBadge.className = isPaid ? "badge badge-sage" : "badge badge-amber";

    const gateVisual = document.getElementById("gate-visual");
    const gateText = document.getElementById("gate-status-text");
    const gateReason = document.getElementById("gate-reason-text");

    if (isPaid) {
      gateVisual.classList.add("is-open");
      gateText.textContent = "OPEN · Exit Barrier Raised";
      gateReason.textContent = gate.last_gate_reason || "Payment verified — safe travels!";
    } else {
      gateVisual.classList.remove("is-open");
      gateText.textContent = "CLOSED · Awaiting Clearance";
      gateReason.textContent = s.autopay_enabled
        ? "Armed for sensor-triggered AutoPay."
        : "Complete Exit QR or Card payment to raise the barrier.";
    }

    const autopayBox = document.getElementById("autopay-armed-box");
    const manualBox = document.getElementById("manual-pay-box");
    const paidBox = document.getElementById("paid-receipt-box");

    if (isPaid) {
      autopayBox.classList.add("hidden");
      manualBox.classList.add("hidden");
      paidBox.classList.remove("hidden");
      document.getElementById("paid-summary-text").textContent =
        `Settled ${ParkLine.formatMoney(b.total_amount)} via ${s.payment_method.replace("_", " ")} for ${s.plate_number} (Bay ${s.slot_id}).`;
    } else if (s.autopay_enabled) {
      autopayBox.classList.remove("hidden");
      manualBox.classList.add("hidden");
      paidBox.classList.add("hidden");
      document.getElementById("autopay-bay-id").textContent = s.slot_id;
    } else {
      autopayBox.classList.add("hidden");
      manualBox.classList.remove("hidden");
      paidBox.classList.add("hidden");

      const upiUri = `upi://pay?pa=parkline@upi&pn=ParkLine&am=${Number(b.total_amount).toFixed(2)}&cu=INR&tn=Bay-${s.slot_id}-${s.plate_number}`;
      document.getElementById("exit-upi-qr").innerHTML = ParkLine.renderQrSvg(upiUri, 156);
      document.getElementById("upi-uri-preview").textContent = upiUri;
    }
  }

  async function fetchPreview() {
    if (!targetPlate && !targetSessionId) {
      emptyBox.classList.remove("hidden");
      mainGrid.classList.add("hidden");
      return;
    }

    const q = targetSessionId
      ? `session_id=${encodeURIComponent(targetSessionId)}`
      : `plate=${encodeURIComponent(targetPlate)}`;

    const res = await ParkLine.api(`/api/exit-preview?${q}`);
    if (!res.ok) {
      emptyBox.classList.remove("hidden");
      mainGrid.classList.add("hidden");
      return;
    }
    renderExitView(res);
  }

  async function settlePayment(method) {
    if (!activeData?.session?.id) return;
    const res = await ParkLine.api("/api/exit/pay", {
      method: "POST",
      body: JSON.stringify({
        session_id: activeData.session.id,
        payment_method: method,
      }),
    });

    if (!res.ok) {
      ParkLine.toast(res.error || "Payment failed.", "danger");
      return;
    }

    ParkLine.toast("Payment verified! Exit Gate is now OPEN.", "sage");
    targetSessionId = String(res.session.id);
    await fetchPreview();
  }

  document.getElementById("confirm-upi-btn").addEventListener("click", () => settlePayment("UPI_QR"));
  document.getElementById("manual-autopay-btn").addEventListener("click", () => settlePayment("AUTOPAY"));
  document.getElementById("panel-card").addEventListener("submit", (e) => {
    e.preventDefault();
    settlePayment("CARD");
  });

  if (lookupForm) {
    lookupForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const val = document.getElementById("exit-lookup-plate").value.trim().toUpperCase().replace(/\s+/g, "");
      if (!val) return;
      targetPlate = val;
      targetSessionId = "";
      fetchPreview();
    });
  }

  fetchPreview();
  pollTimer = setInterval(fetchPreview, 2500);
});
