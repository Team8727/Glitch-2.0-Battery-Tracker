import os
import tempfile
import unittest

import battery_tracker as bt


class BatteryTrackerTest(unittest.TestCase):
    def setUp(self):
        self.store = {"batteries": {}, "events": []}
        self.store["batteries"]["BMS-01"] = {
            "label": "BMS-01", "purchased": "2026-02-01", "retired": False,
            "created_at": bt.now_iso(), "notes": "",
        }
        bt.add_event(self.store, "BMS-01", "added", purchased="2026-02-01")

    def test_state_transitions(self):
        self.assertEqual(bt.current_state(self.store, "BMS-01"), "needs-charge")
        bt.add_event(self.store, "BMS-01", "charge", charger="C1")
        self.assertEqual(bt.current_state(self.store, "BMS-01"), "charged")
        bt.add_event(self.store, "BMS-01", "checkout", match="2027ncash Q1")
        self.assertEqual(bt.current_state(self.store, "BMS-01"), "in-use")
        bt.add_event(self.store, "BMS-01", "checkin", match="2027ncash Q1", min_loaded_v=11.2)
        self.assertEqual(bt.current_state(self.store, "BMS-01"), "needs-charge")

    def test_healthy_battery_scores_high(self):
        bt.add_event(self.store, "BMS-01", "ir_test", ir_mohm=17.0)
        bt.add_event(self.store, "BMS-01", "checkin", match="2027ncash Q1", min_loaded_v=11.8)
        score, penalties = bt.health_score(self.store, "BMS-01")
        self.assertGreaterEqual(score, 90.0)
        self.assertEqual(penalties, [])

    def test_rising_ir_lowers_score_and_retires(self):
        bt.add_event(self.store, "BMS-01", "ir_test", ir_mohm=15.0)
        bt.add_event(self.store, "BMS-01", "ir_test", ir_mohm=45.0)  # 3x baseline
        score, _ = bt.health_score(self.store, "BMS-01")
        self.assertLess(score, 70.0)
        reasons = bt.retirement_reasons(self.store, "BMS-01")
        self.assertTrue(any("2.5x" in r for r in reasons), reasons)

    def test_repeated_low_loaded_voltage_retires(self):
        bt.add_event(self.store, "BMS-01", "ir_test", ir_mohm=18.0)
        bt.add_event(self.store, "BMS-01", "checkin", match="2027ncash Q1", min_loaded_v=9.2)
        bt.add_event(self.store, "BMS-01", "checkin", match="2027ncash Q2", min_loaded_v=9.4)
        reasons = bt.retirement_reasons(self.store, "BMS-01")
        self.assertTrue(any("9.5" in r for r in reasons), reasons)

    def test_missing_ir_penalized_and_due(self):
        score, penalties = bt.health_score(self.store, "BMS-01")
        self.assertEqual(score, 85.0)
        self.assertTrue(bt.ir_test_due(self.store, "BMS-01"))
        bt.add_event(self.store, "BMS-01", "ir_test", ir_mohm=18.0)
        self.assertFalse(bt.ir_test_due(self.store, "BMS-01"))

    def test_match_lookup_for_log_correlation(self):
        bt.add_event(self.store, "BMS-01", "checkin", match="2027ncash Q14", min_loaded_v=10.9)
        self.assertEqual(bt.match_battery(self.store, "2027ncash Q14"), "BMS-01")
        self.assertIsNone(bt.match_battery(self.store, "2027ncash Q15"))

    def test_store_roundtrip(self):
        bt.add_event(self.store, "BMS-01", "charge", charger="C2")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "batteries.json")
            bt.save_store(path, self.store)
            loaded = bt.load_store(path)
        self.assertEqual(bt.current_state(loaded, "BMS-01"), "charged")


if __name__ == "__main__":
    unittest.main()
