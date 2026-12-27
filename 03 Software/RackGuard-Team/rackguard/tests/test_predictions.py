"""Accelerated synthetic evidence for the revised G3 warnings."""
from collections import defaultdict
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend/predict"), str(ROOT / "backend/rules"), str(ROOT / "backend")]

from predict import InfluxSource, Policy, Predictor
from rules import operating_cost

START = 1_800_000_000  # synthetic timeline, seconds since epoch


def rack(minute, **changes):
    pwm = (40, 50, 60)[minute % 3]
    temperature = 24.6 + ((minute % 9) - 4) * 0.15
    row = dict(t=START + minute * 60, inlet_c=temperature, outlet_c=temperature + 5, fan_rpm=pwm * 23,
               fan_w=pwm / 37, heater_w=8.5 + (minute % 4) / 10, sound_db=57 + (minute % 8) / 10,
               hf_db=32 + (minute % 6) / 10, hf_dev_db=(minute % 7) * 0.05, fan_pwm=pwm,
               state=0, fan_failed=0, backup_on=0, learning=0, sensor_fault=0)
    return dict(row, **changes)


class Source:
    def __init__(self):
        self.readings = defaultdict(list)
        self.offline_nodes = set()

    def nodes(self, now):
        return list(self.readings)

    def rows(self, node, fields, start, stop):
        return [row for row in self.readings[node] if start <= row["t"] <= stop]

    def fine_rows(self, node, fields, start, stop):
        return self.rows(node, fields, start, stop)

    def latest(self, node, fields, start, stop):
        values = self.rows(node, fields, start, stop)
        return values[-1] if values else None

    def online(self, node, start, stop):
        return node not in self.offline_nodes

    def crossing(self, node, field, operator, limit, start, stop):
        for row in self.rows(node, (field,), start + 0.001, stop):
            value = row.get(field)
            if value is not None and (value >= limit if operator == ">=" else value < limit):
                return row["t"]
        return None


class PredictionsTest(unittest.TestCase):
    def setup_trial(self):
        time_dir = tempfile.TemporaryDirectory()
        self.addCleanup(time_dir.cleanup)
        source = Source()
        for node in ("rack_01", "rack_02"):
            source.readings[node] = [rack(minute) for minute in range(-70, 0)]
        messages, points = [], []
        engine = Predictor(source, lambda p: points.append(p.to_line_protocol()), messages.append,
                           Path(time_dir.name), "simulation/test", Policy(every=60, learn_minutes=60))
        return engine, source, messages, points

    def evaluate(self, engine, minute):
        engine.cycle(START + minute * 60 + 1)

    def test_five_overheat_trials_have_positive_lead(self):
        for slope in (0.12, 0.14, 0.16, 0.18, 0.20):
            with self.subTest(slope=slope):
                engine, source, messages, points = self.setup_trial()
                for minute in range(27):
                    value = 24.5 + minute * slope
                    source.readings["rack_01"].append(rack(minute, inlet_c=value))
                    source.readings["rack_02"].append(rack(minute))
                    self.evaluate(engine, minute)
                self.assertEqual(sum("Forecast to reach 27" in message for message in messages), 1)
                point = next(p for p in points if "kind=overheat_forecast" in p and "lead_time_min=" in p)
                lead = float(point.split("lead_time_min=")[1].split(",")[0])
                self.assertGreater(lead, 0)
                self.assertGreaterEqual(lead + 1 / 60, 3)  # cycles run one second after sampling
                self.assertLessEqual(lead, 15)
                self.assertNotIn("Rack 2. Inlet", " ".join(messages))

    def test_ac_and_noise_crossings(self):
        engine, source, messages, points = self.setup_trial()
        for minute in range(40):
            t = START + minute * 60
            source.readings["rack_01"].append(rack(minute, hf_dev_db=0.0))
            source.readings["rack_02"].append(rack(minute, hf_dev_db=0.22 * minute))
            source.readings["power"].append(dict(t=t, delta_c=6 - 0.10 * minute,
                                                supply_pwm=70, supply_rpm=1300, ac1_on=1, ac2_on=0, sensor_fault=0))
            self.evaluate(engine, minute)
        self.assertTrue(any("Shared cooling" in m and "capacity" not in m.split("·")[0] for m in messages))
        self.assertTrue(any("High-frequency sound" in m for m in messages))
        self.assertTrue(any("kind=ac_capacity" in p and "lead_time_min=" in p for p in points))
        self.assertTrue(any("kind=noise_rising" in p and "lead_time_min=" in p for p in points))

    def test_three_fan_trials_across_two_racks(self):
        for drift in (0.86, 0.84, 0.82):
            with self.subTest(drift=drift):
                engine, source, messages, _ = self.setup_trial()
                for minute in range(6):
                    normal = rack(minute)
                    source.readings["rack_01"].append(normal)
                    source.readings["rack_02"].append(dict(normal, fan_rpm=normal["fan_rpm"] * drift))
                    self.evaluate(engine, minute)
                alerts = [msg for msg in messages if "learned RPM" in msg]
                self.assertEqual(len(alerts), 1)
                self.assertIn("Rack 2", alerts[0])

    def test_normal_hour_then_anomaly_and_model_restart(self):
        engine, source, messages, points = self.setup_trial()
        for minute in range(60):
            for node in ("rack_01", "rack_02"):
                source.readings[node].append(rack(minute))
            self.evaluate(engine, minute)
        self.assertEqual(messages, [])
        self.assertTrue(any("anomaly_score=" in line for line in points))
        self.assertTrue((engine.directory / "rack_02.json").exists())
        reloaded = Predictor(source, lambda p: None, messages.append, engine.directory, "simulation/test", Policy(every=60, learn_minutes=60))
        self.assertIsNotNone(reloaded.model("rack_02", START + 3600))
        for minute in range(60, 63):
            source.readings["rack_02"].append(rack(minute, sound_db=74))
            self.evaluate(engine, minute)
        self.assertTrue(any("Rack 2" in m and "sound_db" in m for m in messages))

    def test_same_sample_cannot_raise_warning_and_offline_disables_current_metrics(self):
        engine, source, messages, points = self.setup_trial()
        for minute in range(-6, 1):
            source.readings["rack_01"].append(rack(minute, inlet_c=25.8 + minute * 0.2))
        for second in (2, 4, 6, 8):
            engine.cycle(START + second)
        self.assertEqual(messages, [])
        source.offline_nodes.add("rack_01")
        engine.cycle(START + 10)
        self.assertTrue(any("predictions,node=rack_01 fresh=0i" in p for p in points))

    def test_egp_shares_only_measured_comparison_coverage(self):
        usage = dict(it_wh=30, cooling_wh=17, baseline_wh=20, comparison_cooling_wh=15,
                     observed_seconds=7200, comparison_seconds=3600)
        cost = operating_cost(usage, 2)
        self.assertAlmostEqual(cost["cost_egp"], 0.094)
        self.assertAlmostEqual(cost["cooling_cost_egp"], 0.034)
        self.assertAlmostEqual(cost["saved_pct"], 25)
        self.assertAlmostEqual(cost["saved_egp"], 0.01)
        self.assertAlmostEqual(cost["saved_egp_month"], 7.2)
        usage.update(comparison_cooling_wh=25, comparison_seconds=20)
        cost = operating_cost(usage, 2)
        self.assertLess(cost["saved_egp"], 0)
        self.assertNotIn("saved_egp_month", cost)
        self.assertNotIn("cost_egp", operating_cost(usage, 0))


if __name__ == "__main__":
    unittest.main()
