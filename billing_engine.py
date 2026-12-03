"""Billing and nearest-slot selection helper.

Uses the compiled C++17 binary (cpp/parking_engine or cpp/parking_engine.exe)
when available and falls back seamlessly to an identical pure-Python
implementation so Render and zero-compiler environments work out of the box.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CPP_DIR = BASE_DIR / "cpp"


def _find_cpp_binary() -> Path | None:
    candidates = [
        CPP_DIR / "parking_engine.exe",
        CPP_DIR / "parking_engine",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def get_engine_status() -> dict[str, Any]:
    binary = _find_cpp_binary()
    return {
        "mode": "cpp" if binary else "python_fallback",
        "binary_path": str(binary) if binary else None,
    }


def is_peak_hour_now(peak_mode: str, now: datetime | None = None) -> bool:
    mode = (peak_mode or "AUTO").upper()
    if mode == "ON":
        return True
    if mode == "OFF":
        return False
    dt = now or datetime.now()
    # Morning commute (09:00-11:59) and evening rush (17:00-20:59)
    return (9 <= dt.hour < 12) or (17 <= dt.hour < 21)


def _select_slot_python(
    slots: list[dict[str, Any]],
    wheel_type: str,
    wants_ev: bool,
    allow_fallback: bool,
) -> dict[str, Any]:
    eligible = [
        s
        for s in slots
        if s["wheel_type"] == wheel_type
        and s["status"] == "AVAILABLE"
        and int(s.get("sensor_occupied", 0)) == 0
    ]

    if wants_ev:
        exact = [s for s in eligible if int(s["is_ev_charger"]) == 1]
        fallback = [s for s in eligible if int(s["is_ev_charger"]) == 0]
    else:
        exact = [s for s in eligible if int(s["is_ev_charger"]) == 0]
        fallback = [s for s in eligible if int(s["is_ev_charger"]) == 1]

    sort_key = lambda s: (int(s["distance_rank"]), str(s["lane"]), str(s["slot_id"]))
    exact.sort(key=sort_key)
    fallback.sort(key=sort_key)

    if exact:
        chosen = exact[0]
        return {
            "ok": True,
            "status": "ALLOCATED",
            "slot_id": chosen["slot_id"],
            "distance_rank": int(chosen["distance_rank"]),
            "fallback_used": False,
        }

    if wants_ev and fallback:
        candidate = fallback[0]
        if allow_fallback:
            return {
                "ok": True,
                "status": "ALLOCATED",
                "slot_id": candidate["slot_id"],
                "distance_rank": int(candidate["distance_rank"]),
                "fallback_used": True,
            }
        return {
            "ok": True,
            "status": "EV_FALLBACK_OFFER",
            "candidate_slot_id": candidate["slot_id"],
            "distance_rank": int(candidate["distance_rank"]),
        }

    if not wants_ev and fallback:
        chosen = fallback[0]
        return {
            "ok": True,
            "status": "ALLOCATED",
            "slot_id": chosen["slot_id"],
            "distance_rank": int(chosen["distance_rank"]),
            "fallback_used": True,
        }

    return {"ok": False, "status": "FULL"}


def select_slot(
    slots: list[dict[str, Any]],
    wheel_type: str,
    wants_ev: bool,
    allow_fallback: bool = False,
) -> dict[str, Any]:
    binary = _find_cpp_binary()
    if binary and os.environ.get("DISABLE_CPP_ENGINE") != "1":
        args = [
            str(binary),
            "allocate",
            wheel_type,
            "1" if wants_ev else "0",
            "1" if allow_fallback else "0",
        ]
        for s in slots:
            args.append(
                f"{s['slot_id']},{s['lane']},{s['wheel_type']},"
                f"{int(s['is_ev_charger'])},{int(s['distance_rank'])},"
                f"{s['status']},{int(s.get('sensor_occupied', 0))}"
            )
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                result = json.loads(proc.stdout.strip())
                result["engine"] = "cpp"
                return result
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass

    result = _select_slot_python(slots, wheel_type, wants_ev, allow_fallback)
    result["engine"] = "python_fallback"
    return result


def _calculate_bill_python(
    wheel_type: str,
    duration_minutes: int,
    grace_minutes: int,
    rate_2w: float,
    rate_4w: float,
    peak_multiplier: float,
    is_peak: bool,
    is_ev_slot: bool,
    energy_kwh: float,
    ev_rate: float,
) -> dict[str, Any]:
    duration_minutes = max(0, int(duration_minutes))
    grace_minutes = max(0, int(grace_minutes))
    billable_minutes = max(0, duration_minutes - grace_minutes)
    hourly_rate = float(rate_2w) if wheel_type == "2W" else float(rate_4w)
    applied_multiplier = float(peak_multiplier) if is_peak else 1.0

    parking_fee = round((billable_minutes / 60.0) * hourly_rate * applied_multiplier, 2)
    applied_kwh = max(0.0, float(energy_kwh)) if is_ev_slot else 0.0
    ev_fee = round(applied_kwh * float(ev_rate), 2) if (is_ev_slot and applied_kwh > 0.0) else 0.0
    total_amount = round(parking_fee + ev_fee, 2)

    return {
        "ok": True,
        "duration_minutes": duration_minutes,
        "grace_minutes": grace_minutes,
        "billable_minutes": billable_minutes,
        "hourly_rate": round(hourly_rate, 2),
        "applied_multiplier": round(applied_multiplier, 2),
        "parking_fee": parking_fee,
        "ev_kwh": round(applied_kwh, 2),
        "ev_rate": round(float(ev_rate), 2),
        "ev_fee": ev_fee,
        "total_amount": total_amount,
    }


def calculate_bill(
    wheel_type: str,
    duration_minutes: int,
    grace_minutes: int,
    rate_2w: float,
    rate_4w: float,
    peak_multiplier: float,
    is_peak: bool,
    is_ev_slot: bool,
    energy_kwh: float,
    ev_rate: float,
) -> dict[str, Any]:
    binary = _find_cpp_binary()
    if binary and os.environ.get("DISABLE_CPP_ENGINE") != "1":
        args = [
            str(binary),
            "bill",
            wheel_type,
            str(max(0, int(duration_minutes))),
            str(max(0, int(grace_minutes))),
            f"{float(rate_2w):.2f}",
            f"{float(rate_4w):.2f}",
            f"{float(peak_multiplier):.2f}",
            "1" if is_peak else "0",
            "1" if is_ev_slot else "0",
            f"{max(0.0, float(energy_kwh)):.2f}",
            f"{max(0.0, float(ev_rate)):.2f}",
        ]
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                result = json.loads(proc.stdout.strip())
                result["engine"] = "cpp"
                return result
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass

    result = _calculate_bill_python(
        wheel_type=wheel_type,
        duration_minutes=duration_minutes,
        grace_minutes=grace_minutes,
        rate_2w=rate_2w,
        rate_4w=rate_4w,
        peak_multiplier=peak_multiplier,
        is_peak=is_peak,
        is_ev_slot=is_ev_slot,
        energy_kwh=energy_kwh,
        ev_rate=ev_rate,
    )
    result["engine"] = "python_fallback"
    return result
