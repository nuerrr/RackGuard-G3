"""Software regressions. This suite uses Python mocks and never connects to hardware."""
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / name) for name in ("rules", "bridge")] + [str(ROOT / "backend")]

import bridge
import rules
import telemetry
from three_way_test import integral


def message(node, data, kind="telemetry", retained=False):
    payload = json.dumps(data).encode() if isinstance(data, (dict, list)) else data
    return SimpleNamespace(topic=f"datacenter/{node}/{kind}", payload=payload, retain=retained)


class BackendTest(unittest.TestCase):
    def setUp(self):
        importlib.reload(rules)
        self.telegram = rules.telegram
        bridge.last_seq.clear()
        bridge.node_online.clear()
        self.operations = []
        self.notices = []
        self.now = 1_800_000_000
        patcher = patch.multiple(
            rules, cmd=self.command, telegram=lambda text, buttons=None, chat=None, silent=False: self.notices.append((text, buttons)),
            write=lambda point: None, EXPECTED_RACKS=("rack_01", "rack_02"), TG_CHAT="100",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = patch.object(rules.time, "time", lambda: self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        nanos = patch.object(bridge.time, "time_ns", lambda: self.now * 1_000_000_000)
        nanos.start()
        self.addCleanup(nanos.stop)

    def command(self, node, body):
        self.operations.append((node, dict(body)))
        return True

    def test_rules_snapshot_reports_zero_and_counts_only_actionable_alerts(self):
        with patch.object(rules, "write") as write:
            rules.evaluate()
            empty = write.call_args.args[0]
            rules.alert("rack_01:idle", "rack_01", True, "Rack 1 looks underutilised.")
            rules.alert("power:ac1_failed", "power", True, "AC 1 failed.")
            rules.evaluate()
            active = write.call_args.args[0]
        self.assertEqual([point.to_line_protocol() for point in empty], ["rules_health open_alerts=0i"])
        records = [point.to_line_protocol() for point in active]
        self.assertIn("rules_health open_alerts=1i", records)
        self.assertEqual(sum(record.startswith("active_alert,") for record in records), 2)

    def test_simulator_telegram_only_uses_explicit_test_chat(self):
        policy = rules
        with patch.multiple(policy, SIMULATION=True, TG_TOKEN="test-token", TG_CHAT="existing-chat"), \
             patch.object(policy, "enqueue") as enqueue, \
             patch.dict(policy.os.environ, {"RG_TELEGRAM_TEST_CHAT": ""}):
            self.telegram("Fan fault", buttons=[("Acknowledge", "ack|rack_02:fan")])
            enqueue.assert_not_called()
            policy.os.environ["RG_TELEGRAM_TEST_CHAT"] = "private-test-chat"
            self.telegram("Fan fault", buttons=[("Acknowledge", "ack|rack_02:fan")], chat="another-role")
            self.telegram("Fan recovered", chat="another-role")
            self.assertEqual([call.args[1:] for call in enqueue.call_args_list], [
                ("[SIMULATION TEST] Fan fault", None, "private-test-chat", False),
                ("[SIMULATION TEST] Fan recovered", None, "private-test-chat", False),
            ])

    def ingest(self, node, **fields):
        rules.on_message(None, None, message(node, fields))

    def normal(self):
        for node in ("rack_01", "rack_02"):
            self.ingest(node, state=0, inlet_c=23, heater_w=8, fan_w=1, fan_auto=1, sensor_fault=0, sess=3)
        self.ingest("power", supply_rpm=1300, supply_w=2, ac1_on=1, ac1_rpm=1300,
                    ac2_on=0, ac2_rpm=0, sensor_fault=0, mains_ok=1, sess=4)
        self.ingest("room", temperature_c=24, door_open=False)

    def test_json_and_field_validation(self):
        with self.assertRaises(ValueError):
            telemetry.telemetry(b"[]", self.now)
        data = telemetry.telemetry(b'{"inlet_c":26,"fan_failed":"0","heater_w":NaN,"door":true}', self.now)
        self.assertEqual(data, {"inlet_c": 26, "door": 1})
        with self.assertRaises(ValueError):
            telemetry.telemetry(b'{"simulated":true,"fan_rpm":20}', self.now)

    def test_mobile_ack_topic_does_not_accept_operator_commands(self):
        with patch.object(rules, "central") as central:
            rules.on_message(None, None, message("central", {"ack": "rack_02:fan", "by": "mobile:staff"},
                                                 kind="mobile-ack"))
            central.assert_called_once_with({"ack": "rack_02:fan"}, "mobile:staff")
            rules.on_message(None, None, message("central", {"ack": "rack_02:fan", "by": "mobile:staff",
                                                               "ac_mode": "full"}, kind="mobile-ack"))
            self.assertEqual(central.call_count, 1)

    def test_rack_fault_and_door_identify_source(self):
        self.normal()
        self.ingest("rack_02", state=2, fan_failed=1, fan_rpm=0, inlet_c=25, sensor_fault=0, sess=3)
        self.ingest("room", door_open=True)
        rules.evaluate()
        self.assertTrue({"rack_02:fan", "rack_02:degraded", "room:door_open"} <= rules.active)
        self.assertNotIn("rack_01:fan", rules.active)
        self.assertIn(("power", {"ac_on": [1, 1], "supply_pwm": 100}), self.operations)
        self.assertIn(("Acknowledge", "ack|rack_02:fan"), self.notices[0][1])

    def test_sustained_overheating_and_hotspot(self):
        self.normal()
        self.ingest("rack_02", inlet_c=28, state=1, sess=3)
        rules.evaluate()
        self.assertNotIn("rack_02:hot", rules.active)
        self.now += 60
        self.normal()
        self.ingest("rack_02", inlet_c=28, state=1, sess=3)
        rules.evaluate()
        self.assertTrue({"rack_02:hot", "rack_02:hotspot"} <= rules.active)
        self.assertNotIn("rack_01:hot", rules.active)

    def test_missing_rack_cannot_reduce_shared_cooling(self):
        self.normal()
        rules.evaluate()
        self.assertLess(rules.supply_cmd, 100)
        rules.on_message(None, None, message("rack_02", b"offline", "status"))
        rules.evaluate()
        self.assertEqual(rules.supply_cmd, 100)
        self.assertIn(("power", {"ac_on": [1, 1], "supply_pwm": 100}), self.operations)

    def test_low_mode_holds_fixed_speed_but_goes_full_on_doubt(self):
        self.normal()
        rules.central({"ac_mode": "low"}, "three-way test")
        for _ in range(8):                                  # cool racks: smart would keep lowering, low stays fixed
            self.now += rules.AC_STEP_S
            self.normal()
            rules.evaluate()
            self.assertIn(rules.supply_cmd, (100, rules.AC_FIXED_LOW))
        self.assertEqual(rules.supply_cmd, rules.AC_FIXED_LOW)
        self.assertFalse(rules.ac_mode == "smart")          # not counted as smart in the energy baseline
        self.ingest("rack_02", inlet_c=28, state=1, sess=3)  # an alarm: any doubt means full speed at once
        rules.evaluate()
        self.assertEqual(rules.supply_cmd, 100)

    def test_ac_failover_and_shared_backup_priority(self):
        self.normal()
        self.ingest("power", ac1_on=1, ac1_alarm=1, ac1_rpm=0, ac2_on=0, ac2_rpm=0,
                    supply_rpm=0, sensor_fault=0, mains_ok=0, sess=4)
        rules.evaluate()
        self.assertIn(("power", {"ac_on": [0, 1], "supply_pwm": 90}), self.operations)
        self.assertNotIn("power:ac_off", rules.active)
        self.assertIn(("rack_01", {"backup_fan": 0, "mains_ok": 0}), self.operations)
        self.now += 25
        self.ingest("power", ac1_on=0, ac1_alarm=1, ac2_on=1, ac2_alarm=1, ac2_rpm=0,
                    supply_rpm=0, sensor_fault=0, mains_ok=0, sess=4)
        rules.evaluate()
        self.assertIn("power:ac_nocool", rules.active)
        self.assertIn(("rack_01", {"backup_fan": 1, "mains_ok": 0}), self.operations)

    def test_telemetry_dedup_and_offline_backfill(self):
        self.normal()
        self.ingest("rack_02", inlet_c=23, state=0, boot=7, seq=12, sess=8)
        self.ingest("rack_02", inlet_c=50, state=2, boot=7, seq=11, sess=8)
        self.assertEqual(rules.latest["rack_02"]["inlet_c"], 23)
        rules.on_message(None, None, message("rack_02", b"offline", "status"))
        self.ingest("rack_02", inlet_c=55, state=2, buffered=True, boot=7, seq=13, sess=8)
        rules.evaluate()
        self.assertIn("rack_02:offline", rules.active)
        self.assertNotIn("rack_02:degraded", rules.active)
        self.assertNotIn("rack_02", rules.latest)

    def test_bridge_accepts_distinct_backfill_in_same_second(self):
        sample = dict(boot=7, ts=self.now - 20, buffered=1, inlet_c=24)
        points = []
        with patch.object(bridge, "write", points.append):
            bridge.store(message("rack_01", dict(sample, seq=11)))
            bridge.store(message("rack_01", dict(sample, seq=12)))
            bridge.store(message("rack_01", dict(sample, seq=12)))
            bridge.store(message("rack_01", dict(sample, seq=15)))
        self.assertNotEqual(points[0].to_line_protocol().split()[-1], points[1].to_line_protocol().split()[-1])
        self.assertIn("duplicate=1i", points[2].to_line_protocol())
        self.assertIn("lost=2i", points[3].to_line_protocol())

    def test_energy_baseline_and_coverage(self):
        self.normal()
        with patch.object(rules, "FULL_COOLING_W", 2):
            rules.account_energy(rules.latest, 100)
            rules.account_energy(rules.latest, 109)
            rules.account_energy({}, 112)
            rules.account_energy(rules.latest, 116)
            self.assertAlmostEqual(rules.energy["it_wh"], 16 * 9 / 3600)
            self.assertAlmostEqual(rules.energy["cooling_wh"], 4 * 9 / 3600)
            self.assertAlmostEqual(rules.energy["baseline_wh"] - rules.energy["cooling_wh"], -0.005)
        self.assertAlmostEqual(integral([(10, {"power": 2}), (19, {"power": 6})], "power"), 0.01)

    def test_telegram_ack_resolution_and_wrong_chat(self):
        rules.alert("rack_02:fan", "rack_02", True, "Rack 2 fan fault.")
        rules.handle_telegram_update({"message": {"text": "/mode full", "chat": {"id": 101}}})
        self.assertEqual(rules.ac_mode, "smart")
        rules.handle_telegram_update({"callback_query": {
            "message": {"chat": {"id": 100}}, "from": {"username": "Student"}, "data": "ack|rack_02:fan",
        }})
        rules.alert("rack_02:fan", "rack_02", False, "Rack 2 fan fault.")
        self.assertIn("acknowledged by Student", self.notices[-1][0])
        rules.handle_telegram_update({"message": {"text": "/report", "chat": {"id": 100}}})
        self.assertTrue(rules.report_now)


class RackDisplayTests(unittest.TestCase):
    """The LCD beside the cooling units also shows both racks, so nobody at the equipment needs a phone."""

    def test_most_urgent_fault_and_no_old_temperature(self):
        snap = {"rack_01": {"inlet_c": 24.63, "door_front": 1},
                "rack_02": {"inlet_c": 28.2, "fan_failed": 1, "backup_failed": 0}}
        self.assertEqual(rules.rack_display(snap, ["rack_01", "rack_02"]), [[24.6, "Door open"], [28.2, "Check main fan"]])
        snap["rack_02"].update(backup_failed=1)
        self.assertEqual(rules.rack_display(snap, ["rack_02"]), [[28.2, "Both fans failed"]])
        snap["rack_02"] = {"inlet_c": 28.2}
        self.assertEqual(rules.rack_display(snap, ["rack_02"]), [[28.2, "Too hot now"]])
        self.assertEqual(rules.rack_display({}, ["rack_01"]), [[None, "Node offline"]])
        self.assertTrue(all(len(text) <= 16 for _, text in rules.rack_display({}, ["rack_01"])))

    def test_a_new_rack_fault_is_sent_to_the_lcd_at_once(self):
        importlib.reload(rules)
        sent = []
        power = {"ac1_on": 1, "ac1_rpm": 1500, "ac2_on": 0, "ac2_rpm": 0, "ac1_alarm": 0, "ac2_alarm": 0,
                 "sensor_fault": 0, "sess": 5}
        racks = {n: {"inlet_c": 24.8, "state": 0, "sensor_fault": 0} for n in ("rack_01", "rack_02")}
        with patch.multiple(rules, write=lambda point: None, telegram=lambda *a, **k: None, AC_UNITS=2,
                            cmd=lambda node, body: sent.append([list(r) for r in rules.rack_view]) or True):
            now = 1_800_000_000
            rules.ac_control(racks, list(racks), power, now)
            rules.ac_control(racks, list(racks), power, now + 1)
            before = len(sent)
            racks["rack_02"]["door_rear"] = 1
            rules.ac_control(racks, list(racks), power, now + 2)
        self.assertEqual(len(sent), before + 1)
        self.assertEqual(sent[-1], [[24.8, ""], [24.8, "Door open"]])


class CostTestSettings(unittest.TestCase):
    def test_live_login_is_read_and_only_two_lines_change(self):
        import tempfile
        import three_way_test
        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder) / ".env"
            env.write_text("RACKGUARD_MODE=live\nMQTT_HOST_PORT=11983\nLIVE_ADMIN_PASS=abc\nFULL_COOLING_W=0\nKEEP=1\n")
            self.assertEqual(three_way_test.live_stack(Path(folder)), (11983, "abc"))
            three_way_test.save_settings(Path(folder), {"FULL_COOLING_W": "7.10", "PRICE_PER_KWH": "2.79"})
            self.assertEqual(env.read_text().splitlines(), ["RACKGUARD_MODE=live", "MQTT_HOST_PORT=11983",
                             "LIVE_ADMIN_PASS=abc", "KEEP=1", "FULL_COOLING_W=7.10", "PRICE_PER_KWH=2.79"])

    def test_short_run_reports_and_saves_the_saving(self):
        import tempfile
        import three_way_test
        watts = {"fixed-high": 8.0, "automatic": 5.0}

        class FakeTrial:
            def __init__(self, host, port): self.port = port
            def safe_samples(self): pass
            def cooldown(self, ambient): pass
            def close(self): pass
            def phase(self, mode, fan, ac, expect, duration, writer=None):
                row = {"cooling_w": watts[mode], "max_inlet_c": 25.1, "supply_w": 1.0,
                       "rack_01_fan_w": 1.0, "rack_02_fan_w": 1.0}
                return [(0, row), (duration, row)]

        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder) / ".env"
            env.write_text("RACKGUARD_MODE=live\nMQTT_HOST_PORT=11883\nLIVE_ADMIN_PASS=abc\n")
            argv = ["x", "--host", "127.0.0.1", "--live-stack", folder, "--ambient-c", "22", "--output",
                    str(Path(folder) / "o.csv"), "--price-egp", "2.79", "--settle-min", "3", "--measure-min", "10",
                    "--skip-fixed-low", "--confirm-supervision", "--confirm-no-ice"]
            with patch.object(three_way_test, "Trial", FakeTrial), patch.object(sys, "argv", argv), \
                    patch.object(three_way_test.time, "sleep", lambda s: None), patch("builtins.print") as out:
                three_way_test.main()
            text = "\n".join(str(c.args[0]) for c in out.call_args_list)
            self.assertIn("+37.5 % cooling energy", text)
            self.assertIn("FULL_COOLING_W=8.00", env.read_text())
            self.assertIn("PRICE_PER_KWH=2.79", env.read_text())



if __name__ == "__main__":
    unittest.main()
