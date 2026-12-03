"""Smart Vehicle Parking Management System - Flask Application."""

from __future__ import annotations

import os
from functools import wraps
from typing import Any

from flask import Flask, jsonify, render_template, request, session
from flask_cors import CORS

from db import DatabaseManager

ADMIN_PASSCODE = os.environ.get("ADMIN_PASSCODE", "5252")


def create_app(sqlite_path: str | None = None) -> Flask:
    app = Flask(__name__)
    app.secret_key = os.environ.get("FLASK_SECRET_KEY", "parkflow-groundfloor-editorial-secret-2026")
    app.config["JSON_SORT_KEYS"] = False
    CORS(app)

    db = DatabaseManager(sqlite_path=sqlite_path)
    app.extensions["parking_db"] = db

    def admin_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("is_admin"):
                return jsonify({"ok": False, "error": "Admin passcode required.", "locked": True}), 401
            return fn(*args, **kwargs)

        return wrapper

    def _clean_driver_payload(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        full_name = str(data.get("full_name", "")).strip()
        mobile = str(data.get("mobile", "")).strip()
        plate = str(data.get("plate_number", "")).strip().upper().replace(" ", "")
        vehicle_type = str(data.get("vehicle_type", "4W")).strip().upper()
        is_ev = bool(data.get("is_ev", False))
        autopay = bool(data.get("autopay_enabled", False))

        if len(full_name) < 2:
            return None, "Please enter your full name."
        digits = "".join(ch for ch in mobile if ch.isdigit())
        if len(digits) < 7 or len(digits) > 15:
            return None, "Please enter a valid mobile number (7–15 digits)."
        if len(plate) < 4:
            return None, "Please enter a valid vehicle number plate."
        if vehicle_type not in ("2W", "4W"):
            return None, "Vehicle type must be 2W or 4W."

        return {
            "full_name": full_name,
            "mobile": mobile,
            "plate_number": plate,
            "vehicle_type": vehicle_type,
            "is_ev": is_ev,
            "autopay_enabled": autopay,
        }, None

    # ── HTML Pages ────────────────────────────────────────────────────────────

    @app.get("/")
    def page_onboarding():
        return render_template("index.html", active_page="onboarding")

    @app.get("/dashboard")
    def page_dashboard():
        return render_template("dashboard.html", active_page="dashboard")

    @app.get("/exit")
    def page_exit():
        return render_template("exit.html", active_page="exit")

    @app.get("/admin")
    def page_admin():
        return render_template(
            "admin.html",
            active_page="admin",
            is_admin=bool(session.get("is_admin")),
        )

    # ── Public / Driver APIs ──────────────────────────────────────────────────

    @app.get("/api/health")
    def api_health():
        return jsonify({"ok": True, "info": db.get_backend_info()})

    @app.get("/api/slots")
    def api_slots():
        slots = db.get_all_slots()
        alerts = [s for s in slots if s.get("unauthorized_alert")]
        return jsonify(
            {
                "ok": True,
                "slots": slots,
                "tariffs": db.get_tariffs(),
                "gate": db.get_system_state(),
                "unauthorized_count": len(alerts),
            }
        )

    @app.post("/api/onboard")
    def api_onboard():
        data = request.get_json(silent=True) or {}
        cleaned, err = _clean_driver_payload(data)
        if err:
            return jsonify({"ok": False, "error": err}), 400

        driver = db.upsert_driver(
            full_name=cleaned["full_name"],
            mobile=cleaned["mobile"],
            plate_number=cleaned["plate_number"],
            vehicle_type=cleaned["vehicle_type"],
            is_ev=cleaned["is_ev"],
            autopay_enabled=cleaned["autopay_enabled"],
        )
        return jsonify({"ok": True, "driver": driver})

    @app.post("/api/allocate")
    def api_allocate():
        data = request.get_json(silent=True) or {}
        cleaned, err = _clean_driver_payload(data)
        if err:
            return jsonify({"ok": False, "error": err}), 400

        allow_fallback = bool(data.get("allow_fallback", False))
        defer_entry_close = bool(data.get("defer_entry_close", False))
        result = db.allocate_slot(
            plate_number=cleaned["plate_number"],
            full_name=cleaned["full_name"],
            mobile=cleaned["mobile"],
            vehicle_type=cleaned["vehicle_type"],
            wants_ev=cleaned["is_ev"],
            autopay_enabled=cleaned["autopay_enabled"],
            allow_fallback=allow_fallback,
            defer_entry_close=defer_entry_close,
        )
        result["slots"] = db.get_all_slots()
        result["tariffs"] = db.get_tariffs()
        result["gate"] = result.get("gate") or db.get_system_state()
        return jsonify(result)

    @app.post("/api/switch-vehicle")
    def api_switch_vehicle():
        data = request.get_json(silent=True) or {}
        cleaned, err = _clean_driver_payload(data)
        if err:
            return jsonify({"ok": False, "error": err}), 400

        old_plate = data.get("old_plate")
        allow_fallback = bool(data.get("allow_fallback", False))
        defer_entry_close = bool(data.get("defer_entry_close", False))
        result = db.switch_vehicle(
            old_plate=old_plate,
            new_plate=cleaned["plate_number"],
            full_name=cleaned["full_name"],
            mobile=cleaned["mobile"],
            vehicle_type=cleaned["vehicle_type"],
            wants_ev=cleaned["is_ev"],
            autopay_enabled=cleaned["autopay_enabled"],
            allow_fallback=allow_fallback,
            defer_entry_close=defer_entry_close,
        )
        result["slots"] = db.get_all_slots()
        result["tariffs"] = db.get_tariffs()
        result["gate"] = result.get("gate") or db.get_system_state()
        return jsonify(result)

    @app.post("/api/entry-gate/verify-close")
    def api_entry_gate_verify_close():
        data = request.get_json(silent=True) or {}
        plate = str(data.get("plate_number", "")).strip() or None
        res = db.verify_entry_gate_closure(plate_number=plate, force_clear_fault=False)
        return jsonify(res), (200 if res.get("ok") else 409)

    @app.get("/api/driver-status")
    def api_driver_status():
        plate = request.args.get("plate", "").strip().upper().replace(" ", "")
        if not plate:
            return jsonify({"ok": False, "error": "Missing plate parameter."}), 400
        status = db.get_driver_status(plate)
        status["ok"] = True
        status["slots"] = db.get_all_slots()
        status["tariffs"] = db.get_tariffs()
        status["gate"] = db.get_system_state()
        return jsonify(status)

    @app.get("/api/exit-preview")
    def api_exit_preview():
        plate = request.args.get("plate", "").strip()
        session_id = request.args.get("session_id", type=int)
        if not plate and not session_id:
            return jsonify({"ok": False, "error": "Missing plate or session_id."}), 400
        res = db.get_exit_preview(plate_number=plate or None, session_id=session_id)
        if not res.get("ok"):
            return jsonify(res), 404
        return jsonify(res)

    @app.post("/api/exit/pay")
    def api_exit_pay():
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id")
        payment_method = str(data.get("payment_method", "")).upper()
        if not session_id:
            return jsonify({"ok": False, "error": "Missing session_id."}), 400
        res = db.settle_session_payment(int(session_id), payment_method)
        if not res.get("ok"):
            return jsonify(res), 400
        res["slots"] = db.get_all_slots()
        return jsonify(res)

    # ── Admin / Simulator APIs ────────────────────────────────────────────────

    @app.post("/api/admin/login")
    def api_admin_login():
        data = request.get_json(silent=True) or {}
        passcode = str(data.get("passcode", "")).strip()
        if passcode != ADMIN_PASSCODE:
            return jsonify({"ok": False, "error": "Incorrect passcode. Please try again."}), 403
        session["is_admin"] = True
        return jsonify({"ok": True})

    @app.post("/api/admin/logout")
    def api_admin_logout():
        session.pop("is_admin", None)
        return jsonify({"ok": True, "locked": True})

    @app.get("/api/admin/state")
    @admin_required
    def api_admin_state():
        slots = db.get_all_slots()
        alerts = [s for s in slots if s.get("unauthorized_alert")]
        return jsonify(
            {
                "ok": True,
                "slots": slots,
                "tariffs": db.get_tariffs(),
                "gate": db.get_system_state(),
                "recent_sessions": db.get_recent_sessions(limit=20),
                "unauthorized_alerts": alerts,
                "backend_info": db.get_backend_info(),
            }
        )

    @app.post("/api/admin/slot/<slot_id>/status")
    @admin_required
    def api_admin_slot_status(slot_id: str):
        data = request.get_json(silent=True) or {}
        status = str(data.get("status", "")).upper()
        res = db.admin_toggle_slot_status(slot_id.upper(), status)
        if not res.get("ok"):
            return jsonify(res), 400
        res["slots"] = db.get_all_slots()
        return jsonify(res)

    @app.post("/api/admin/slot/<slot_id>/sensor")
    @admin_required
    def api_admin_slot_sensor(slot_id: str):
        data = request.get_json(silent=True) or {}
        sensor_occupied = bool(int(data.get("sensor_occupied", 0)))
        res = db.admin_toggle_sensor(slot_id.upper(), sensor_occupied)
        if not res.get("ok"):
            return jsonify(res), 400
        res["slots"] = db.get_all_slots()
        res["gate"] = db.get_system_state()
        res["recent_sessions"] = db.get_recent_sessions(limit=20)
        return jsonify(res)

    @app.post("/api/admin/slot/<slot_id>/ev-kwh")
    @admin_required
    def api_admin_slot_ev_kwh(slot_id: str):
        data = request.get_json(silent=True) or {}
        raw_kwh = data.get("kwh")
        if raw_kwh is None or str(raw_kwh).strip() == "":
            return jsonify({"ok": False, "error": "Please enter a kWh value."}), 400
        try:
            kwh = float(raw_kwh)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Invalid kWh number."}), 400
        res = db.admin_set_ev_kwh(slot_id.upper(), kwh)
        if not res.get("ok"):
            return jsonify(res), 400
        res["slots"] = db.get_all_slots()
        res["recent_sessions"] = db.get_recent_sessions(limit=20)
        res["tariffs"] = db.get_tariffs()
        return jsonify(res)

    @app.post("/api/admin/slot/<slot_id>/add-time")
    @admin_required
    def api_admin_slot_add_time(slot_id: str):
        data = request.get_json(silent=True) or {}
        try:
            minutes = int(data.get("minutes", 30))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Invalid minutes."}), 400
        res = db.admin_adjust_duration(slot_id.upper(), minutes)
        if not res.get("ok"):
            return jsonify(res), 400
        res["slots"] = db.get_all_slots()
        res["recent_sessions"] = db.get_recent_sessions(limit=20)
        return jsonify(res)

    @app.post("/api/admin/tariffs")
    @admin_required
    def api_admin_tariffs():
        data = request.get_json(silent=True) or {}
        try:
            tariffs = db.update_tariffs(data)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Invalid tariff values."}), 400
        return jsonify({"ok": True, "tariffs": tariffs})

    @app.post("/api/admin/gate/close")
    @admin_required
    def api_admin_gate_close():
        gate = db.close_gate()
        return jsonify({"ok": True, "gate": gate})

    @app.post("/api/admin/entry-gate/check")
    @admin_required
    def api_admin_entry_gate_check():
        data = request.get_json(silent=True) or {}
        force_reset = bool(data.get("force_reset", True))
        res = db.verify_entry_gate_closure(force_clear_fault=force_reset)
        return jsonify(res)

    @app.post("/api/admin/entry-gate/fault")
    @admin_required
    def api_admin_entry_gate_fault():
        data = request.get_json(silent=True) or {}
        fault = bool(data.get("fault", True))
        res = db.admin_set_entry_gate_fault(fault)
        return jsonify(res)

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_DEBUG", "0") == "1")
