"""Mobile API authorization and equipment freshness tests with controlled clocks."""
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import mobile_api as api


def stamp(age):
    return datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat()


class MobileApiTest(unittest.TestCase):
    def setUp(self):
        self.gateway = api.Gateway.__new__(api.Gateway)
        self.gateway.env = {"SIM_ADMIN_PASS": "local-fixture"}
        self.gateway.mode = "simulation"

    def test_incident_uses_routing_for_visibility_and_acknowledgement(self):
        opened, refreshed = stamp(15), stamp(2)
        alarm = "power:ac1_failed"
        events = [{"node": "power", "rule": "ac1_failed", "_time": opened,
                   "_field": field, "_value": value}
                  for field, value in (("active", 1), ("message", "AC1 failed"))]
        current = [{"node": "power", "rule": alarm, "_time": refreshed,
                    "_field": "active", "_value": 1}]
        with patch.object(self.gateway, "rows", side_effect=lambda name, *a, **k:
                          events if name == "events" else current if name == "active_alert" else []):
            self.assertTrue(self.gateway.incidents("HVAC")[0]["can_ack"])
            self.assertEqual(self.gateway.incidents("SECURITY"), [])
            self.assertFalse(self.gateway.incidents("MANAGER")[0]["can_ack"])
            with self.assertRaises(api.ApiError) as exc:
                self.gateway.acknowledge(self.gateway.incidents("MANAGER")[0], "manager")
            self.assertEqual(exc.exception.status, 403)

    def test_repeated_door_openings_keep_each_recorded_alert_type(self):
        opened = "2027-01-17T08:00:00Z"
        closed = "2027-01-17T08:00:20Z"
        reopened = "2027-01-17T08:00:30Z"
        key = "room:door_open"
        readings = {
            "events": [{"node": "room", "rule": "door_open", "_time": at,
                        "_field": "active", "_value": active}
                       for at, active in ((opened, 1), (closed, 0), (reopened, 1))],
            "alert_log": [
                {"rule": key, "_time": "2027-01-17T08:00:00.01Z", "_field": "state",
                 "_value": "raised", "type": "door_event"},
                {"rule": key, "_time": "2027-01-17T08:00:30.01Z", "_field": "state",
                 "_value": "raised", "type": "door_out"},
            ],
            "active_alert": [{"rule": key, "_time": reopened, "_field": "active", "_value": 1}],
        }
        with patch.object(self.gateway, "rows", side_effect=lambda name, *args, **kwargs: readings[name]), \
                patch.object(api.time, "time", return_value=api.instant(reopened) + 1):
            current, previous = self.gateway.incidents("SECURITY")
        self.assertEqual((current["severity"], current["recipients"]), ("warning", ["NOC", "SECURITY"]))
        self.assertTrue(current["active"] and current["can_ack"])
        self.assertEqual((previous["severity"], previous["recipients"]), ("info", ["SECURITY"]))
        self.assertEqual(previous["resolved_at"], closed)

    def test_door_history_without_alert_log_uses_opening_time(self):
        at = "2027-01-17T20:00:00Z"  # Sunday, 22:00 Cairo
        event = {"node": "room", "rule": "door_open", "_time": at, "_field": "active", "_value": 1}
        self.gateway.env.update(WORK_START="8", WORK_END="18")
        with patch.object(self.gateway, "rows", side_effect=lambda name, *args, **kwargs:
                          [event] if name == "events" else []):
            incident = self.gateway.incidents("SECURITY")[0]
        self.assertEqual((incident["severity"], incident["recipients"]), ("warning", ["NOC", "SECURITY"]))

    @patch.object(time, "time", new=lambda: 1798293600.0)
    def test_room_data_exposes_freshness_and_preserves_missing_fields(self):
        # The same freshness windows apply in Grafana, the API and the simulation.
        for age, state in ((1, "Online"), (45, "Online"), (85, "Stale"), (130, "Stale"),
                           (150, "Offline"), (None, "Awaiting data")):
            readings = {} if age is None else {"temperature_c": {"value": 23.2, "at": stamp(age)}}
            with patch.object(self.gateway, "latest", side_effect=[readings, {}]):
                equipment = self.gateway.equipment("NOC", "room")
                self.assertEqual(equipment["state"], state)
                self.assertNotIn("humidity_pct", equipment["readings"])
                if state != "Online":
                    self.assertEqual(equipment["readings"], {})
        self.assertFalse(api.field_visible("SECURITY", "room", "temperature_c"))
        self.assertTrue(api.field_visible("SECURITY", "room", "door_open"))

    def test_invalid_demo_credentials_are_denied(self):
        self.gateway.demo_token = "test"
        with self.assertRaises(api.ApiError) as exc:
            self.gateway.identity("Bearer wrong")
        self.assertEqual(exc.exception.status, 401)

    def test_legacy_room_reports_once_a_minute(self):
        for mode in ("live", "room"):
            self.gateway.mode = mode
            for age, expected in ((65, "Online"), (90, "Stale"), (151, "Offline")):
                reading = {"temperature_c": {"value": 23.2, "at": stamp(age)}}
                with patch.object(self.gateway, "latest", side_effect=[reading, {}]):
                    self.assertEqual(self.gateway.equipment("NOC", "room")["state"], expected)


if __name__ == "__main__":
    unittest.main()
