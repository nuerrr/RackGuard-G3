"""The same system with fans whose yellow wire gives no speed: only run flags and measured power arrive, no RPM."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import test_mobile_cooling as cooling_tests
import test_predictions as prediction_tests

rules = cooling_tests.rules


class NoRpmCooling(cooling_tests.CoolingTest):
    def power(self, advance=1, retained=False, **values):
        rpm = {"ac1_rpm": 1300, "ac2_rpm": 0}
        rpm.update({k: values.pop(k) for k in ("ac1_rpm", "ac2_rpm") if k in values})
        for unit in (1, 2):
            speed = rpm[f"ac{unit}_rpm"]
            if speed is not None:
                values[f"ac{unit}_run"] = int(speed >= 500)
                values[f"ac{unit}_w"] = speed / 2000
        original = rules.on_message

        def strip(client, userdata, message):
            body = json.loads(message.payload)
            for key in ("ac1_rpm", "ac2_rpm"):
                body.pop(key, None)
            message.payload = json.dumps(body).encode()
            original(client, userdata, message)
        rules.on_message = strip
        try:
            super().power(advance, retained, **values)
        finally:
            rules.on_message = original

    def test_ac_two_can_be_the_only_duty_fan(self):       # measured power must rise by 15 %, not 5 % like RPM
        rules.lead = 2
        self.power(ac1_on=0, ac1_rpm=0, ac2_on=1, ac2_rpm=2200)
        self.cycle()
        self.submit()
        states = [self.sample(0, ac1_on=0, ac2_on=1, ac2_rpm=rpm)["status"]
                  for rpm in (2300, 2400, 2600, 2600)]
        self.assertEqual(states, ["waiting", "waiting", "waiting", "confirmed"])

    def test_rack_fan_messages_without_rpm(self):
        node, now = "rack_02", self.now
        base = dict(_t=now, fan_failed=1, fan_run=0, backup_on=1, backup_failed=0, backup_run=1)
        rules.rack_fan_alert(node, "Rack 2", base, now)
        self.assertIn("Backup fan is running", rules.active_details["rack_02:fan"][1])
        self.assertNotIn("RPM", rules.active_details["rack_02:fan"][1])
        rules.rack_fan_alert(node, "Rack 2", dict(base, backup_run=0), now)
        self.assertIn("unconfirmed", rules.active_details["rack_02:fan"][1])
        rules.rack_fan_alert(node, "Rack 2", dict(base, fan_failed=0), now)          # fan_run still 0: not proven
        self.assertIn("rack_02:fan", rules.active)
        rules.rack_fan_alert(node, "Rack 2", dict(base, fan_failed=0, fan_run=1), now)
        self.assertNotIn("rack_02:fan", rules.active)


class NoRpmPredictions(prediction_tests.PredictionsTest):
    def setUp(self):
        original = prediction_tests.rack

        def rack(minute, **changes):
            row = original(minute, **changes)
            row["fan_run"] = int((row.pop("fan_rpm") or 0) > 0)
            return row
        prediction_tests.rack = rack
        self.addCleanup(setattr, prediction_tests, "rack", original)
        getattr(super(), "setUp", lambda: None)()

    def test_three_fan_trials_across_two_racks(self):     # a worn or half-blocked fan draws a different power
        for drift in (0.70, 1.35, 1.50):
            with self.subTest(drift=drift):
                engine, source, messages, _ = self.setup_trial()
                for minute in range(6):
                    normal = prediction_tests.rack(minute)
                    source.readings["rack_01"].append(normal)
                    source.readings["rack_02"].append(dict(normal, fan_w=normal["fan_w"] * drift))
                    self.evaluate(engine, minute)
                alerts = [msg for msg in messages if "learned power" in msg]
                self.assertEqual(len(alerts), 1)
                self.assertIn("Rack 2", alerts[0])

    def test_fan_health_is_shown_without_rpm(self):
        engine, source, _, points = self.setup_trial()
        for minute in range(6):
            source.readings["rack_01"].append(prediction_tests.rack(minute))
            self.evaluate(engine, minute)
        health = [float(p.split("fan_health_pct=")[1].split(",")[0].split(" ")[0]) for p in points if "fan_health_pct=" in p]
        self.assertAlmostEqual(health[-1], 100, delta=5)


class RackWithMissingParts(unittest.TestCase):
    def test_learns_without_microphone_and_heater_meter(self):
        """Rack 1: one INA219 and no microphone. Its model uses only what it measures and survives a restart."""
        case = prediction_tests.PredictionsTest()
        engine, source, messages, points = case.setup_trial()
        self.addCleanup(case.doCleanups)
        source.readings.clear()                           # start from nothing: no readings, no saved model
        engine.models.clear()
        engine.learned_at.clear()
        for old in engine.directory.glob("*.json"):
            old.unlink()
        for minute in range(64):
            for node in ("rack_01", "rack_02"):
                row = prediction_tests.rack(minute)
                if node == "rack_01":
                    for key in ("heater_w", "sound_db", "hf_db", "hf_dev_db"):
                        row.pop(key)
                source.readings[node].append(row)
            case.evaluate(engine, minute)
        self.assertEqual(messages, [])
        model = engine.models["rack_01"]
        self.assertEqual(model.names, ("inlet_c", "outlet_c", "fan_rpm", "fan_w"))
        self.assertEqual(len(engine.models["rack_02"].names), 7)
        again = prediction_tests.Predictor(source, lambda p: None, messages.append, engine.directory, "simulation/test",
                                           prediction_tests.Policy(every=60, learn_minutes=60))
        self.assertEqual(again.model("rack_01", prediction_tests.START + 3600).names, model.names)
