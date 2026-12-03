(function () {
  const LS_KEY = "parkline_driver_v1";
  const SS_KEY = "parkline_active_driver_v1";

  function safeParse(raw) {
    if (!raw) return null;
    try {
      return JSON.parse(raw);
    } catch {
      return null;
    }
  }

  function getSavedProfile() {
    const active = safeParse(sessionStorage.getItem(SS_KEY));
    if (active && active.plate_number) return active;
    const remembered = safeParse(localStorage.getItem(LS_KEY));
    if (remembered && remembered.plate_number) return remembered;
    return null;
  }

  function getRememberedProfile() {
    const remembered = safeParse(localStorage.getItem(LS_KEY));
    if (remembered && remembered.remember_me && remembered.plate_number) {
      return remembered;
    }
    return null;
  }

  function saveProfile(profile, rememberMe) {
    const clean = {
      full_name: profile.full_name,
      mobile: profile.mobile,
      plate_number: String(profile.plate_number || "").trim().toUpperCase().replace(/\s+/g, ""),
      vehicle_type: profile.vehicle_type === "2W" ? "2W" : "4W",
      is_ev: Boolean(profile.is_ev),
      autopay_enabled: Boolean(profile.autopay_enabled),
      remember_me: Boolean(rememberMe),
    };
    sessionStorage.setItem(SS_KEY, JSON.stringify(clean));
    if (rememberMe) {
      localStorage.setItem(LS_KEY, JSON.stringify(clean));
    } else {
      localStorage.removeItem(LS_KEY);
    }
    return clean;
  }

  function clearProfile() {
    sessionStorage.removeItem(SS_KEY);
    localStorage.removeItem(LS_KEY);
  }

  async function api(url, options = {}) {
    const cfg = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const res = await fetch(url, cfg);
    let data = {};
    try {
      data = await res.json();
    } catch {
      data = { ok: false, error: "Invalid server response." };
    }
    if (!res.ok && data.ok === undefined) {
      data.ok = false;
    }
    data._httpStatus = res.status;
    return data;
  }

  function toast(message, tone = "default") {
    const region = document.getElementById("toast-region");
    if (!region) return;
    const el = document.createElement("div");
    el.className = "toast" + (tone === "danger" ? " is-danger" : tone === "sage" ? " is-sage" : "");
    el.textContent = message;
    region.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 3600);
  }

  function formatMoney(amount) {
    const num = Number(amount || 0);
    return "₹" + num.toFixed(2);
  }

  function renderQrSvg(text, size = 148) {
    const modules = 21;
    const grid = Array.from({ length: modules }, () => Array(modules).fill(false));

    function drawFinder(r0, c0) {
      for (let r = 0; r < 7; r++) {
        for (let c = 0; c < 7; c++) {
          const border = r === 0 || r === 6 || c === 0 || c === 6;
          const center = r >= 2 && r <= 4 && c >= 2 && c <= 4;
          grid[r0 + r][c0 + c] = border || center;
        }
      }
    }

    drawFinder(0, 0);
    drawFinder(0, modules - 7);
    drawFinder(modules - 7, 0);

    // Deterministic FNV-1a PRNG seeded from payload string
    let seed = 2166136261;
    for (let i = 0; i < text.length; i++) {
      seed ^= text.charCodeAt(i);
      seed = Math.imul(seed, 16777619);
    }

    for (let r = 0; r < modules; r++) {
      for (let c = 0; c < modules; c++) {
        const inTopLeft = r < 8 && c < 8;
        const inTopRight = r < 8 && c >= modules - 8;
        const inBottomLeft = r >= modules - 8 && c < 8;
        if (inTopLeft || inTopRight || inBottomLeft) continue;
        if (r === 6 || c === 6) {
          grid[r][c] = (r + c) % 2 === 0;
          continue;
        }
        seed ^= seed << 13;
        seed ^= seed >>> 17;
        seed ^= seed << 5;
        grid[r][c] = (seed & 1) === 1;
      }
    }

    const cell = size / modules;
    let rects = "";
    for (let r = 0; r < modules; r++) {
      for (let c = 0; c < modules; c++) {
        if (grid[r][c]) {
          rects += `<rect x="${(c * cell).toFixed(2)}" y="${(r * cell).toFixed(2)}" width="${cell.toFixed(2)}" height="${cell.toFixed(2)}" fill="#0A192F"/>`;
        }
      }
    }

    return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="QR Code">${rects}</svg>`;
  }

  window.ParkLine = {
    api,
    getSavedProfile,
    getRememberedProfile,
    saveProfile,
    clearProfile,
    toast,
    formatMoney,
    renderQrSvg,
  };
})();
