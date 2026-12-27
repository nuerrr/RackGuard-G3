"""In-memory mobile gateway, MQTT callbacks and rules. No network or hardware."""
import importlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend/rules"), str(ROOT / "backend")]
import mobile_cooling as cooling
import routing
import rules
import simulation_stack
import telemetry


def packet(topic, data, retain=False):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    return SimpleNamespace(topic=topic, payload=body, retain=retain)


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class CoolingTest(unittest.TestCase):
    def setUp(self):
        importlib.reload(rules)
        self.now, self.seq = 1_800_000_000.25, 0
        self.published, self.fields = [], {}
        self.online, self.online_at = 1, self.now
        self.database = "file:cooling-test?mode=memory&cache=shared"
        keep = self.db()
        self.addCleanup(keep.close)
        self.api = SimpleNamespace(mode="live", db=self.db, latest=self.latest, env={
            "MQTT_HOST_PORT": "11883", "RG_COOLING_MQTT_USER": "mobile_cooling",
            "RG_COOLING_MQTT_PASSWORD": "test-only",
        })
        self.cmd = Mock(return_value=True)
        self.audit = Mock()
        self.notices = Mock()
        self.start(patch.multiple(rules, cmd=self.cmd, log_action=self.audit, write=self.write,
                                  email=Mock(), telegram=self.notices, TG_CHAT="test-chat", rotate_at=self.now + 900,
                                  ac_mode="smart", supply_cmd=70, AC_UNITS=2, ROOM_ONLY=False,
                                  SIMULATION=False))
        self.start(patch.object(telemetry, "SIMULATION", False))
        self.start(patch.object(cooling.time, "time", lambda: self.now))
        self.mqtt_publish = cooling._publish
        self.start(patch.object(cooling, "_publish", self.publish))
        self.power(0)
        self.cycle()

    def start(self, mock):
        mock.start()
        self.addCleanup(mock.stop)

    def db(self):
        return sqlite3.connect(self.database, uri=True)

    def latest(self, measurement, role, node=None):
        if measurement == "status":
            self.assertEqual(node, "power")
            return {"online": {"value": self.online, "at": stamp(self.online_at)}}
        self.assertEqual(measurement, "cooling_mode")
        return self.fields

    def write(self, point):
        if point._name == "cooling_mode":
            self.fields = {k: {"value": v, "at": stamp(self.now)} for k, v in point._fields.items()}

    def publish(self, api, body):
        self.published.append(body)
        rules.on_message(None, None, packet(routing.COOLING_TOPIC, body))

    def power(self, advance=1, retained=False, **values):
        self.now += advance
        self.seq += 1
        body = dict(ts=int(self.now), boot=12, seq=self.seq, sess=34, supply_pwm=70,
                    ac1_on=1, ac1_rpm=1300, ac1_alarm=0, ac2_on=0, ac2_rpm=0, ac2_alarm=0,
                    sensor_fault=0, simulated=self.api.mode == "simulation")
        body.update(values)
        rules.on_message(None, None, packet("datacenter/power/telemetry", body, retained))
        if not retained and not body.get("buffered"):
            self.online_at = self.now

    def cycle(self, next_step=False):
        rack = {"sensor_fault": 0, "state": 0, "inlet_c": 24.5}
        if next_step:
            rules.last_ac_step = 0
        rules.ac_control({"rack_01": rack}, ("rack_01",), rules.latest["power"], self.now)

    def request(self, mode="full", role="NOC"):
        return cooling.request(self.api, role, "operator-1", mode)

    def status(self):
        return cooling.status(self.api, "NOC")

    def submit(self):
        result = self.request()
        self.assertEqual(result["status"], "waiting")
        self.cycle(next_step=True)
        self.assertEqual(self.status()["status"], "waiting")

    def sample(self, rpm=1900, **values):
        self.power(supply_pwm=100, ac1_rpm=rpm, **values)
        self.cycle()
        return self.status()

    def test_roles_are_exact_and_old_and_room_stacks_have_no_control(self):
        for role in (*routing.ROLES, "IT", "OPERATOR", "ADMIN", "noc", ""):
            allowed = {"full_cooling": role in ("NOC", "NOC_LEAD", "HVAC"),
                       "smart_cooling": role in ("NOC_LEAD", "HVAC")}
            self.assertEqual(cooling.capabilities(self.api, role), allowed)
            for mode in ("full", "smart"):
                if not allowed[mode + "_cooling"]:
                    with self.assertRaises(cooling.CoolingError) as exc:
                        self.request(mode, role)
                    self.assertEqual(exc.exception.status, 403)
        for mode in ("low", "FULL", "retest", "", {"ac_mode": "full"}, None):
            with self.assertRaises(cooling.CoolingError) as exc:
                self.request(mode)
            self.assertEqual(exc.exception.status, 400)
        with self.assertRaises(cooling.CoolingError):
            cooling.status(self.api, "SECURITY")
        for stack in ("room", "room-test"):
            self.api.mode = stack
            self.assertFalse(any(cooling.capabilities(self.api, "HVAC").values()))
        self.api.mode = "simulation"
        self.api.env = {"SIM_ADMIN_PASS": "unused", "RG_ACK_MQTT_PASSWORD": "unused"}
        self.assertFalse(any(cooling.capabilities(self.api, "HVAC").values()))
        with self.assertRaises(cooling.CoolingError) as exc:
            self.request()
        self.assertEqual(exc.exception.status, 503)
        self.assertFalse(self.published)

    def test_requires_rules_acceptance_and_actual_command(self):
        with patch.object(cooling, "_publish"):
            self.request()
        self.assertEqual(self.sample()["status"], "waiting")
        self.assertEqual(self.sample()["status"], "waiting")
        self.assertIsNone(rules.mobile_request)
        self.now += routing.COOLING_TIMEOUT_S
        self.assertEqual(self.status()["status"], "unconfirmed")
        self.power()
        self.cycle()
        self.cmd.return_value = False
        self.submit()
        self.assertIsNone(rules.mobile_request.sent)
        for _ in range(3):
            self.assertEqual(self.sample()["status"], "waiting")

    def test_normal_control_step_and_two_independent_post_command_samples(self):
        result = self.request()
        self.assertEqual(result["mode"], "smart")
        self.assertEqual(result["requested_mode"], "full")
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(self.published[0]["by"], "mobile:operator-1")
        self.assertEqual(self.published[0]["role"], "NOC")
        self.audit.assert_any_call("mobile:operator-1", ANY)
        self.power(10)
        self.cycle()
        self.assertIsNone(rules.mobile_request.sent)
        self.power(10)
        self.cycle()
        self.cmd.assert_called_with("power", {"ac_on": [1, 0], "supply_pwm": 100})
        self.assertEqual(self.sample(advance=10)["status"], "waiting")
        self.assertEqual(self.status()["status"], "waiting")
        result = self.sample(advance=10)
        self.assertEqual((result["mode"], result["status"], result["elapsed_s"]), ("full", "confirmed", 40))
        self.assertFalse(result["simulated"])
        self.assertEqual(cooling.status(SimpleNamespace(**vars(self.api)), "HVAC"), result)
        self.now += 17
        self.assertIsNone(self.status()["mode"])
        self.assertEqual(self.status()["status"], "unconfirmed")
        self.assertEqual(cooling._record(self.api)["status"], "confirmed")

    def test_never_counts_pre_dispatch_noise_pwm_only_or_other_fan(self):
        self.request()
        self.power(ac1_rpm=1450)
        self.cycle(next_step=True)
        for rpm in (1450, 1500, 1549, 1500):
            self.assertEqual(self.sample(rpm, ac2_rpm=2300)["status"], "waiting")
        self.assertEqual(self.sample(1700)["status"], "waiting")
        self.assertEqual(self.sample(1450)["status"], "waiting")
        self.assertEqual(self.sample(1700)["status"], "waiting")
        self.assertEqual(self.sample(1700)["status"], "confirmed")

    def test_retained_buffered_duplicate_and_mixed_receipt_fields_do_not_count(self):
        self.submit()
        for change in ({"retained": True}, {"buffered": 1}, {"buffered": "1"}, {"seq": 1}):
            self.assertEqual(self.sample(**change)["status"], "waiting")
        self.assertEqual(self.sample()["status"], "waiting")
        self.power(ac1_rpm=1900, supply_pwm=100)
        self.cycle()
        self.fields["mobile_request_id"]["at"] = stamp(self.now - 1)
        self.assertEqual(self.status()["status"], "waiting")
        self.fields["mobile_request_id"]["value"] = "b" * 32
        self.fields["mobile_request_id"]["at"] = stamp(self.now)
        self.assertEqual(self.status()["status"], "waiting")

    def test_both_duty_fans_must_increase_and_keep_running(self):
        rules.handover_until = self.now + 30
        self.power(ac2_on=1, ac2_rpm=1350)
        self.cycle()
        self.submit()
        for _ in range(2):
            self.assertEqual(self.sample(ac2_on=1, ac2_rpm=1350)["status"], "waiting")
        self.assertEqual(self.sample(ac2_on=1, ac2_rpm=1900)["status"], "waiting")
        self.assertEqual(self.sample(ac2_on=1, ac2_rpm=0)["status"], "unconfirmed")
        for _ in range(2):
            self.assertEqual(self.sample(ac2_on=1, ac2_rpm=1900)["status"], "unconfirmed")

    def test_ac_two_can_be_the_only_duty_fan(self):
        rules.lead = 2
        self.power(ac1_on=0, ac1_rpm=0, ac2_on=1, ac2_rpm=2200)
        self.cycle()
        self.submit()
        states = [self.sample(0, ac1_on=0, ac2_on=1, ac2_rpm=rpm)["status"]
                  for rpm in (2300, 2300, 2400, 2400)]
        self.assertEqual(states, ["waiting", "waiting", "waiting", "confirmed"])

    def test_already_maximum_does_not_claim_an_increase(self):
        self.power(supply_pwm=100, ac1_rpm=1900)
        self.cycle()
        self.submit()
        self.assertEqual(self.sample()["status"], "waiting")
        self.assertEqual(self.sample()["status"], "already_full")

    def test_control_accepted_but_power_faults_never_confirm(self):
        for change in ({"boot": 44}, {"sess": 55}, {"ac1_alarm": 1}, {"ac1_on": 0},
                       {"ts": int(self.now - 30)}, {"ts": None}, {"advance": 16}):
            with self.subTest(change=change):
                self.power()
                self.cycle()
                self.submit()
                self.assertEqual(self.sample(**change)["status"], "unconfirmed")
                rules.lead = 1

    def test_disconnection_timeout_and_controller_override(self):
        self.submit()
        rules.on_disconnect(None, None, None, None, None)
        self.assertEqual(self.sample()["status"], "unconfirmed")
        self.power()
        self.cycle()
        self.submit()
        self.online = 0
        self.assertEqual(self.status()["status"], "unconfirmed")
        self.online = 1
        self.now += 1
        self.submit()
        rules.central({"ac_mode": "low"}, "CLI")
        self.cycle()
        self.assertEqual(self.status()["status"], "unconfirmed")
        self.now += 1
        self.submit()
        for _ in range(6):
            self.power(10, supply_pwm=100)
            self.cycle()
        self.assertEqual(self.status()["status"], "unconfirmed")
        self.assertEqual(self.sample()["message"], "Full cooling not confirmed. Check the AC units.")

    def test_multiple_threads_and_smart_restoration(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: self.request(), range(10)))
        self.assertTrue(all(r["status"] == "waiting" for r in results))
        self.assertEqual(len(self.published), 1)
        self.cycle(next_step=True)
        self.assertEqual(self.sample()["status"], "waiting")
        earlier = dict(self.fields)
        self.assertEqual(self.request("smart", "NOC_LEAD")["status"], "waiting")
        self.fields = earlier
        self.assertEqual(self.status()["status"], "waiting")
        self.cycle()
        self.assertEqual(self.status()["status"], "waiting")
        self.power()
        self.cycle()
        self.assertEqual(self.status()["status"], "restored")

    def test_simulation_can_never_present_a_physical_confirmation(self):
        self.api.mode = "simulation"
        with patch.object(rules, "SIMULATION", True), patch.object(telemetry, "SIMULATION", True):
            self.power()
            self.cycle()
            self.submit()
            self.sample()
            result = self.sample()
            self.assertTrue(result["simulated"])
            self.assertEqual(result["message"], "Simulation only. Simulated fan speeds increased.")
            self.fields["mobile_simulated"]["value"] = 0
            self.assertEqual(self.status()["status"], "unconfirmed")

    def test_broker_failure_and_offline_preflight(self):
        self.online = 0
        with self.assertRaises(cooling.CoolingError):
            self.request()
        self.assertFalse(self.published)
        self.online = 1
        with patch.object(cooling, "_publish", side_effect=ConnectionError):
            self.assertEqual(self.request()["status"], "unconfirmed")
        self.assertEqual(self.status()["status"], "unconfirmed")

    def test_unpolled_success_is_preserved_when_another_request_arrives(self):
        self.submit()
        for _ in range(2):
            self.power(supply_pwm=100, ac1_rpm=1900)
            self.cycle()
        self.assertEqual(self.request("smart", "HVAC")["status"], "waiting")
        db = self.db()
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT mode, status FROM cooling_requests ORDER BY rowid").fetchall(),
                         [("full", "confirmed"), ("smart", "waiting")])

    def test_gateway_publishes_to_one_nonretained_topic_with_dedicated_identity(self):
        with patch.object(rules.mqtt, "Client") as factory:
            client = factory.return_value
            client.loop_start.side_effect = lambda: client.on_connect()
            self.mqtt_publish(self.api, {"mode": "full"})
            client.username_pw_set.assert_called_once_with("mobile_cooling", "test-only")
            client.connect.assert_called_once_with("127.0.0.1", 11883, keepalive=10)
            client.publish.assert_called_once_with("datacenter/central/mobile-cooling",
                                                   '{"mode": "full"}', qos=1, retain=False)
            client.disconnect.assert_called_once()

    def test_generated_profiles_isolate_ack_and_cooling_permissions(self):
        for mode in ("simulation", "live"):
            folder, files = MagicMock(), {}
            folder.resolve.return_value = folder
            folder.exists.return_value = False
            folder.__truediv__.side_effect = lambda key: files.setdefault(key, MagicMock())
            with patch.object(simulation_stack.shutil, "copytree"), \
                    patch.object(simulation_stack, "simulation_dashboard", return_value={}), \
                    patch.object(simulation_stack.secrets, "token_hex", side_effect=lambda n: "test" * n), \
                    patch("builtins.print"):
                simulation_stack.prepare(folder, mode)
            acl = files["mosquitto/acl"].open.return_value.__enter__.return_value.write.call_args.args[0]
            users = dict(section.strip().split("\n", 1) for section in acl.split("user ") if section.strip())
            self.assertEqual(users["mobile_ack"], "topic write datacenter/central/mobile-ack")
            self.assertEqual(users["mobile_cooling"], "topic write datacenter/central/mobile-cooling")
            self.assertIn("topic read datacenter/central/mobile-cooling", users["backend"])
            env = dict(line.split("=", 1) for line in files[".env"].write_text.call_args.args[0].splitlines())
            self.assertEqual(env["RG_COOLING_MQTT_USER"], "mobile_cooling")
            dest = MagicMock()
            files["mosquitto/passwd"] = dest
            dest.exists.return_value = False
            with patch.object(simulation_stack, "settings", return_value=env), \
                    patch.object(simulation_stack.subprocess, "run", return_value=Mock(returncode=0)) as run:
                simulation_stack.passwords(folder, MagicMock())
            created = {call.args[0][-2] for call in run.call_args_list}
            self.assertEqual(created, {*simulation_stack.USERS, "mobile_ack", "mobile_cooling"})

    def test_broker_payload_restricted_to_mode_and_never_replayed(self):
        body = dict(role="NOC", by="mobile:user", id="f" * 32, mode="full", issued=self.now, simulated=False)
        for change in ({"mode": "low"}, {"mode": "smart"}, {"role": "OPERATOR"},
                       {"mode": []}, {"role": {}}, {"ack": "rack_02:fan"}, {"report": 1},
                       {"issued": self.now - 12}, {"issued": self.now + 1}, {"issued": float("nan")},
                       {"simulated": True}, {"by": "mqtt admin"}, {"id": "bad"}):
            rules.on_message(None, None, packet(routing.COOLING_TOPIC, dict(body, **change)))
        rules.on_message(None, None, packet(routing.COOLING_TOPIC, body, True))
        rules.on_message(None, None, packet("datacenter/central/mobile-ack", body))
        self.assertIsNone(rules.mobile_request)
        self.assertEqual(rules.ac_mode, "smart")
        rules.on_message(None, None, packet(routing.COOLING_TOPIC, body))
        self.assertEqual(rules.ac_mode, "full")
        rules.central({"ac_mode": "smart"}, "shift lead")
        rules.on_message(None, None, packet(routing.COOLING_TOPIC, body))
        self.assertEqual(rules.ac_mode, "smart")

    def test_fan_backup_and_recovery_require_measured_operation(self):
        node, key = "rack_02", "rack_02:fan"
        data = dict(_t=self.now, fan_failed=1, fan_rpm=0, backup_on=1, backup_failed=0, backup_rpm=500)
        rules.rack_fan_alert(node, "Rack 2", data, self.now)
        self.assertIn("Backup fan is running. Check the main fan.", rules.active_details[key][1])
        self.assertIn("500 RPM", rules.active_details[key][1])
        for change in ({"backup_on": 0}, {"backup_failed": 1}, {"backup_failed": None},
                       {"backup_rpm": 499}, {"backup_rpm": None}, {"_t": self.now - 30}):
            rules.rack_fan_alert(node, "Rack 2", dict(data, **change), self.now)
            self.assertNotIn("is running", rules.active_details[key][1])
        rules.rack_fan_alert(node, "Rack 2", dict(data, fan_failed=0, fan_rpm=0), self.now)
        self.assertIn(key, rules.active)
        rules.rack_fan_alert(node, "Rack 2", dict(data, fan_failed=0, fan_rpm=1200), self.now)
        self.assertNotIn(key, rules.active)
        self.assertIn("primary fan is running again", self.notices.call_args.args[0])
        self.assertNotIn("الوحدة الاحتياطية تعمل", routing.ACTION_AR["ac_failed"])

    def test_disconnect_removes_verified_standby_claims_from_active_alerts(self):
        rules.rack_fan_alert("rack_02", "Rack 2", dict(_t=self.now, fan_failed=1, fan_rpm=0,
                             backup_on=1, backup_failed=0, backup_rpm=1300), self.now)
        rules.alert("power:ac1_failed", "power", True, "AC 1 failed. AC 2 is running.")
        for node in ("rack_02", "power"):
            rules.on_message(None, None, packet(f"datacenter/{node}/status", b"offline"))
        with patch.object(rules, "write"), patch.object(rules, "scheduled_reports"):
            rules.evaluate()
        for key in ("rack_02:fan", "power:ac1_failed"):
            self.assertIn(key, rules.active)
            self.assertIn("unconfirmed", rules.active_details[key][1])
            self.assertNotIn("is running", rules.active_details[key][1])

    def test_reconnection_messages_require_new_readings_and_keep_room_text(self):
        expected = {"rack_01": "Rack 1 is back online. Fresh readings received",
                    "rack_02": "Rack 2 is back online. Fresh readings received",
                    "power": "Cooling power node is back online. Fresh readings received",
                    "room": "Room online. Fresh sensor readings received"}
        with patch.object(rules, "write"), patch.object(rules, "scheduled_reports"), \
                patch.object(rules, "log_event") as event:
            for node in expected:
                rules.on_message(None, None, packet(f"datacenter/{node}/status", b"offline"))
            rules.evaluate()
            for node in expected:
                rules.on_message(None, None, packet(f"datacenter/{node}/status", b"online"))
            rules.evaluate()
            self.assertTrue(all(f"{node}:offline" in rules.active for node in expected))
            self.power()
            for node in ("rack_01", "rack_02", "room"):
                rules.on_message(None, None, packet(f"datacenter/{node}/telemetry",
                                 {"temperature_c": 24} if node == "room" else {"inlet_c": 24}))
            rules.evaluate()
        for node, message in expected.items():
            event.assert_any_call(f"{node}:offline", node, "Resolved: " + message, False)
            self.assertNotIn(f"{node}:offline", rules.active)


if __name__ == "__main__":
    unittest.main()
