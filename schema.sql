-- Smart Vehicle Parking Management System - MySQL Schema & Seed Data
-- Compatible with MySQL 8.0+ (also mirrored automatically in SQLite fallback)

CREATE DATABASE IF NOT EXISTS smart_parking
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE smart_parking;

-- 1. Drivers table (stores onboarding profile & preferences)
CREATE TABLE IF NOT EXISTS drivers (
    id INT AUTO_INCREMENT PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    mobile VARCHAR(24) NOT NULL,
    plate_number VARCHAR(32) NOT NULL UNIQUE,
    vehicle_type ENUM('2W', '4W') NOT NULL DEFAULT '4W',
    is_ev TINYINT(1) NOT NULL DEFAULT 0,
    autopay_enabled TINYINT(1) NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- 2. Ground-floor 10-slot layout table
CREATE TABLE IF NOT EXISTS parking_slots (
    slot_id VARCHAR(8) PRIMARY KEY,
    lane ENUM('A', 'B') NOT NULL,
    wheel_type ENUM('2W', '4W') NOT NULL,
    is_ev_charger TINYINT(1) NOT NULL DEFAULT 0,
    distance_rank INT NOT NULL,
    status ENUM('AVAILABLE', 'OCCUPIED') NOT NULL DEFAULT 'AVAILABLE',
    sensor_occupied TINYINT(1) NOT NULL DEFAULT 0,
    beacon_active TINYINT(1) NOT NULL DEFAULT 0,
    ev_kwh_delivered DECIMAL(8, 2) NOT NULL DEFAULT 0.00,
    current_session_id INT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_slot_match (wheel_type, is_ev_charger, status, distance_rank)
) ENGINE=InnoDB;

-- 3. Parking sessions & itemized billing ledger
CREATE TABLE IF NOT EXISTS parking_sessions (
    id INT AUTO_INCREMENT PRIMARY KEY,
    driver_id INT NULL,
    plate_number VARCHAR(32) NOT NULL,
    driver_name VARCHAR(120) NOT NULL,
    mobile VARCHAR(24) NOT NULL,
    vehicle_type ENUM('2W', '4W') NOT NULL,
    wants_ev TINYINT(1) NOT NULL DEFAULT 0,
    autopay_enabled TINYINT(1) NOT NULL DEFAULT 0,
    slot_id VARCHAR(8) NOT NULL,
    is_ev_slot TINYINT(1) NOT NULL DEFAULT 0,
    entry_time DATETIME NOT NULL,
    arrived_time DATETIME NULL,
    departure_detected TINYINT(1) NOT NULL DEFAULT 0,
    exit_time DATETIME NULL,
    duration_minutes INT NOT NULL DEFAULT 0,
    grace_minutes INT NOT NULL DEFAULT 15,
    peak_multiplier DECIMAL(4, 2) NOT NULL DEFAULT 1.00,
    parking_fee DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    ev_kwh DECIMAL(8, 2) NOT NULL DEFAULT 0.00,
    ev_fee DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    total_amount DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    payment_method ENUM('NONE', 'AUTOPAY', 'UPI_QR', 'CARD') NOT NULL DEFAULT 'NONE',
    payment_status ENUM('PENDING', 'PAID', 'CANCELLED') NOT NULL DEFAULT 'PENDING',
    status ENUM('ACTIVE', 'EXIT_PENDING', 'PAID', 'CANCELLED') NOT NULL DEFAULT 'ACTIVE',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_session_driver FOREIGN KEY (driver_id) REFERENCES drivers(id) ON DELETE SET NULL,
    CONSTRAINT fk_session_slot FOREIGN KEY (slot_id) REFERENCES parking_slots(slot_id),
    INDEX idx_active_plate (plate_number, status),
    INDEX idx_session_slot (slot_id, status)
) ENGINE=InnoDB;

-- 4. Live tariff configuration (single active row id = 1)
CREATE TABLE IF NOT EXISTS tariff_settings (
    id INT PRIMARY KEY,
    rate_2w_per_hour DECIMAL(8, 2) NOT NULL DEFAULT 20.00,
    rate_4w_per_hour DECIMAL(8, 2) NOT NULL DEFAULT 40.00,
    ev_rate_per_kwh DECIMAL(8, 2) NOT NULL DEFAULT 12.00,
    grace_period_minutes INT NOT NULL DEFAULT 15,
    peak_multiplier DECIMAL(4, 2) NOT NULL DEFAULT 1.25,
    peak_mode ENUM('AUTO', 'ON', 'OFF') NOT NULL DEFAULT 'AUTO',
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- 5. Simulated entry/exit gate & system state
CREATE TABLE IF NOT EXISTS system_state (
    id INT PRIMARY KEY,
    entry_gate_status ENUM('CLOSED', 'OPEN') NOT NULL DEFAULT 'CLOSED',
    entry_gate_closed_verified TINYINT(1) NOT NULL DEFAULT 1,
    entry_gate_fault TINYINT(1) NOT NULL DEFAULT 0,
    last_entry_plate VARCHAR(32) NULL,
    last_entry_reason VARCHAR(255) NULL,
    entry_gate_opened_at DATETIME NULL,
    entry_gate_closed_at DATETIME NULL,
    exit_gate_status ENUM('CLOSED', 'OPEN') NOT NULL DEFAULT 'CLOSED',
    last_gate_plate VARCHAR(32) NULL,
    last_gate_reason VARCHAR(255) NULL,
    gate_opened_at DATETIME NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- Seed 10 Ground-Floor Parking Slots (Lane A & Lane B)
INSERT INTO parking_slots (slot_id, lane, wheel_type, is_ev_charger, distance_rank, status, sensor_occupied, beacon_active, ev_kwh_delivered)
VALUES
    ('1A', 'A', '2W', 0, 1, 'AVAILABLE', 0, 0, 0.00),
    ('2A', 'A', '2W', 0, 2, 'AVAILABLE', 0, 0, 0.00),
    ('3A', 'A', '2W', 1, 3, 'AVAILABLE', 0, 0, 0.00),
    ('4A', 'A', '4W', 0, 4, 'AVAILABLE', 0, 0, 0.00),
    ('5A', 'A', '4W', 0, 5, 'AVAILABLE', 0, 0, 0.00),
    ('1B', 'B', '4W', 0, 1, 'AVAILABLE', 0, 0, 0.00),
    ('2B', 'B', '4W', 1, 2, 'AVAILABLE', 0, 0, 0.00),
    ('3B', 'B', '4W', 1, 3, 'AVAILABLE', 0, 0, 0.00),
    ('4B', 'B', '2W', 0, 4, 'AVAILABLE', 0, 0, 0.00),
    ('5B', 'B', '2W', 1, 5, 'AVAILABLE', 0, 0, 0.00)
ON DUPLICATE KEY UPDATE
    lane = VALUES(lane),
    wheel_type = VALUES(wheel_type),
    is_ev_charger = VALUES(is_ev_charger),
    distance_rank = VALUES(distance_rank);

-- Seed Default Tariff Settings
INSERT INTO tariff_settings (id, rate_2w_per_hour, rate_4w_per_hour, ev_rate_per_kwh, grace_period_minutes, peak_multiplier, peak_mode)
VALUES (1, 20.00, 40.00, 12.00, 15, 1.25, 'AUTO')
ON DUPLICATE KEY UPDATE id = id;

-- Seed Initial Gate State
INSERT INTO system_state (
    id, entry_gate_status, entry_gate_closed_verified, entry_gate_fault, last_entry_plate, last_entry_reason,
    exit_gate_status, last_gate_plate, last_gate_reason
)
VALUES (1, 'CLOSED', 1, 0, NULL, 'Entry gate ready', 'CLOSED', NULL, 'Gate ready')
ON DUPLICATE KEY UPDATE id = id;
