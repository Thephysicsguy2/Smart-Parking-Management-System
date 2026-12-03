"""Dual-backend database layer supporting MySQL (PyMySQL) and SQLite fallback.

Provides ACID transaction guarantees (`BEGIN IMMEDIATE` on SQLite,
`START TRANSACTION` + `SELECT ... FOR UPDATE` on MySQL) for slot allocation,
sensor updates, billing settlement, and live tariff administration.
"""

from __future__ import annotations

import math
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import billing_engine

try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SQLITE_PATH = BASE_DIR / "parking.db"

SEED_SLOTS = [
    ("1A", "A", "2W", 0, 1),
    ("2A", "A", "2W", 0, 2),
    ("3A", "A", "2W", 1, 3),
    ("4A", "A", "4W", 0, 4),
    ("5A", "A", "4W", 0, 5),
    ("1B", "B", "4W", 0, 1),
    ("2B", "B", "4W", 1, 2),
    ("3B", "B", "4W", 1, 3),
    ("4B", "B", "2W", 0, 4),
    ("5B", "B", "2W", 1, 5),
]

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS drivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    mobile TEXT NOT NULL,
    plate_number TEXT NOT NULL UNIQUE,
    vehicle_type TEXT NOT NULL DEFAULT '4W' CHECK (vehicle_type IN ('2W', '4W')),
    is_ev INTEGER NOT NULL DEFAULT 0,
    autopay_enabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parking_slots (
    slot_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL CHECK (lane IN ('A', 'B')),
    wheel_type TEXT NOT NULL CHECK (wheel_type IN ('2W', '4W')),
    is_ev_charger INTEGER NOT NULL DEFAULT 0,
    distance_rank INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'AVAILABLE' CHECK (status IN ('AVAILABLE', 'OCCUPIED')),
    sensor_occupied INTEGER NOT NULL DEFAULT 0,
    beacon_active INTEGER NOT NULL DEFAULT 0,
    ev_kwh_delivered REAL NOT NULL DEFAULT 0.0,
    current_session_id INTEGER NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parking_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id INTEGER NULL,
    plate_number TEXT NOT NULL,
    driver_name TEXT NOT NULL,
    mobile TEXT NOT NULL,
    vehicle_type TEXT NOT NULL CHECK (vehicle_type IN ('2W', '4W')),
    wants_ev INTEGER NOT NULL DEFAULT 0,
    autopay_enabled INTEGER NOT NULL DEFAULT 0,
    slot_id TEXT NOT NULL,
    is_ev_slot INTEGER NOT NULL DEFAULT 0,
    entry_time TEXT NOT NULL,
    arrived_time TEXT NULL,
    departure_detected INTEGER NOT NULL DEFAULT 0,
    exit_time TEXT NULL,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    grace_minutes INTEGER NOT NULL DEFAULT 15,
    peak_multiplier REAL NOT NULL DEFAULT 1.0,
    parking_fee REAL NOT NULL DEFAULT 0.0,
    ev_kwh REAL NOT NULL DEFAULT 0.0,
    ev_fee REAL NOT NULL DEFAULT 0.0,
    total_amount REAL NOT NULL DEFAULT 0.0,
    payment_method TEXT NOT NULL DEFAULT 'NONE',
    payment_status TEXT NOT NULL DEFAULT 'PENDING',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL,
    FOREIGN KEY (driver_id) REFERENCES drivers(id) ON DELETE SET NULL,
    FOREIGN KEY (slot_id) REFERENCES parking_slots(slot_id)
);

