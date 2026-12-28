# Tests for role-based alert routing, escalation, the acknowledgement log, the daily summary and the KPI report.
import importlib
import os
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "rules"), str(ROOT / "backend")]

import routing
import rules

ROLE_CHATS = {"TG_CHAT_HVAC": "200", "TG_CHAT_MANAGER": "300", "TG_CHAT_NOC_LEAD": "400",
              "TG_CHAT_SYSADMIN": "500", "TG_LANG_HVAC": "ar"}


class RoutingTest(unittest.TestCase):
    def setUp(self):
        importlib.reload(rules)
        self.original_telegram = rules.telegram
        self.sent, self.points = [], []
        self.now = 1_800_000_000                       # Friday 15 Jan 2027, 10:00 Cairo
        env = patch.dict(os.environ, ROLE_CHATS)
        env.start()
        self.addCleanup(env.stop)
        p = patch.multiple(rules, TG_CHAT="100", write=self.points.append, email=lambda text: None,
                           telegram=lambda text, buttons=None, chat=None, silent=False:
                           self.sent.append(dict(text=text, buttons=buttons, chat=chat or "100", silent=silent)))
        p.start()
        self.addCleanup(p.stop)
        clock = patch.object(rules.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def chats(self):
        return [m["chat"] for m in self.sent]

    def test_types_follow_the_routing_table(self):
        self.assertEqual(routing.alert_type("rack_02:hot"), "rack_hot")
        self.assertEqual(routing.alert_type("power:ac1_failed"), "ac_failed")
        self.assertEqual(routing.alert_type("power:ac_nocool"), "no_cooling")
        self.assertEqual(routing.alert_type("rack_01:idle"), "underutilised")
        self.assertEqual(routing.alert_type("rack_01:door_front", out_of_hours=True), "door_out")
        self.assertEqual(routing.alert_type("rack_01:door_front", out_of_hours=False), "door_event")
        self.assertEqual(routing.severity("no_cooling"), routing.CRITICAL)
        self.assertEqual(routing.escalation("no_cooling"), (120, "MANAGER"))
        self.assertTrue(routing.out_of_hours(datetime(2027, 1, 15, 10)))      # Friday
        self.assertFalse(routing.out_of_hours(datetime(2027, 1, 17, 10)))     # Sunday 10:00
        self.assertTrue(routing.out_of_hours(datetime(2027, 1, 17, 22)))      # Sunday 22:00

    def test_critical_goes_to_noc_and_hvac_in_their_languages(self):
        rules.alert("power:ac1_failed", "power", True, "AC 1 failed: not turning while on duty. AC 2 is running.")
        self.assertEqual(sorted(self.chats()), ["100", "200"])
        hvac = next(m for m in self.sent if m["chat"] == "200")
        self.assertTrue(hvac["text"].startswith("حرج · عطل في وحدة التكييف"))
        self.assertIn("AC 2 is running", hvac["text"])                         # exact English detail kept
        noc = next(m for m in self.sent if m["chat"] == "100")
        self.assertTrue(noc["text"].startswith("CRITICAL · Cooling unit failed"))
        self.assertIn(("Re-test ACs", "retest|"), noc["buttons"])

    def test_escalation_once_when_not_acknowledged(self):
        rules.alert("power:ac_off", "power", True, "No AC unit is running.")
        self.sent.clear()
        self.now += 119
        rules.escalate(self.now)
        self.assertEqual(self.sent, [])
        self.now += 2
        rules.escalate(self.now)
        self.assertEqual(sorted(self.chats()), ["100", "300"])                  # manager + NOC
        self.assertTrue(all(m["text"].startswith("ESCALATION · CRITICAL") for m in self.sent))
        self.sent.clear()
        self.now += 600
        rules.escalate(self.now)
        self.assertEqual(self.sent, [])                                        # only once

    def test_acknowledged_alert_is_not_escalated_and_response_time_logged(self):
        rules.alert("rack_02:hot", "rack_02", True, "Rack 2 inlet above 27.0 C.")
        self.now += 75
        rules.handle_telegram_update({"callback_query": {
            "message": {"chat": {"id": 200}}, "from": {"username": "hvac_eng"}, "data": "ack|rack_02:hot"}})
        self.now += 600
        self.sent.clear()
        rules.escalate(self.now)
        self.assertEqual(self.sent, [])
        rules.alert("rack_02:hot", "rack_02", False, "Rack 2 inlet above 27.0 C.")
        incident = rules.incidents[-1]
        self.assertEqual((incident["by"], incident["response_s"], incident["duration_s"]), ("hvac_eng", 75, 675))
        lines = [p.to_line_protocol() for p in self.points]
        self.assertTrue(any(l.startswith("incident,") and "response_s=75" in l for l in lines))
        self.assertTrue(any(l.startswith("alert_log,") and 'state="acknowledged"' in l for l in lines))

    def test_info_is_silent_and_role_rights_are_checked(self):
        rules.alert("rack_01:idle", "rack_01", True, "Rack 1 looks underutilised. Review its servers' CPU and network use.")
        self.assertEqual(self.chats(), ["500"])
        self.assertTrue(self.sent[0]["silent"])
        self.sent.clear()
        rules.handle_telegram_update({"message": {"text": "/mode full", "chat": {"id": 500}}})   # capacity chat
        self.assertEqual(rules.ac_mode, "smart")
        self.assertIn("Not allowed", self.sent[-1]["text"])
        rules.handle_telegram_update({"message": {"text": "/retest", "chat": {"id": 200}}})
        self.assertIn("re-test", self.sent[-1]["text"])
        rules.handle_telegram_update({"message": {"text": "/whoami", "chat": {"id": 500}}})
        self.assertEqual(self.sent[-1]["text"], "This chat: IT infrastructure (capacity)")

    def test_more_cooling_from_noc_less_cooling_from_facilities(self):
        rules.handle_telegram_update({"message": {"text": "/mode full", "chat": {"id": 100}}})
        self.assertEqual(rules.ac_mode, "full")
        rules.handle_telegram_update({"message": {"text": "/mode smart", "chat": {"id": 100}}})
        self.assertEqual(rules.ac_mode, "full")
        self.assertIn("Not allowed", self.sent[-1]["text"])
        rules.handle_telegram_update({"message": {"text": "/mode smart", "chat": {"id": 200}}})   # HVAC
        self.assertEqual(rules.ac_mode, "smart")

    def test_open_alert_carries_team_ack_and_age(self):
        rules.alert("rack_02:fan", "rack_02", True, "Rack 2: primary fan fault.")
        self.now += 90
        rules.central({"ack": "rack_02:fan"}, "tech1")
        line = rules.active_point("rack_02:fan", "rack_02", "Rack 2: primary fan fault.", self.now).to_line_protocol()
        self.assertIn("severity=warning", line)
        self.assertIn('team="Rack technician"', line)
        self.assertIn('acked_by="tech1"', line)
        self.assertIn("age_s=90", line)

    def test_one_chat_demo_gets_one_message_per_alert(self):
        with patch.dict(os.environ, {k: "" for k in ROLE_CHATS}):
            rules.alert("power:mains", "power", True, "Mains failure (simulated).")
        self.assertEqual(self.chats(), ["100"])
        self.assertIn("For: NOC operations, Facilities (electrical), Data center manager", self.sent[0]["text"])

    def test_shared_group_can_read_and_ack_but_cannot_control_equipment(self):
        group = {"id": -10012345678, "type": "supergroup"}
        message = lambda text: {"message": {"chat": group, "from": {"username": "teammate"}, "text": text}}
        callback = lambda data: {"callback_query": {"message": {"chat": group}, "data": data,
                                                     "from": {"username": "teammate"}}}
        with patch.dict(os.environ, {k: "" for k in ROLE_CHATS}), patch.object(rules, "TG_CHAT", str(group["id"])):
            with patch.object(rules, "status_text", return_value="Room online"):
                rules.handle_telegram_update(message("/status@RackGuardG3TeamBot"))
            self.assertEqual(self.sent[-1]["text"], "Room online")
            with patch.object(rules, "central", wraps=rules.central) as control:
                for text in ("/mode full", "/mode smart", "/retest", "/keep rack_01"):
                    rules.handle_telegram_update(message(text))
                rules.handle_telegram_update(callback("retest|"))
                rules.handle_telegram_update(callback("confirm|old-button"))
                control.assert_not_called()
            rules.alert("rack_01:fan", "rack_01", True, "Main fan fault")
            rules.handle_telegram_update(callback("ack|rack_01:fan"))
            self.assertEqual(rules.acked["rack_01:fan"], "teammate")

    def test_group_requires_ask_and_never_offers_ai_controls(self):
        group = {"id": -10012345678, "type": "supergroup"}
        message = lambda text: {"message": {"chat": group, "from": {"username": "teammate"}, "text": text}}
        with patch.dict(os.environ, {k: "" for k in ROLE_CHATS}), patch.object(rules, "TG_CHAT", str(group["id"])):
            with patch.object(rules.threading, "Thread") as thread:
                rules.handle_telegram_update(message("ordinary conversation"))
                thread.assert_not_called()
                rules.handle_telegram_update(message("/ask@RackGuardG3TeamBot is the room online?"))
                self.assertEqual(thread.call_args.kwargs["args"][0], "is the room online?")
                self.assertFalse(thread.call_args.kwargs["args"][-1])
            proposal = {"action": "cooling_full", "alert": ""}
            with patch.object(rules.agent, "ask", return_value=("Room online", [proposal])):
                rules.answer_question("room?", str(group["id"]), {"NOC"}, "teammate", False)
            self.assertIsNone(self.sent[-1]["buttons"])
            self.assertFalse(rules.pending_actions)

    def test_group_notifications_hide_equipment_buttons(self):
        with patch.object(rules, "SIMULATION", False), patch.object(rules, "TG_TOKEN", "test"), \
             patch.object(rules, "telegram", self.original_telegram), patch.object(rules, "enqueue") as enqueue:
            rules.telegram("Equipment alert", [("Acknowledge", "ack|rack_01:fan"), ("Re-test", "retest|")],
                           chat="-10012345678")
        self.assertEqual(enqueue.call_args.args[2], [("Acknowledge", "ack|rack_01:fan")])

    def test_daily_summary_at_eight(self):
        rules.alert("power:ac1_failed", "power", True, "AC 1 failed: not turning while on duty.")
        self.now += 300
        rules.alert("power:ac1_failed", "power", False, "AC 1 failed: not turning while on duty.")
        rules.failed[1] = True
        rules.yesterday_energy.update(it_wh=100, cooling_wh=40, baseline_wh=60, comparison_cooling_wh=40,
                                      ac1_runtime_h=10, ac2_runtime_h=9)
        with patch.object(rules, "PRICE_PER_KWH", 2.0), patch.object(rules, "flux_rows", side_effect=OSError):
            rules.scheduled_reports(self.now)                 # 10:05 at start-up: today's summary is not repeated
            self.assertFalse(any("daily summary" in m["text"] for m in self.sent))
            self.now += 22 * 3600                             # next day 08:05
            rules.scheduled_reports(self.now)
        summary = [m for m in self.sent if m["text"].startswith("RackGuard daily summary")]
        self.assertEqual(sorted(m["chat"] for m in summary), ["100", "300"])
        text = summary[0]["text"]
        self.assertIn("Incidents (last 24 h): 1 (1 critical, 0 warning)", text)
        self.assertIn("model energy ratio 1.40", text)
        self.assertIn("saved +0.040 EGP", text)
        self.assertIn("To service: Service AC 1", text)

    def test_monthly_kpis_from_influx_rows(self):
        def rows(query):
            if "energy_today" in query:
                return [{"_field": "it_wh", "_value": 1000.0}, {"_field": "cooling_wh", "_value": 300.0},
                        {"_field": "baseline_wh", "_value": 500.0}, {"_field": "comparison_cooling_wh", "_value": 300.0},
                        {"_field": "observed_seconds", "_value": 36000.0}, {"_field": "saved_egp", "_value": 0.4}]
            if "inlet_c" in query:
                return [{"_value": v} for v in (24, 25, 26, 28)]
            if "status" in query:
                return ([{"_time": t, "node": "rack_01", "_value": 1} for t in range(4)]
                        + [{"_time": t, "node": "power", "_value": 1 if t < 3 else 0} for t in range(4)])
            if "incident" in query:
                return [{"_time": datetime(2027, 1, 3, 2, 20, tzinfo=rules.COST_ZONE), "severity": "critical",
                         "rule": "power:ac1_failed", "duration_s": 600.0, "response_s": 120.0, "escalated": 0}]
            return []
        with patch.object(rules, "flux_rows", rows):
            k = rules.month_kpis(datetime(2027, 1, 1, tzinfo=rules.COST_ZONE), datetime(2027, 2, 1, tzinfo=rules.COST_ZONE))
        self.assertAlmostEqual(k["ratio"], 1.3)
        self.assertAlmostEqual(k["saved_pct"], 40)
        self.assertEqual((k["in_range_pct"], k["max_inlet_c"]), (75, 28))
        self.assertEqual(k["availability"], {"rack_01": 100, "power": 75})
        self.assertEqual((k["incidents"]["total"], k["incidents"]["mtta_s"]), (1, 120))
        text = routing.kpi_text("January 2027", k, 2.0)
        self.assertIn("Model energy ratio (PUE-style): 1.30", text)
        self.assertIn("at or below 27 °C: 75.0 %", text)
        self.assertIn("mean time to acknowledge 2 min 00 s", text)

    def test_month_bounds(self):
        start, stop, label = routing.month_bounds(datetime(2027, 3, 1, 8, tzinfo=rules.COST_ZONE))
        self.assertEqual((start.month, stop.month, label), (2, 3, "February 2027"))


if __name__ == "__main__":
    unittest.main()
