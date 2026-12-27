"""The demo heat tool: it must never heat a disarmed or silent rack, and its advice must match the demo plan."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import demo_heat


class Client:
    def __init__(self): self.sent = []
    def publish(self, topic, body, qos=0): self.sent.append((topic.split("/")[1], json.loads(body)))


class DemoHeatTest(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        clock = patch.object(demo_heat.time, "time", lambda: self.now)
        clock.start(); self.addCleanup(clock.stop)
        self.client = Client()
        self.heat = demo_heat.DemoHeat(self.client, 30, 60)

    def tell(self, node, **data):
        self.heat.on_message(None, None, SimpleNamespace(topic=f"datacenter/{node}/telemetry", retain=False,
                                                         payload=json.dumps(dict(sess=5, **data)).encode()))

    def ready(self, inlet=24.2, speed=60, armed=1):
        self.tell("rack_01", inlet_c=24.0, heater_armed=1); self.tell("rack_02", inlet_c=inlet, heater_armed=armed)
        self.tell("power", supply_pwm=speed)

    def test_only_rack_2_gets_busy_and_never_above_the_firmware_limit(self):
        self.ready()
        self.assertIn("READY", self.heat.step())
        self.assertEqual([(n, b["heater_pwm"]) for n, b in self.client.sent], [("rack_01", 30), ("rack_02", 30)])
        self.client.sent.clear(); self.heat.key("2"); self.heat.step()
        self.assertEqual([(n, b["heater_pwm"]) for n, b in self.client.sent], [("rack_01", 30), ("rack_02", 60)])
        for _ in range(20): self.heat.key("+")
        self.assertEqual(self.heat.duty("rack_02"), 80)
        self.heat.key("0"); self.client.sent.clear(); self.heat.step()
        self.assertEqual({b["heater_pwm"] for _, b in self.client.sent}, {0})

    def test_a_disarmed_or_silent_rack_gets_no_heat(self):
        self.ready(armed=0)
        self.assertIn("NOT ARMED", self.heat.step())
        self.assertEqual(self.client.sent[-1][0::1][1]["heater_pwm"], 0)
        self.now += 20; self.client.sent.clear(); self.heat.step()
        self.assertEqual(self.client.sent, [])

    def test_advice_before_and_after_the_load(self):
        for inlet, speed, word in ((22, 60, "WARMING"), (25.2, 60, "TOO WARM"), (24.2, 100, "WAIT"), (24.2, 80, "READY")):
            self.assertIn(word, demo_heat.advice("normal", inlet, speed, {"rack_01": True, "rack_02": True}, None, 0))
        for slope, word in ((0.5, "TOO SLOW"), (1.1, "GOOD SPEED"), (2.0, "TOO FAST")):
            self.assertIn(word, demo_heat.advice("busy", 25, 60, {"rack_01": True, "rack_02": True}, slope, 50))

    def test_rise_is_measured_per_minute(self):
        self.ready(); self.heat.key("2")
        for i in range(6):
            self.now += 10; self.ready(inlet=24.2 + 0.2 * i)
        self.assertIn("GOOD SPEED", self.heat.step())
        self.heat.stop()
        self.assertTrue(all(b["heater_pwm"] == 0 and b["disarm"] == 1 for _, b in self.client.sent[-2:]))


if __name__ == "__main__":
    unittest.main()
