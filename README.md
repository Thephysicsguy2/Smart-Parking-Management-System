# ParkLine — Smart Vehicle Parking Management System

A ground-floor (10-bay) smart vehicle parking web application built with **Flask**, **MySQL** (with an automatic **SQLite** fallback for zero-config Render deployment), **HTML/CSS/JS**, and an optional **C++17** billing & slot-selection helper module.

## Ground-Floor 10-Slot Layout

| Lane | Bay | Type | EV Charger | Distance Rank |
| :--- | :--- | :--- | :--- | :--- |
| Left (`A`) | `1A` | 2W | No | 1 (Nearest) |
| Left (`A`) | `2A` | 2W | No | 2 |
| Left (`A`) | `3A` | 2W | Yes | 3 |
| Left (`A`) | `4A` | 4W | No | 4 |
| Left (`A`) | `5A` | 4W | No | 5 |
| Right (`B`) | `1B` | 4W | No | 1 (Nearest) |
| Right (`B`) | `2B` | 4W | Yes | 2 |
| Right (`B`) | `3B` | 4W | Yes | 3 |
| Right (`B`) | `4B` | 2W | No | 4 |
| Right (`B`) | `5B` | 2W | Yes | 5 |

## Pages

1. **`/` — Entry QR Onboarding**: Captures Full Name, Mobile Number, Number Plate, Vehicle Type (`2W` / `4W`), EV toggle, `Remember Me` (saves locally in `localStorage` so repeat visits skip directly to `/dashboard`), and `Enable AutoPay`.
2. **`/dashboard` — Slot Allocation & Map**: Displays driver details with an inline plate/vehicle switcher, assigns the nearest matching slot via ACID database transactions, highlights the path from Entry QR to the allotted bay on the ground-floor map, and lights a blinking beacon on the bay.
3. **`/exit` — Hybrid Exit & Payment**: Computes itemized billing (2W/4W hourly rate, grace period deduction, peak-hour multiplier, and EV `kWh` charges only on EV bays). AutoPay-enabled vehicles clear automatically and raise the Exit Gate when the bay's virtual motion sensor detects departure; otherwise, drivers settle via dynamic UPI QR or Card before the gate opens.
4. **`/admin` — Admin & Hardware Simulator** (Passcode: `5252`): Toggle bay availability (`AVAILABLE` / `OCCUPIED`), toggle virtual motion sensors (`0` / `1`) to demo unauthorized parking alerts or departure triggers, adjust EV `kWh` delivered, simulate stay duration, and edit live tariffs.

## Local Setup

```bash
pip install -r requirements.txt
# Optional: compile the compact C++17 helper (Python fallback is automatic if omitted)
g++ -std=c++17 -O2 cpp/parking_engine.cpp -o cpp/parking_engine.exe
python app.py
```

Open `http://127.0.0.1:5000`.

## MySQL & Render Deployment

- **MySQL**: Run `schema.sql` against your MySQL 8 server and set `MYSQL_URL` (or `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DATABASE`).
- **SQLite Fallback**: If no MySQL connection is configured or reachable, the app automatically initializes `parking.db` in SQLite WAL mode with `BEGIN IMMEDIATE` ACID transactions.
- **Render**: Connect your GitHub repo on Render as a Python Web Service; `requirements.txt` and `Procfile` (`web: gunicorn app:app ...`) are ready out of the box.
