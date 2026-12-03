import os
import tempfile
import unittest
from pathlib import Path

import billing_engine
from app import create_app


class ParkingSystemTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp_dir.name) / "test_parking.db")
        self.app = create_app(sqlite_path=self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _login_admin(self, passcode="5252"):
        return self.client.post("/api/admin/login", json={"passcode": passcode})

    def test_nearest_slot_allocation_and_layout(self):
        # First 2W non-EV gets 1A (rank 1)
        r1 = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Riya Patel",
                "mobile": "9876543210",
                "plate_number": "MH12AA1111",
                "vehicle_type": "2W",
                "is_ev": False,
                "autopay_enabled": True,
            },
        ).get_json()
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["slot"]["slot_id"], "1A")
        self.assertTrue(r1["slot"]["beacon_active"])

        # Second 2W non-EV gets 2A (rank 2)
        r2 = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Kabir Verma",
                "mobile": "9876543211",
                "plate_number": "MH12BB2222",
                "vehicle_type": "2W",
                "is_ev": False,
                "autopay_enabled": False,
            },
        ).get_json()
        self.assertEqual(r2["slot"]["slot_id"], "2A")

        # First 4W EV gets 2B (rank 2, since 1B is non-EV)
        r3 = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Ananya Rao",
                "mobile": "9876543212",
                "plate_number": "KA05EV0001",
                "vehicle_type": "4W",
                "is_ev": True,
                "autopay_enabled": True,
            },
        ).get_json()
        self.assertEqual(r3["slot"]["slot_id"], "2B")

    def test_ev_fallback_offer_and_zero_ev_fee(self):
        # Occupy both 4W EV bays: 2B and 3B
        self.client.post(
            "/api/allocate",
            json={
                "full_name": "EV One",
                "mobile": "9000000001",
                "plate_number": "KA01EV0001",
                "vehicle_type": "4W",
                "is_ev": True,
                "autopay_enabled": False,
            },
        )
        self.client.post(
            "/api/allocate",
            json={
                "full_name": "EV Two",
                "mobile": "9000000002",
                "plate_number": "KA01EV0002",
                "vehicle_type": "4W",
                "is_ev": True,
                "autopay_enabled": False,
            },
        )

        # Third 4W EV should receive EV_FALLBACK_OFFER for 1B (rank 1)
        offer = self.client.post(
            "/api/allocate",
            json={
                "full_name": "EV Three",
                "mobile": "9000000003",
                "plate_number": "KA01EV0003",
                "vehicle_type": "4W",
                "is_ev": True,
                "autopay_enabled": False,
                "allow_fallback": False,
            },
        ).get_json()
        self.assertEqual(offer["status"], "EV_FALLBACK_OFFER")
        self.assertEqual(offer["candidate_slot_id"], "1B")

        # Accepting fallback allocates 1B with is_ev_slot = False
        accepted = self.client.post(
            "/api/allocate",
            json={
                "full_name": "EV Three",
                "mobile": "9000000003",
                "plate_number": "KA01EV0003",
                "vehicle_type": "4W",
                "is_ev": True,
                "autopay_enabled": False,
                "allow_fallback": True,
            },
        ).get_json()
        self.assertEqual(accepted["status"], "ALLOCATED")
        self.assertEqual(accepted["slot"]["slot_id"], "1B")
        self.assertFalse(accepted["session"]["is_ev_slot"])

        # Preview bill ensures ev_fee is 0.0
        preview = self.client.get("/api/exit-preview?plate=KA01EV0003").get_json()
        self.assertEqual(preview["bill"]["ev_fee"], 0.0)

    def test_full_lot_polite_apology(self):
        for idx in range(5):
            res = self.client.post(
                "/api/allocate",
                json={
                    "full_name": f"Car {idx}",
                    "mobile": f"911111111{idx}",
                    "plate_number": f"DL01C000{idx}",
                    "vehicle_type": "4W",
                    "is_ev": False,
                    "autopay_enabled": False,
                },
            ).get_json()
            self.assertTrue(res["ok"])

        full = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Car Six",
                "mobile": "9111111119",
                "plate_number": "DL01C0009",
                "vehicle_type": "4W",
                "is_ev": False,
                "autopay_enabled": False,
            },
        ).get_json()
        self.assertFalse(full["ok"])
        self.assertEqual(full["status"], "FULL")
        self.assertIn("sorry", full["message"].lower())

    def test_autopay_sensor_departure_opens_gate_and_bills_ev(self):
        # Onboard EV 4W with AutoPay enabled -> gets 2B
        alloc = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Meera Nair",
                "mobile": "9888877777",
                "plate_number": "KL07EV9999",
                "vehicle_type": "4W",
                "is_ev": True,
                "autopay_enabled": True,
            },
        ).get_json()
        self.assertEqual(alloc["slot"]["slot_id"], "2B")

        # Admin logs in, sets Peak ON, +45 mins stay, 5.0 kWh EV, sensor=1 then sensor=0
        self.assertEqual(self._login_admin("5252").status_code, 200)
        self.client.post(
            "/api/admin/tariffs",
            json={
                "rate_2w_per_hour": 20.0,
                "rate_4w_per_hour": 40.0,
                "ev_rate_per_kwh": 12.0,
                "grace_period_minutes": 15,
                "peak_multiplier": 1.5,
                "peak_mode": "ON",
            },
        )
        self.client.post("/api/admin/slot/2B/add-time", json={"minutes": 45})
        self.client.post("/api/admin/slot/2B/ev-kwh", json={"kwh": 5.0})

        # Car arrives (sensor = 1)
        arr = self.client.post("/api/admin/slot/2B/sensor", json={"sensor_occupied": 1}).get_json()
        self.assertEqual(arr["event"]["type"], "VEHICLE_PARKED")

        # Car departs (sensor = 0) -> AutoPay triggers automatically & opens Exit Gate
        dep = self.client.post("/api/admin/slot/2B/sensor", json={"sensor_occupied": 0}).get_json()
        self.assertEqual(dep["event"]["type"], "AUTOPAY_GATE_OPENED")
        self.assertEqual(dep["gate"]["exit_gate_status"], "OPEN")
        self.assertEqual(dep["slot"]["status"], "AVAILABLE")

        # Verify bill: (45 - 15) / 60 * 40 * 1.5 = 30.00 + (5.0 * 12.0) = 90.00
        preview = self.client.get("/api/exit-preview?plate=KL07EV9999").get_json()
        self.assertEqual(preview["session"]["status"], "PAID")
        self.assertEqual(preview["session"]["payment_method"], "AUTOPAY")
        self.assertAlmostEqual(preview["bill"]["parking_fee"], 30.0, places=2)
        self.assertAlmostEqual(preview["bill"]["ev_fee"], 60.0, places=2)
        self.assertAlmostEqual(preview["bill"]["total_amount"], 90.0, places=2)

    def test_manual_exit_qr_payment_flow(self):
        alloc = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Vikram Das",
                "mobile": "9777766666",
                "plate_number": "TN09XY1234",
                "vehicle_type": "2W",
                "is_ev": False,
                "autopay_enabled": False,
            },
        ).get_json()
        session_id = alloc["session"]["id"]

        self._login_admin("5252")
        self.client.post("/api/admin/slot/1A/sensor", json={"sensor_occupied": 1})
        dep = self.client.post("/api/admin/slot/1A/sensor", json={"sensor_occupied": 0}).get_json()
        self.assertEqual(dep["event"]["type"], "EXIT_PAYMENT_REQUIRED")
        self.assertEqual(dep["gate"]["exit_gate_status"], "CLOSED")

        paid = self.client.post(
            "/api/exit/pay",
            json={"session_id": session_id, "payment_method": "UPI_QR"},
        ).get_json()
        self.assertTrue(paid["ok"])
        self.assertEqual(paid["gate"]["exit_gate_status"], "OPEN")
        self.assertEqual(paid["slot"]["status"], "AVAILABLE")

    def test_admin_auth_lock_and_unauthorized_alert(self):
        # Locked by default
        self.assertEqual(self.client.get("/api/admin/state").status_code, 401)
        # Wrong passcode fails
        self.assertEqual(self._login_admin("0000").status_code, 403)
        # Correct passcode 5252 succeeds
        self.assertEqual(self._login_admin("5252").status_code, 200)

        # Trigger sensor=1 on available slot 4A -> unauthorized alert
        res = self.client.post("/api/admin/slot/4A/sensor", json={"sensor_occupied": 1}).get_json()
        self.assertEqual(res["event"]["type"], "UNAUTHORIZED_ALERT")
        self.assertTrue(res["slot"]["unauthorized_alert"])

        # Lock button revokes access
        self.client.post("/api/admin/logout")
        self.assertEqual(self.client.get("/api/admin/state").status_code, 401)

    def test_switch_plate_and_cpp_python_parity(self):
        # Allocate 2W on 1A
        self.client.post(
            "/api/allocate",
            json={
                "full_name": "Dev",
                "mobile": "9555544444",
                "plate_number": "GJ01AA0001",
                "vehicle_type": "2W",
                "is_ev": False,
                "autopay_enabled": False,
            },
        )
        # Switch to 4W -> releases 1A and allocates 1B
        sw = self.client.post(
            "/api/switch-vehicle",
            json={
                "old_plate": "GJ01AA0001",
                "full_name": "Dev",
                "mobile": "9555544444",
                "plate_number": "GJ01BB0002",
                "vehicle_type": "4W",
                "is_ev": False,
                "autopay_enabled": True,
            },
        ).get_json()
        self.assertTrue(sw["ok"])
        self.assertEqual(sw["slot"]["slot_id"], "1B")
        slot_1a = next(s for s in sw["slots"] if s["slot_id"] == "1A")
        self.assertEqual(slot_1a["status"], "AVAILABLE")

        # Verify Python fallback vs C++ engine parity (if binary exists)
        cpp_bill = billing_engine.calculate_bill("4W", 75, 15, 20.0, 40.0, 1.25, True, True, 4.5, 12.0)
        os.environ["DISABLE_CPP_ENGINE"] = "1"
        try:
            py_bill = billing_engine.calculate_bill("4W", 75, 15, 20.0, 40.0, 1.25, True, True, 4.5, 12.0)
        finally:
            os.environ.pop("DISABLE_CPP_ENGINE", None)

        self.assertEqual(cpp_bill["parking_fee"], py_bill["parking_fee"])
        self.assertEqual(cpp_bill["ev_fee"], py_bill["ev_fee"])
        self.assertEqual(cpp_bill["total_amount"], py_bill["total_amount"])

    def test_entry_gate_open_and_post_entry_closure_check(self):
        # 1. Immediate cycle: opens and verifies CLOSED after check-in
        res = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Sara Ali",
                "mobile": "9811122233",
                "plate_number": "MH01EG1001",
                "vehicle_type": "4W",
                "is_ev": False,
                "autopay_enabled": True,
            },
        ).get_json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["entry_gate_cycle"]["sequence"], ["OPEN", "CLOSED"])
        self.assertEqual(res["gate"]["entry_gate_status"], "CLOSED")
        self.assertTrue(res["gate"]["entry_gate_closed_verified"])
        self.assertFalse(res["gate"]["entry_gate_warning"])

        # 2. Deferred UI cycle: opens first, then verify-close closes & verifies
        res2 = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Rohan Bose",
                "mobile": "9811122244",
                "plate_number": "MH01EG1002",
                "vehicle_type": "2W",
                "is_ev": False,
                "autopay_enabled": False,
                "defer_entry_close": True,
            },
        ).get_json()
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["gate"]["entry_gate_status"], "OPEN")
        self.assertFalse(res2["gate"]["entry_gate_closed_verified"])

        verify = self.client.post(
            "/api/entry-gate/verify-close",
            json={"plate_number": "MH01EG1002"},
        )
        self.assertEqual(verify.status_code, 200)
        verify_json = verify.get_json()
        self.assertTrue(verify_json["gate_closed"])
        self.assertEqual(verify_json["gate"]["entry_gate_status"], "CLOSED")
        self.assertTrue(verify_json["gate"]["entry_gate_closed_verified"])

        # 3. Simulated gate fault in Admin triggers warning & manual check/reset clears it
        self._login_admin("5252")
        fault_res = self.client.post("/api/admin/entry-gate/fault", json={"fault": True}).get_json()
        self.assertTrue(fault_res["gate"]["entry_gate_warning"])

        failed_verify = self.client.post("/api/entry-gate/verify-close", json={"plate_number": "MH01EG1002"})
        self.assertEqual(failed_verify.status_code, 409)
        self.assertFalse(failed_verify.get_json()["gate_closed"])

        cleared = self.client.post("/api/admin/entry-gate/check", json={"force_reset": True}).get_json()
        self.assertTrue(cleared["gate_closed"])
        self.assertFalse(cleared["gate"]["entry_gate_warning"])

    def test_user_pages_hide_admin_and_entry_qr_card(self):
        for route in ("/", "/dashboard", "/exit"):
            html = self.client.get(route).get_data(as_text=True)
            self.assertNotIn("/admin", html, msg=f"Admin route exposed on {route}")
            self.assertNotIn("01</span> Entry QR", html, msg=f"Old Step 01 label still on {route}")
            self.assertIn("Onboarding", html, msg=f"Onboarding label missing on {route}")

        home_html = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("Entry Gate QR", home_html)
        self.assertNotIn("Scan at Barrier", home_html)

        # Direct /admin route still exists and renders the passcode gate
        admin_html = self.client.get("/admin").get_data(as_text=True)
        self.assertIn("Passcode Required", admin_html)

    def test_admin_ev_kwh_update_recalculates_active_session(self):
        # Allocate 4W EV -> 2B
        alloc = self.client.post(
            "/api/allocate",
            json={
                "full_name": "Neha Kapoor",
                "mobile": "9899900011",
                "plate_number": "MH14EV2026",
                "vehicle_type": "4W",
                "is_ev": True,
                "autopay_enabled": False,
            },
        ).get_json()
        self.assertEqual(alloc["slot"]["slot_id"], "2B")

        self._login_admin("5252")

        # Update kWh with decimals: 1.5 -> charging_fee = 1.5 * 12 = 18.0
        r1 = self.client.post("/api/admin/slot/2B/ev-kwh", json={"kwh": 1.5})
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertAlmostEqual(d1["energy_kwh"], 1.5, places=2)
        self.assertAlmostEqual(d1["charging_fee"], 18.0, places=2)
        self.assertAlmostEqual(d1["slot"]["ev_kwh_delivered"], 1.5, places=2)
        self.assertAlmostEqual(d1["session"]["ev_fee"], 18.0, places=2)
        self.assertAlmostEqual(d1["session"]["total_amount"], 18.0, places=2)

        # Update to 12.5 kWh and change global ev_rate_per_kwh to 15.0 -> 187.50
        r2 = self.client.post("/api/admin/slot/2B/ev-kwh", json={"kwh": 12.5}).get_json()
        self.assertAlmostEqual(r2["charging_fee"], 150.0, places=2)

        self.client.post("/api/admin/tariffs", json={"ev_rate_per_kwh": 15.0})
        state = self.client.get("/api/admin/state").get_json()
        slot_2b = next(s for s in state["slots"] if s["slot_id"] == "2B")
        self.assertAlmostEqual(slot_2b["charging_fee"], 187.5, places=2)
        sess = next(s for s in state["recent_sessions"] if s["plate_number"] == "MH14EV2026")
        self.assertAlmostEqual(sess["ev_fee"], 187.5, places=2)

        # Resetting to 0 works cleanly
        r0 = self.client.post("/api/admin/slot/2B/ev-kwh", json={"kwh": 0}).get_json()
        self.assertAlmostEqual(r0["charging_fee"], 0.0, places=2)

        # Negative kWh or non-EV slot rejected cleanly with 400
        self.assertEqual(self.client.post("/api/admin/slot/2B/ev-kwh", json={"kwh": -2}).status_code, 400)
        self.assertEqual(self.client.post("/api/admin/slot/1A/ev-kwh", json={"kwh": 3.0}).status_code, 400)

    def test_royal_blue_light_cream_theme_assets(self):
        with self.client.get("/static/css/styles.css") as resp:
            css = resp.get_data(as_text=True)
        self.assertIn("#F8F3F0", css)
        self.assertIn("#014BAA", css)
        self.assertIn("#0A192F", css)


if __name__ == "__main__":
    unittest.main()