CREATE TABLE IF NOT EXISTS tariff_settings (
    id INTEGER PRIMARY KEY,
    rate_2w_per_hour REAL NOT NULL DEFAULT 20.0,
    rate_4w_per_hour REAL NOT NULL DEFAULT 40.0,
    ev_rate_per_kwh REAL NOT NULL DEFAULT 12.0,
    grace_period_minutes INTEGER NOT NULL DEFAULT 15,
    peak_multiplier REAL NOT NULL DEFAULT 1.25,
    peak_mode TEXT NOT NULL DEFAULT 'AUTO',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS system_state (
    id INTEGER PRIMARY KEY,
    entry_gate_status TEXT NOT NULL DEFAULT 'CLOSED',
    entry_gate_closed_verified INTEGER NOT NULL DEFAULT 1,
    entry_gate_fault INTEGER NOT NULL DEFAULT 0,
    last_entry_plate TEXT NULL,
    last_entry_reason TEXT NULL,
    entry_gate_opened_at TEXT NULL,
    entry_gate_closed_at TEXT NULL,
    exit_gate_status TEXT NOT NULL DEFAULT 'CLOSED',
    last_gate_plate TEXT NULL,
    last_gate_reason TEXT NULL,
    gate_opened_at TEXT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now_dt() -> datetime:
    return datetime.now().replace(microsecond=0)


def _now_str() -> str:
    return _now_dt().strftime("%Y-%m-%d %H:%M:%S")


def _parse_dt(val: Any) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.replace(microsecond=0)
    text = str(val).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None


def _fmt_dt(val: Any) -> str | None:
    dt = _parse_dt(val)
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


def _mysql_config_from_env() -> dict[str, Any] | None:
    url = os.environ.get("MYSQL_URL") or os.environ.get("DATABASE_URL")
    if url and url.startswith("mysql"):
        parsed = urlparse(url)
        return {
            "host": parsed.hostname or "localhost",
            "port": parsed.port or 3306,
            "user": parsed.username or "root",
            "password": parsed.password or "",
            "database": (parsed.path or "/smart_parking").lstrip("/") or "smart_parking",
        }
    host = os.environ.get("MYSQL_HOST")
    if host:
        return {
            "host": host,
            "port": int(os.environ.get("MYSQL_PORT", "3306")),
            "user": os.environ.get("MYSQL_USER", "root"),
            "password": os.environ.get("MYSQL_PASSWORD", ""),
            "database": os.environ.get("MYSQL_DATABASE", "smart_parking"),
        }
    return None


class DatabaseManager:
    def __init__(self, sqlite_path: str | Path | None = None):
        self.sqlite_path = Path(sqlite_path or os.environ.get("SQLITE_PATH") or DEFAULT_SQLITE_PATH)
        self.mysql_cfg = _mysql_config_from_env() if sqlite_path is None else None
        self.backend = "sqlite"
        self.backend_detail = f"SQLite ({self.sqlite_path.name})"
        self._detect_backend()
        self.init_db()

    def _detect_backend(self) -> None:
        if self.mysql_cfg and pymysql is not None:
            try:
                conn = pymysql.connect(
                    host=self.mysql_cfg["host"],
                    port=self.mysql_cfg["port"],
                    user=self.mysql_cfg["user"],
                    password=self.mysql_cfg["password"],
                    database=self.mysql_cfg["database"],
                    connect_timeout=3,
                    cursorclass=pymysql.cursors.DictCursor,
                    autocommit=False,
                )
                conn.close()
                self.backend = "mysql"
                self.backend_detail = f"MySQL ({self.mysql_cfg['host']}:{self.mysql_cfg['port']}/{self.mysql_cfg['database']})"
                return
            except Exception:
                # Seamless fallback to SQLite when MySQL isn't reachable
                pass
        self.backend = "sqlite"
        self.backend_detail = f"SQLite Fallback ({self.sqlite_path.name})"

    def _connect(self):
        if self.backend == "mysql":
            return pymysql.connect(
                host=self.mysql_cfg["host"],
                port=self.mysql_cfg["port"],
                user=self.mysql_cfg["user"],
                password=self.mysql_cfg["password"],
                database=self.mysql_cfg["database"],
                cursorclass=pymysql.cursors.DictCursor,
                autocommit=False,
            )
        conn = sqlite3.connect(
            str(self.sqlite_path),
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _adapt_sql(self, sql: str) -> str:
        if self.backend == "mysql":
            return sql.replace("?", "%s")
        return sql

    @contextmanager
    def transaction(self, immediate: bool = True):
        conn = self._connect()
        try:
            if self.backend == "mysql":
                conn.begin()
            else:
                conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _fetchone(self, conn, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        cur = conn.cursor()
        cur.execute(self._adapt_sql(sql), params)
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def _fetchall(self, conn, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        cur = conn.cursor()
        cur.execute(self._adapt_sql(sql), params)
        rows = cur.fetchall()
        return [dict(r) for r in rows]

    def _execute(self, conn, sql: str, params: tuple = ()) -> int:
        cur = conn.cursor()
        cur.execute(self._adapt_sql(sql), params)
        return cur.lastrowid

    def init_db(self) -> None:
        if self.backend == "mysql":
            self._init_mysql()
            return

        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction(immediate=True) as conn:
            for stmt in SQLITE_DDL.strip().split(";"):
                cleaned = stmt.strip()
                if cleaned:
                    conn.execute(cleaned)

            now = _now_str()
            for slot_id, lane, wheel_type, is_ev, rank in SEED_SLOTS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO parking_slots
                    (slot_id, lane, wheel_type, is_ev_charger, distance_rank, status, sensor_occupied, beacon_active, ev_kwh_delivered, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'AVAILABLE', 0, 0, 0.0, ?)
                    """,
                    (slot_id, lane, wheel_type, is_ev, rank, now),
                )

            conn.execute(
                """
                INSERT OR IGNORE INTO tariff_settings
                (id, rate_2w_per_hour, rate_4w_per_hour, ev_rate_per_kwh, grace_period_minutes, peak_multiplier, peak_mode, updated_at)
                VALUES (1, 20.0, 40.0, 12.0, 15, 1.25, 'AUTO', ?)
                """,
                (now,),
            )

            # Safe column migration for existing SQLite databases before seeding
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(system_state)").fetchall()
            }
            migrations = {
                "entry_gate_status": "ALTER TABLE system_state ADD COLUMN entry_gate_status TEXT NOT NULL DEFAULT 'CLOSED'",
                "entry_gate_closed_verified": "ALTER TABLE system_state ADD COLUMN entry_gate_closed_verified INTEGER NOT NULL DEFAULT 1",
                "entry_gate_fault": "ALTER TABLE system_state ADD COLUMN entry_gate_fault INTEGER NOT NULL DEFAULT 0",
                "last_entry_plate": "ALTER TABLE system_state ADD COLUMN last_entry_plate TEXT NULL",
                "last_entry_reason": "ALTER TABLE system_state ADD COLUMN last_entry_reason TEXT NULL",
                "entry_gate_opened_at": "ALTER TABLE system_state ADD COLUMN entry_gate_opened_at TEXT NULL",
                "entry_gate_closed_at": "ALTER TABLE system_state ADD COLUMN entry_gate_closed_at TEXT NULL",
            }
            for col_name, alter_sql in migrations.items():
                if col_name not in existing_cols:
                    conn.execute(alter_sql)

            conn.execute(
                """
                INSERT OR IGNORE INTO system_state
                (id, entry_gate_status, entry_gate_closed_verified, entry_gate_fault, last_entry_plate, last_entry_reason,
                 entry_gate_opened_at, entry_gate_closed_at, exit_gate_status, last_gate_plate, last_gate_reason, gate_opened_at, updated_at)
                VALUES (1, 'CLOSED', 1, 0, NULL, 'Entry gate ready', NULL, NULL, 'CLOSED', NULL, 'Gate ready', NULL, ?)
                """,
                (now,),
            )

    def _init_mysql(self) -> None:
        schema_file = BASE_DIR / "schema.sql"
        if not schema_file.is_file():
            return
        with self.transaction(immediate=True) as conn:
            cur = conn.cursor()
            cur.execute("SHOW TABLES LIKE 'parking_slots'")
            exists = cur.fetchone()
            if not exists:
                raw = schema_file.read_text(encoding="utf-8")
                for stmt in raw.split(";"):
                    cleaned = stmt.strip()
                    if not cleaned or cleaned.upper().startswith("CREATE DATABASE") or cleaned.upper().startswith("USE "):
                        continue
                    cur.execute(cleaned)

    def get_backend_info(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "detail": self.backend_detail,
            "cpp_engine": billing_engine.get_engine_status(),
        }

    def _serialize_session(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        out = dict(row)
        for key in ("entry_time", "arrived_time", "exit_time", "created_at"):
            if key in out:
                out[key] = _fmt_dt(out[key])
        for key in ("wants_ev", "autopay_enabled", "is_ev_slot", "departure_detected"):
            if key in out:
                out[key] = bool(int(out[key]))
        for key in ("peak_multiplier", "parking_fee", "ev_kwh", "ev_fee", "total_amount"):
            if key in out and out[key] is not None:
                out[key] = round(float(out[key]), 2)
        return out

    def _serialize_slot(self, row: dict[str, Any]) -> dict[str, Any]:
        out = dict(row)
        out["is_ev_charger"] = bool(int(out["is_ev_charger"]))
        out["sensor_occupied"] = bool(int(out["sensor_occupied"]))
        out["beacon_active"] = bool(int(out["beacon_active"]))
        out["ev_kwh_delivered"] = round(float(out["ev_kwh_delivered"] or 0.0), 2)
        if out.get("charging_fee") is not None:
            out["charging_fee"] = round(float(out["charging_fee"]), 2)
        out["distance_rank"] = int(out["distance_rank"])
        out["unauthorized_alert"] = out["status"] == "AVAILABLE" and out["sensor_occupied"]
        out["updated_at"] = _fmt_dt(out.get("updated_at"))
        if out.get("session_entry_time"):
            out["session_entry_time"] = _fmt_dt(out["session_entry_time"])
        if out.get("session_autopay") is not None:
            out["session_autopay"] = bool(int(out["session_autopay"]))
        if out.get("session_total_amount") is not None:
            out["session_total_amount"] = round(float(out["session_total_amount"]), 2)
        return out

    def get_tariffs(self) -> dict[str, Any]:
        with self.transaction(immediate=False) as conn:
            row = self._fetchone(conn, "SELECT * FROM tariff_settings WHERE id = 1")
            is_peak = billing_engine.is_peak_hour_now(row["peak_mode"])
            return {
                "rate_2w_per_hour": round(float(row["rate_2w_per_hour"]), 2),
                "rate_4w_per_hour": round(float(row["rate_4w_per_hour"]), 2),
                "ev_rate_per_kwh": round(float(row["ev_rate_per_kwh"]), 2),
                "grace_period_minutes": int(row["grace_period_minutes"]),
                "peak_multiplier": round(float(row["peak_multiplier"]), 2),
                "peak_mode": row["peak_mode"],
                "is_peak_now": is_peak,
                "updated_at": _fmt_dt(row.get("updated_at")),
            }

    def update_tariffs(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = _now_str()
        with self.transaction(immediate=True) as conn:
            current = self._fetchone(conn, "SELECT * FROM tariff_settings WHERE id = 1")
            rate_2w = max(0.0, float(payload.get("rate_2w_per_hour", current["rate_2w_per_hour"])))
            rate_4w = max(0.0, float(payload.get("rate_4w_per_hour", current["rate_4w_per_hour"])))
            ev_rate = max(0.0, float(payload.get("ev_rate_per_kwh", current["ev_rate_per_kwh"])))
            grace = max(0, int(payload.get("grace_period_minutes", current["grace_period_minutes"])))
            peak_mult = max(1.0, float(payload.get("peak_multiplier", current["peak_multiplier"])))
            peak_mode = str(payload.get("peak_mode", current["peak_mode"])).upper()
            if peak_mode not in ("AUTO", "ON", "OFF"):
                peak_mode = "AUTO"

            self._execute(
                conn,
                """
                UPDATE tariff_settings
                SET rate_2w_per_hour = ?, rate_4w_per_hour = ?, ev_rate_per_kwh = ?,
                    grace_period_minutes = ?, peak_multiplier = ?, peak_mode = ?, updated_at = ?
                WHERE id = 1
                """,
                (rate_2w, rate_4w, ev_rate, grace, peak_mult, peak_mode, now),
            )
            active_sessions = self._fetchall(
                conn,
                "SELECT id FROM parking_sessions WHERE status IN ('ACTIVE', 'EXIT_PENDING')",
            )
            for sess in active_sessions:
                self._recalculate_active_session(conn, sess["id"])
        return self.get_tariffs()

    def _serialize_gate_state(self, row: dict[str, Any]) -> dict[str, Any]:
        entry_status = row.get("entry_gate_status") or "CLOSED"
        entry_verified = bool(int(row.get("entry_gate_closed_verified", 1)))
        entry_fault = bool(int(row.get("entry_gate_fault", 0)))
        return {
            "entry_gate_status": entry_status,
            "entry_gate_closed_verified": entry_verified,
            "entry_gate_fault": entry_fault,
            "entry_gate_warning": (entry_status != "CLOSED") or (not entry_verified) or entry_fault,
            "last_entry_plate": row.get("last_entry_plate"),
            "last_entry_reason": row.get("last_entry_reason") or "Entry gate ready",
            "entry_gate_opened_at": _fmt_dt(row.get("entry_gate_opened_at")),
            "entry_gate_closed_at": _fmt_dt(row.get("entry_gate_closed_at")),
            "exit_gate_status": row["exit_gate_status"],
            "last_gate_plate": row["last_gate_plate"],
            "last_gate_reason": row["last_gate_reason"],
            "gate_opened_at": _fmt_dt(row.get("gate_opened_at")),
            "updated_at": _fmt_dt(row.get("updated_at")),
        }

    def get_system_state(self) -> dict[str, Any]:
        with self.transaction(immediate=False) as conn:
            row = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")
            return self._serialize_gate_state(row)

    def verify_entry_gate_closure(self, plate_number: str | None = None, force_clear_fault: bool = False) -> dict[str, Any]:
        now = _now_str()
        with self.transaction(immediate=True) as conn:
            state = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")
            fault = bool(int(state.get("entry_gate_fault", 0)))
            plate = (plate_number or state.get("last_entry_plate") or "").strip().upper() or None

            if fault and not force_clear_fault:
                self._execute(
                    conn,
                    """
                    UPDATE system_state
                    SET entry_gate_status = 'OPEN', entry_gate_closed_verified = 0,
                        last_entry_reason = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (
                        f"WARNING: Entry barrier failed to close after {plate or 'vehicle'} check-in!",
                        now,
                    ),
                )
                updated = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")
                return {
                    "ok": False,
                    "gate_closed": False,
                    "error": "Entry gate closure check failed: barrier sensor reports OPEN / jammed.",
                    "gate": self._serialize_gate_state(updated),
                }

            self._execute(
                conn,
                """
                UPDATE system_state
                SET entry_gate_status = 'CLOSED', entry_gate_closed_verified = 1,
                    entry_gate_fault = 0, entry_gate_closed_at = ?,
                    last_entry_reason = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    now,
                    f"Entry barrier closed & verified after {plate or 'vehicle'} entered",
                    now,
                ),
            )
            updated = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")
            return {
                "ok": True,
                "gate_closed": True,
                "gate": self._serialize_gate_state(updated),
            }

    def admin_set_entry_gate_fault(self, fault_active: bool) -> dict[str, Any]:
        now = _now_str()
        with self.transaction(immediate=True) as conn:
            if fault_active:
                self._execute(
                    conn,
                    """
                    UPDATE system_state
                    SET entry_gate_fault = 1, entry_gate_status = 'OPEN',
                        entry_gate_closed_verified = 0,
                        last_entry_reason = 'Simulated entry gate obstruction / stuck OPEN',
                        updated_at = ?
                    WHERE id = 1
                    """,
                    (now,),
                )
            else:
                self._execute(
                    conn,
                    """
                    UPDATE system_state
                    SET entry_gate_fault = 0, entry_gate_status = 'CLOSED',
                        entry_gate_closed_verified = 1, entry_gate_closed_at = ?,
                        last_entry_reason = 'Entry barrier cleared & verified CLOSED',
                        updated_at = ?
                    WHERE id = 1
                    """,
                    (now, now),
                )
            updated = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")
            return {"ok": True, "gate": self._serialize_gate_state(updated)}

    def close_gate(self) -> dict[str, Any]:
        now = _now_str()
        with self.transaction(immediate=True) as conn:
            self._execute(
                conn,
                """
                UPDATE system_state
                SET exit_gate_status = 'CLOSED', last_gate_reason = 'Gate reset to ready', updated_at = ?
                WHERE id = 1
                """,
                (now,),
            )
        return self.get_system_state()

    def get_all_slots(self) -> list[dict[str, Any]]:
        with self.transaction(immediate=False) as conn:
            tariffs = self._fetchone(conn, "SELECT ev_rate_per_kwh FROM tariff_settings WHERE id = 1")
            ev_rate = float(tariffs["ev_rate_per_kwh"]) if tariffs else 12.0
            rows = self._fetchall(
                conn,
                """
                SELECT s.*,
                       ps.plate_number AS session_plate,
                       ps.driver_name AS session_driver_name,
                       ps.vehicle_type AS session_vehicle_type,
                       ps.autopay_enabled AS session_autopay,
                       ps.entry_time AS session_entry_time,
                       ps.status AS session_status,
                       ps.total_amount AS session_total_amount
                FROM parking_slots s
                LEFT JOIN parking_sessions ps ON s.current_session_id = ps.id
                ORDER BY s.lane ASC, s.distance_rank ASC
                """,
            )
            out = []
            for r in rows:
                r["charging_fee"] = (
                    round(float(r["ev_kwh_delivered"] or 0.0) * ev_rate, 2)
                    if int(r["is_ev_charger"]) == 1
                    else 0.0
                )
                out.append(self._serialize_slot(r))
            return out

    def upsert_driver(
        self,
        full_name: str,
        mobile: str,
        plate_number: str,
        vehicle_type: str,
        is_ev: bool,
        autopay_enabled: bool,
    ) -> dict[str, Any]:
        plate = plate_number.strip().upper().replace(" ", "")
        vtype = "2W" if vehicle_type == "2W" else "4W"
        now = _now_str()

        with self.transaction(immediate=True) as conn:
            existing = self._fetchone(conn, "SELECT * FROM drivers WHERE plate_number = ?", (plate,))
            if existing:
                self._execute(
                    conn,
                    """
                    UPDATE drivers
                    SET full_name = ?, mobile = ?, vehicle_type = ?, is_ev = ?, autopay_enabled = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (full_name.strip(), mobile.strip(), vtype, int(is_ev), int(autopay_enabled), now, existing["id"]),
                )
                driver_id = existing["id"]
            else:
                driver_id = self._execute(
                    conn,
                    """
                    INSERT INTO drivers (full_name, mobile, plate_number, vehicle_type, is_ev, autopay_enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (full_name.strip(), mobile.strip(), plate, vtype, int(is_ev), int(autopay_enabled), now, now),
                )
            row = self._fetchone(conn, "SELECT * FROM drivers WHERE id = ?", (driver_id,))
            return {
                "id": row["id"],
                "full_name": row["full_name"],
                "mobile": row["mobile"],
                "plate_number": row["plate_number"],
                "vehicle_type": row["vehicle_type"],
                "is_ev": bool(int(row["is_ev"])),
                "autopay_enabled": bool(int(row["autopay_enabled"])),
            }

    def allocate_slot(
        self,
        plate_number: str,
        full_name: str,
        mobile: str,
        vehicle_type: str,
        wants_ev: bool,
        autopay_enabled: bool,
        allow_fallback: bool = False,
        defer_entry_close: bool = False,
    ) -> dict[str, Any]:
        plate = plate_number.strip().upper().replace(" ", "")
        vtype = "2W" if vehicle_type == "2W" else "4W"
        now = _now_str()

        driver = self.upsert_driver(full_name, mobile, plate, vtype, wants_ev, autopay_enabled)

        with self.transaction(immediate=True) as conn:
            # 1. Check if this plate already has an active or exit-pending session
            existing_session = self._fetchone(
                conn,
                """
                SELECT * FROM parking_sessions
                WHERE plate_number = ? AND status IN ('ACTIVE', 'EXIT_PENDING')
                ORDER BY id DESC LIMIT 1
                """,
                (plate,),
            )
            if existing_session:
                # Sync autopay preference on existing active session
                self._execute(
                    conn,
                    "UPDATE parking_sessions SET autopay_enabled = ?, driver_name = ?, mobile = ? WHERE id = ?",
                    (int(autopay_enabled), full_name.strip(), mobile.strip(), existing_session["id"]),
                )
                refreshed = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (existing_session["id"],))
                slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (refreshed["slot_id"],))
                return {
                    "ok": True,
                    "status": "ALREADY_ALLOCATED",
                    "session": self._serialize_session(refreshed),
                    "slot": self._serialize_slot(slot),
                    "fallback_used": bool(wants_ev and not int(refreshed["is_ev_slot"])),
                    "engine": "existing_session",
                }

            # 2. Lock slot rows inside ACID transaction
            lock_suffix = " FOR UPDATE" if self.backend == "mysql" else ""
            slots = self._fetchall(conn, f"SELECT * FROM parking_slots ORDER BY distance_rank ASC, lane ASC{lock_suffix}")

            selection = billing_engine.select_slot(
                slots=slots,
                wheel_type=vtype,
                wants_ev=wants_ev,
                allow_fallback=allow_fallback,
            )

            if selection["status"] == "EV_FALLBACK_OFFER":
                return {
                    "ok": True,
                    "status": "EV_FALLBACK_OFFER",
                    "candidate_slot_id": selection["candidate_slot_id"],
                    "distance_rank": selection["distance_rank"],
                    "message": (
                        f"All {vtype} EV charging slots are currently occupied. "
                        f"Standard slot {selection['candidate_slot_id']} (Rank {selection['distance_rank']}) "
                        f"is available nearby with ₹0 EV charging fee."
                    ),
                    "engine": selection.get("engine"),
                }

            if selection["status"] == "FULL":
                return {
                    "ok": False,
                    "status": "FULL",
                    "message": (
                        f"We're sorry — all ground-floor {vtype} slots are currently occupied or unavailable. "
                        "Please check back in a few minutes or speak with the ground-floor attendant."
                    ),
                    "engine": selection.get("engine"),
                }

            chosen_id = selection["slot_id"]
            chosen_slot = next(s for s in slots if s["slot_id"] == chosen_id)
            tariffs = self._fetchone(conn, "SELECT * FROM tariff_settings WHERE id = 1")

            session_id = self._execute(
                conn,
                """
                INSERT INTO parking_sessions (
                    driver_id, plate_number, driver_name, mobile, vehicle_type,
                    wants_ev, autopay_enabled, slot_id, is_ev_slot,
                    entry_time, grace_minutes, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                """,
                (
                    driver["id"],
                    plate,
                    full_name.strip(),
                    mobile.strip(),
                    vtype,
                    int(wants_ev),
                    int(autopay_enabled),
                    chosen_id,
                    int(chosen_slot["is_ev_charger"]),
                    now,
                    int(tariffs["grace_period_minutes"]),
                    now,
                ),
            )

            self._execute(
                conn,
                """
                UPDATE parking_slots
                SET status = 'OCCUPIED', beacon_active = 1, ev_kwh_delivered = 0.0,
                    current_session_id = ?, updated_at = ?
                WHERE slot_id = ?
                """,
                (session_id, now, chosen_id),
            )

            # Open main entry gate for check-in, then perform post-entry closure check
            sys_state = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")
            gate_fault = bool(int(sys_state.get("entry_gate_fault", 0))) if sys_state else False

            if defer_entry_close:
                self._execute(
                    conn,
                    """
                    UPDATE system_state
                    SET entry_gate_status = 'OPEN', entry_gate_closed_verified = 0,
                        last_entry_plate = ?, entry_gate_opened_at = ?,
                        last_entry_reason = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (plate, now, f"Entry gate OPEN for {plate} -> Bay {chosen_id}", now),
                )
                entry_cycle = {"opened": True, "closed": False, "verified": False, "sequence": ["OPEN"]}
            elif gate_fault:
                self._execute(
                    conn,
                    """
                    UPDATE system_state
                    SET entry_gate_status = 'OPEN', entry_gate_closed_verified = 0,
                        last_entry_plate = ?, entry_gate_opened_at = ?,
                        last_entry_reason = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (
                        plate,
                        now,
                        f"WARNING: Entry gate failed to close after {plate} entered Bay {chosen_id}!",
                        now,
                    ),
                )
                entry_cycle = {"opened": True, "closed": False, "verified": False, "sequence": ["OPEN", "OPEN_FAULT"]}
            else:
                self._execute(
                    conn,
                    """
                    UPDATE system_state
                    SET entry_gate_status = 'CLOSED', entry_gate_closed_verified = 1,
                        last_entry_plate = ?, entry_gate_opened_at = ?, entry_gate_closed_at = ?,
                        last_entry_reason = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (
                        plate,
                        now,
                        now,
                        f"Entry gate opened & verified CLOSED after {plate} entered Bay {chosen_id}",
                        now,
                    ),
                )
                entry_cycle = {"opened": True, "closed": True, "verified": True, "sequence": ["OPEN", "CLOSED"]}

            created_session = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (session_id,))
            updated_slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (chosen_id,))
            updated_gate = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")

            return {
                "ok": True,
                "status": "ALLOCATED",
                "session": self._serialize_session(created_session),
                "slot": self._serialize_slot(updated_slot),
                "gate": self._serialize_gate_state(updated_gate),
                "entry_gate_cycle": entry_cycle,
                "fallback_used": bool(selection.get("fallback_used", False)),
                "engine": selection.get("engine"),
            }

    def switch_vehicle(
        self,
        old_plate: str | None,
        new_plate: str,
        full_name: str,
        mobile: str,
        vehicle_type: str,
        wants_ev: bool,
        autopay_enabled: bool,
        allow_fallback: bool = False,
        defer_entry_close: bool = False,
    ) -> dict[str, Any]:
        old_p = old_plate.strip().upper().replace(" ", "") if old_plate else ""
        new_p = new_plate.strip().upper().replace(" ", "")
        vtype = "2W" if vehicle_type == "2W" else "4W"
        now = _now_str()

        if old_p:
            with self.transaction(immediate=True) as conn:
                old_session = self._fetchone(
                    conn,
                    """
                    SELECT ps.*, s.sensor_occupied
                    FROM parking_sessions ps
                    JOIN parking_slots s ON ps.slot_id = s.slot_id
                    WHERE ps.plate_number = ? AND ps.status = 'ACTIVE'
                    ORDER BY ps.id DESC LIMIT 1
                    """,
                    (old_p,),
                )
                if old_session:
                    # If only fixing a typo on the same vehicle type & EV match and not yet departed,
                    # update in-place when plate differs, OR release & reallocate if vehicle specs changed.
                    same_specs = (
                        old_session["vehicle_type"] == vtype
                        and bool(int(old_session["wants_ev"])) == bool(wants_ev)
                    )
                    if same_specs and old_p != new_p:
                        driver = self._fetchone(conn, "SELECT id FROM drivers WHERE plate_number = ?", (new_p,))
                        if not driver:
                            self._execute(
                                conn,
                                """
                                INSERT INTO drivers (full_name, mobile, plate_number, vehicle_type, is_ev, autopay_enabled, created_at, updated_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (full_name.strip(), mobile.strip(), new_p, vtype, int(wants_ev), int(autopay_enabled), now, now),
                            )
                        self._execute(
                            conn,
                            """
                            UPDATE parking_sessions
                            SET plate_number = ?, driver_name = ?, mobile = ?, autopay_enabled = ?
                            WHERE id = ?
                            """,
                            (new_p, full_name.strip(), mobile.strip(), int(autopay_enabled), old_session["id"]),
                        )
                        refreshed = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (old_session["id"],))
                        slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (refreshed["slot_id"],))
                        return {
                            "ok": True,
                            "status": "UPDATED_PLATE",
                            "session": self._serialize_session(refreshed),
                            "slot": self._serialize_slot(slot),
                            "fallback_used": bool(wants_ev and not int(refreshed["is_ev_slot"])),
                        }

                    # Vehicle type or EV preference changed: if car hasn't parked yet (or user switches vehicles),
                    # release old bay cleanly and allocate a matching bay for the new vehicle.
                    if int(old_session["sensor_occupied"]) == 1:
                        return {
                            "ok": False,
                            "status": "VEHICLE_STILL_IN_BAY",
                            "message": (
                                f"Vehicle {old_p} is currently detected inside Bay {old_session['slot_id']}. "
                                "Complete exit for that bay first before switching to a different vehicle type."
                            ),
                        }

                    self._execute(
                        conn,
                        "UPDATE parking_sessions SET status = 'CANCELLED', payment_status = 'CANCELLED', exit_time = ? WHERE id = ?",
                        (now, old_session["id"]),
                    )
                    self._execute(
                        conn,
                        """
                        UPDATE parking_slots
                        SET status = 'AVAILABLE', beacon_active = 0, ev_kwh_delivered = 0.0,
                            current_session_id = NULL, updated_at = ?
                        WHERE slot_id = ?
                        """,
                        (now, old_session["slot_id"]),
                    )

        return self.allocate_slot(
            plate_number=new_p,
            full_name=full_name,
            mobile=mobile,
            vehicle_type=vtype,
            wants_ev=wants_ev,
            autopay_enabled=autopay_enabled,
            allow_fallback=allow_fallback,
            defer_entry_close=defer_entry_close,
        )

    def get_driver_status(self, plate_number: str) -> dict[str, Any]:
        plate = plate_number.strip().upper().replace(" ", "")
        with self.transaction(immediate=False) as conn:
            driver = self._fetchone(conn, "SELECT * FROM drivers WHERE plate_number = ?", (plate,))
            active = self._fetchone(
                conn,
                """
                SELECT * FROM parking_sessions
                WHERE plate_number = ? AND status IN ('ACTIVE', 'EXIT_PENDING')
                ORDER BY id DESC LIMIT 1
                """,
                (plate,),
            )
            latest_paid = None
            if not active:
                latest_paid = self._fetchone(
                    conn,
                    """
                    SELECT * FROM parking_sessions
                    WHERE plate_number = ? AND status = 'PAID'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (plate,),
                )
            slot = None
            session = active or latest_paid
            if active:
                slot_row = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (active["slot_id"],))
                slot = self._serialize_slot(slot_row) if slot_row else None

            return {
                "driver": {
                    "id": driver["id"],
                    "full_name": driver["full_name"],
                    "mobile": driver["mobile"],
                    "plate_number": driver["plate_number"],
                    "vehicle_type": driver["vehicle_type"],
                    "is_ev": bool(int(driver["is_ev"])),
                    "autopay_enabled": bool(int(driver["autopay_enabled"])),
                } if driver else None,
                "active_session": self._serialize_session(active),
                "latest_paid_session": self._serialize_session(latest_paid),
                "slot": slot,
            }

    def _compute_bill_for_session(self, conn, session: dict[str, Any], exit_dt: datetime) -> dict[str, Any]:
        tariffs = self._fetchone(conn, "SELECT * FROM tariff_settings WHERE id = 1")
        slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (session["slot_id"],))
        entry_dt = _parse_dt(session["entry_time"]) or exit_dt
        elapsed_seconds = max(0.0, (exit_dt - entry_dt).total_seconds())
        duration_minutes = int(math.ceil(elapsed_seconds / 60.0)) if elapsed_seconds > 0 else 0

        is_peak = billing_engine.is_peak_hour_now(tariffs["peak_mode"], exit_dt)
        is_ev_slot = bool(int(session["is_ev_slot"]))
        energy_kwh = float(slot["ev_kwh_delivered"] or 0.0) if slot else float(session["ev_kwh"] or 0.0)
        if not is_ev_slot:
            energy_kwh = 0.0

        return billing_engine.calculate_bill(
            wheel_type=session["vehicle_type"],
            duration_minutes=duration_minutes,
            grace_minutes=int(tariffs["grace_period_minutes"]),
            rate_2w=float(tariffs["rate_2w_per_hour"]),
            rate_4w=float(tariffs["rate_4w_per_hour"]),
            peak_multiplier=float(tariffs["peak_multiplier"]),
            is_peak=is_peak,
            is_ev_slot=is_ev_slot,
            energy_kwh=energy_kwh,
            ev_rate=float(tariffs["ev_rate_per_kwh"]),
        )

    def get_exit_preview(self, plate_number: str | None = None, session_id: int | None = None) -> dict[str, Any]:
        with self.transaction(immediate=False) as conn:
            session = None
            if session_id:
                session = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (session_id,))
            elif plate_number:
                plate = plate_number.strip().upper().replace(" ", "")
                session = self._fetchone(
                    conn,
                    """
                    SELECT * FROM parking_sessions
                    WHERE plate_number = ? AND status IN ('ACTIVE', 'EXIT_PENDING')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (plate,),
                )
                if not session:
                    session = self._fetchone(
                        conn,
                        """
                        SELECT * FROM parking_sessions
                        WHERE plate_number = ? AND status = 'PAID'
                        ORDER BY id DESC LIMIT 1
                        """,
                        (plate,),
                    )

            if not session:
                return {"ok": False, "error": "No parking session found for this vehicle."}

            slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (session["slot_id"],))
            tariffs = self._fetchone(conn, "SELECT * FROM tariff_settings WHERE id = 1")
            gate = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")

            if session["status"] == "PAID":
                bill = {
                    "ok": True,
                    "duration_minutes": int(session["duration_minutes"]),
                    "grace_minutes": int(session["grace_minutes"]),
                    "billable_minutes": max(0, int(session["duration_minutes"]) - int(session["grace_minutes"])),
                    "hourly_rate": float(tariffs["rate_2w_per_hour"] if session["vehicle_type"] == "2W" else tariffs["rate_4w_per_hour"]),
                    "applied_multiplier": float(session["peak_multiplier"]),
                    "parking_fee": float(session["parking_fee"]),
                    "ev_kwh": float(session["ev_kwh"]),
                    "ev_rate": float(tariffs["ev_rate_per_kwh"]),
                    "ev_fee": float(session["ev_fee"]),
                    "total_amount": float(session["total_amount"]),
                    "engine": "settled",
                }
            else:
                bill = self._compute_bill_for_session(conn, session, _now_dt())

            return {
                "ok": True,
                "session": self._serialize_session(session),
                "slot": self._serialize_slot(slot) if slot else None,
                "bill": bill,
                "tariffs": {
                    "rate_2w_per_hour": round(float(tariffs["rate_2w_per_hour"]), 2),
                    "rate_4w_per_hour": round(float(tariffs["rate_4w_per_hour"]), 2),
                    "ev_rate_per_kwh": round(float(tariffs["ev_rate_per_kwh"]), 2),
                    "grace_period_minutes": int(tariffs["grace_period_minutes"]),
                    "peak_multiplier": round(float(tariffs["peak_multiplier"]), 2),
                    "peak_mode": tariffs["peak_mode"],
                    "is_peak_now": billing_engine.is_peak_hour_now(tariffs["peak_mode"]),
                },
                "gate": self._serialize_gate_state(gate),
            }

    def settle_session_payment(self, session_id: int, payment_method: str) -> dict[str, Any]:
        method = payment_method.upper()
        if method not in ("AUTOPAY", "UPI_QR", "CARD"):
            return {"ok": False, "error": "Unsupported payment method."}

        now_dt = _now_dt()
        now = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        with self.transaction(immediate=True) as conn:
            lock_suffix = " FOR UPDATE" if self.backend == "mysql" else ""
            session = self._fetchone(conn, f"SELECT * FROM parking_sessions WHERE id = ?{lock_suffix}", (session_id,))
            if not session:
                return {"ok": False, "error": "Session not found."}
            if session["status"] == "PAID":
                slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (session["slot_id"],))
                return {
                    "ok": True,
                    "already_paid": True,
                    "session": self._serialize_session(session),
                    "slot": self._serialize_slot(slot) if slot else None,
                }

            bill = self._compute_bill_for_session(conn, session, now_dt)

            self._execute(
                conn,
                """
                UPDATE parking_sessions
                SET exit_time = ?, duration_minutes = ?, grace_minutes = ?,
                    peak_multiplier = ?, parking_fee = ?, ev_kwh = ?,
                    ev_fee = ?, total_amount = ?, payment_method = ?,
                    payment_status = 'PAID', status = 'PAID'
                WHERE id = ?
                """,
                (
                    now,
                    bill["duration_minutes"],
                    bill["grace_minutes"],
                    bill["applied_multiplier"],
                    bill["parking_fee"],
                    bill["ev_kwh"],
                    bill["ev_fee"],
                    bill["total_amount"],
                    method,
                    session_id,
                ),
            )

            self._execute(
                conn,
                """
                UPDATE parking_slots
                SET status = 'AVAILABLE', sensor_occupied = 0, beacon_active = 0,
                    ev_kwh_delivered = 0.0, current_session_id = NULL, updated_at = ?
                WHERE slot_id = ? AND (current_session_id = ? OR current_session_id IS NULL)
                """,
                (now, session["slot_id"], session_id),
            )

            reason = (
                f"AutoPay cleared (₹{bill['total_amount']:.2f})"
                if method == "AUTOPAY"
                else f"{method.replace('_', ' ')} paid (₹{bill['total_amount']:.2f})"
            )
            self._execute(
                conn,
                """
                UPDATE system_state
                SET exit_gate_status = 'OPEN', last_gate_plate = ?, last_gate_reason = ?,
                    gate_opened_at = ?, updated_at = ?
                WHERE id = 1
                """,
                (session["plate_number"], reason, now, now),
            )

            updated_session = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (session_id,))
            updated_slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (session["slot_id"],))
            gate = self._fetchone(conn, "SELECT * FROM system_state WHERE id = 1")

            return {
                "ok": True,
                "session": self._serialize_session(updated_session),
                "slot": self._serialize_slot(updated_slot),
                "bill": bill,
                "gate": self._serialize_gate_state(gate),
            }

    def admin_toggle_slot_status(self, slot_id: str, new_status: str) -> dict[str, Any]:
        status = new_status.upper()
        if status not in ("AVAILABLE", "OCCUPIED"):
            return {"ok": False, "error": "Invalid slot status."}

        now = _now_str()
        with self.transaction(immediate=True) as conn:
            slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (slot_id,))
            if not slot:
                return {"ok": False, "error": "Slot not found."}

            if status == "AVAILABLE":
                if slot["current_session_id"]:
                    self._execute(
                        conn,
                        """
                        UPDATE parking_sessions
                        SET status = 'CANCELLED', payment_status = 'CANCELLED', exit_time = ?
                        WHERE id = ? AND status IN ('ACTIVE', 'EXIT_PENDING')
                        """,
                        (now, slot["current_session_id"]),
                    )
                self._execute(
                    conn,
                    """
                    UPDATE parking_slots
                    SET status = 'AVAILABLE', beacon_active = 0, ev_kwh_delivered = 0.0,
                        current_session_id = NULL, updated_at = ?
                    WHERE slot_id = ?
                    """,
                    (now, slot_id),
                )
            else:
                self._execute(
                    conn,
                    "UPDATE parking_slots SET status = 'OCCUPIED', beacon_active = 0, updated_at = ? WHERE slot_id = ?",
                    (now, slot_id),
                )

            updated = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (slot_id,))
            return {"ok": True, "slot": self._serialize_slot(updated)}

    def admin_toggle_sensor(self, slot_id: str, sensor_occupied: bool) -> dict[str, Any]:
        sensor_val = 1 if sensor_occupied else 0
        now_dt = _now_dt()
        now = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        event: dict[str, Any] = {"type": "SENSOR_UPDATED"}

        with self.transaction(immediate=True) as conn:
            lock_suffix = " FOR UPDATE" if self.backend == "mysql" else ""
            slot = self._fetchone(conn, f"SELECT * FROM parking_slots WHERE slot_id = ?{lock_suffix}", (slot_id,))
            if not slot:
                return {"ok": False, "error": "Slot not found."}

            prev_sensor = int(slot["sensor_occupied"])
            self._execute(
                conn,
                "UPDATE parking_slots SET sensor_occupied = ?, updated_at = ? WHERE slot_id = ?",
                (sensor_val, now, slot_id),
            )

            # Case 1: Car detected when slot is marked AVAILABLE -> Unauthorized parking alert
            if slot["status"] == "AVAILABLE" and sensor_val == 1:
                event = {
                    "type": "UNAUTHORIZED_ALERT",
                    "message": f"Unauthorized vehicle detected in available Bay {slot_id}!",
                }

            # Case 2: Car arrives into an allocated OCCUPIED slot
            elif slot["status"] == "OCCUPIED" and sensor_val == 1 and slot["current_session_id"]:
                self._execute(
                    conn,
                    "UPDATE parking_slots SET beacon_active = 0, updated_at = ? WHERE slot_id = ?",
                    (now, slot_id),
                )
                self._execute(
                    conn,
                    "UPDATE parking_sessions SET arrived_time = COALESCE(arrived_time, ?), departure_detected = 0 WHERE id = ?",
                    (now, slot["current_session_id"]),
                )
                event = {"type": "VEHICLE_PARKED", "message": f"Vehicle detected inside Bay {slot_id}."}

            # Case 3: Vehicle departure detected (sensor 1 -> 0) on an OCCUPIED slot with active session
            elif slot["status"] == "OCCUPIED" and prev_sensor == 1 and sensor_val == 0 and slot["current_session_id"]:
                session = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (slot["current_session_id"],))
                if session and session["status"] in ("ACTIVE", "EXIT_PENDING"):
                    if int(session["autopay_enabled"]) == 1:
                        # AutoPay enabled: compute bill, settle automatically, free slot, open Exit Gate
                        bill = self._compute_bill_for_session(conn, session, now_dt)
                        self._execute(
                            conn,
                            """
                            UPDATE parking_sessions
                            SET departure_detected = 1, exit_time = ?, duration_minutes = ?,
                                grace_minutes = ?, peak_multiplier = ?, parking_fee = ?,
                                ev_kwh = ?, ev_fee = ?, total_amount = ?,
                                payment_method = 'AUTOPAY', payment_status = 'PAID', status = 'PAID'
                            WHERE id = ?
                            """,
                            (
                                now,
                                bill["duration_minutes"],
                                bill["grace_minutes"],
                                bill["applied_multiplier"],
                                bill["parking_fee"],
                                bill["ev_kwh"],
                                bill["ev_fee"],
                                bill["total_amount"],
                                session["id"],
                            ),
                        )
                        self._execute(
                            conn,
                            """
                            UPDATE parking_slots
                            SET status = 'AVAILABLE', sensor_occupied = 0, beacon_active = 0,
                                ev_kwh_delivered = 0.0, current_session_id = NULL, updated_at = ?
                            WHERE slot_id = ?
                            """,
                            (now, slot_id),
                        )
                        self._execute(
                            conn,
                            """
                            UPDATE system_state
                            SET exit_gate_status = 'OPEN', last_gate_plate = ?,
                                last_gate_reason = ?, gate_opened_at = ?, updated_at = ?
                            WHERE id = 1
                            """,
                            (
                                session["plate_number"],
                                f"AutoPay cleared on departure (₹{bill['total_amount']:.2f})",
                                now,
                                now,
                            ),
                        )
                        event = {
                            "type": "AUTOPAY_GATE_OPENED",
                            "plate_number": session["plate_number"],
                            "total_amount": bill["total_amount"],
                            "message": (
                                f"Departure detected at Bay {slot_id}. AutoPay charged ₹{bill['total_amount']:.2f} "
                                f"for {session['plate_number']} and opened the Exit Gate."
                            ),
                        }
                    else:
                        # AutoPay disabled: hold Exit Gate closed & wait for Exit QR / Card payment
                        self._execute(
                            conn,
                            "UPDATE parking_sessions SET departure_detected = 1, status = 'EXIT_PENDING' WHERE id = ?",
                            (session["id"],),
                        )
                        self._execute(
                            conn,
                            """
                            UPDATE system_state
                            SET exit_gate_status = 'CLOSED', last_gate_plate = ?,
                                last_gate_reason = ?, updated_at = ?
                            WHERE id = 1
                            """,
                            (
                                session["plate_number"],
                                f"Awaiting Exit QR / Card payment for {session['plate_number']}",
                                now,
                            ),
                        )
                        event = {
                            "type": "EXIT_PAYMENT_REQUIRED",
                            "plate_number": session["plate_number"],
                            "message": (
                                f"Departure detected at Bay {slot_id}. AutoPay is off — "
                                f"Exit QR / Card payment required for {session['plate_number']}."
                            ),
                        }

            updated_slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (slot_id,))
            return {"ok": True, "slot": self._serialize_slot(updated_slot), "event": event}

    def _recalculate_active_session(self, conn, session_id: int) -> dict[str, Any] | None:
        session = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (session_id,))
        if not session or session["status"] not in ("ACTIVE", "EXIT_PENDING"):
            return None
        bill = self._compute_bill_for_session(conn, session, _now_dt())
        self._execute(
            conn,
            """
            UPDATE parking_sessions
            SET duration_minutes = ?, grace_minutes = ?, peak_multiplier = ?,
                parking_fee = ?, ev_kwh = ?, ev_fee = ?, total_amount = ?
            WHERE id = ?
            """,
            (
                bill["duration_minutes"],
                bill["grace_minutes"],
                bill["applied_multiplier"],
                bill["parking_fee"],
                bill["ev_kwh"],
                bill["ev_fee"],
                bill["total_amount"],
                session_id,
            ),
        )
        updated = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (session_id,))
        return self._serialize_session(updated)

    def admin_set_ev_kwh(self, slot_id: str, kwh: float) -> dict[str, Any]:
        if math.isnan(kwh) or math.isinf(kwh) or float(kwh) < 0:
            return {"ok": False, "error": "Please enter a valid non-negative kWh value."}
        clean_kwh = round(float(kwh), 2)
        now = _now_str()
        with self.transaction(immediate=True) as conn:
            slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (slot_id,))
            if not slot:
                return {"ok": False, "error": "Slot not found."}
            if int(slot["is_ev_charger"]) == 0:
                return {"ok": False, "error": f"Bay {slot_id} is not an EV charging slot."}

            tariffs = self._fetchone(conn, "SELECT ev_rate_per_kwh FROM tariff_settings WHERE id = 1")
            ev_rate = float(tariffs["ev_rate_per_kwh"]) if tariffs else 12.0
            charging_fee = round(clean_kwh * ev_rate, 2)

            self._execute(
                conn,
                "UPDATE parking_slots SET ev_kwh_delivered = ?, updated_at = ? WHERE slot_id = ?",
                (clean_kwh, now, slot_id),
            )
            updated_session = None
            if slot["current_session_id"]:
                updated_session = self._recalculate_active_session(conn, slot["current_session_id"])

            updated = self._fetchone(
                conn,
                """
                SELECT s.*,
                       ps.plate_number AS session_plate,
                       ps.driver_name AS session_driver_name,
                       ps.vehicle_type AS session_vehicle_type,
                       ps.autopay_enabled AS session_autopay,
                       ps.entry_time AS session_entry_time,
                       ps.status AS session_status,
                       ps.total_amount AS session_total_amount
                FROM parking_slots s
                LEFT JOIN parking_sessions ps ON s.current_session_id = ps.id
                WHERE s.slot_id = ?
                """,
                (slot_id,),
            )
            updated["charging_fee"] = charging_fee
            return {
                "ok": True,
                "slot": self._serialize_slot(updated),
                "energy_kwh": clean_kwh,
                "charging_fee": charging_fee,
                "session": updated_session,
            }

    def admin_adjust_duration(self, slot_id: str, add_minutes: int) -> dict[str, Any]:
        with self.transaction(immediate=True) as conn:
            slot = self._fetchone(conn, "SELECT * FROM parking_slots WHERE slot_id = ?", (slot_id,))
            if not slot or not slot["current_session_id"]:
                return {"ok": False, "error": "No active session in this slot."}
            session = self._fetchone(conn, "SELECT * FROM parking_sessions WHERE id = ?", (slot["current_session_id"],))
            entry_dt = _parse_dt(session["entry_time"]) or _now_dt()
            new_entry = (entry_dt - timedelta(minutes=int(add_minutes))).strftime("%Y-%m-%d %H:%M:%S")
            self._execute(
                conn,
                "UPDATE parking_sessions SET entry_time = ? WHERE id = ?",
                (new_entry, session["id"]),
            )
            updated_session = self._recalculate_active_session(conn, session["id"])
            return {"ok": True, "entry_time": new_entry, "session": updated_session}

    def get_recent_sessions(self, limit: int = 15) -> list[dict[str, Any]]:
        with self.transaction(immediate=False) as conn:
            rows = self._fetchall(
                conn,
                "SELECT * FROM parking_sessions ORDER BY id DESC LIMIT ?",
                (int(limit),),
            )
            return [self._serialize_session(r) for r in rows]
