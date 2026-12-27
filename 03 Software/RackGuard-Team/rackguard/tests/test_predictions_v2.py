"""Synthetic tests for AI version 2: fast rise, forecast, learning progress and learning again."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend/predict"))

import test_predictions as old
import predict as v2

START = old.START


Source = old.Source


def sample(second, **changes):
    row = old.rack(second // 60, **changes)
    row["t"] = START + second
    return row


class VersionTwoTests(unittest.TestCase):
    def start(self, folder=None, **policy):
        if folder is None:
            temporary = tempfile.TemporaryDirectory()
            self.addCleanup(temporary.cleanup)
            folder = temporary.name
        self.source, self.messages, self.points = Source(), [], []
        self.source.readings["rack_02"] = [old.rack(minute) for minute in range(-70, 0)]
        return v2.Predictor(self.source, lambda p: self.points.append(p.to_line_protocol()), self.messages.append,
                            Path(folder), "simulation/test", v2.Policy(**dict(dict(learn_minutes=60), **policy)))

    def heat(self, engine, rate, seconds, start=24.5, **changes):
        for second in range(0, seconds, 10):
            self.source.readings["rack_02"].append(sample(second, inlet_c=start + rate * second / 60, **changes))
            engine.cycle(START + second + 1)

    def test_fast_rise_during_a_fan_fault_warns_before_27(self):
        engine = self.start()
        self.heat(engine, 1.0, 140, fan_failed=1, state=1, backup_on=1, fan_rpm=0)          # 26.7 C at the end
        warnings = [m for m in self.messages if "rising fast" in m]
        self.assertEqual(len(warnings), 1)
        self.assertIn("Rack 2", warnings[0])
        self.assertIn("The main fan has stopped", warnings[0])

    def test_reaching_27_is_not_reported_as_cleared(self):
        engine = self.start()
        self.heat(engine, 1.0, 240, fan_failed=1, state=1, backup_on=1, fan_rpm=0)
        self.assertEqual(sum("reached 27" in m for m in self.messages), 1)
        self.assertFalse(any("cleared" in m for m in self.messages))
        self.assertTrue(any("kind=rapid_rise" in p and "lead_time_min=" in p for p in self.points))

    def test_a_faulty_sensor_gives_no_temperature_warning(self):
        engine = self.start()
        self.heat(engine, 1.0, 140, sensor_fault=1)
        self.assertEqual(self.messages, [])

    def test_forecast_is_saved_in_the_future_and_checked(self):
        engine = self.start()
        self.heat(engine, 0.0, 600)
        lines = [p for p in self.points if p.startswith("forecast,node=rack_02")]
        self.assertTrue(lines)
        self.assertEqual(int(lines[0].split()[-1]) // 10**9, START + v2.HORIZON_MIN * 60)
        last = [p for p in self.points if "forecast_error_c=" in p][-1]
        self.assertLess(float(last.split("forecast_error_c=")[1].split(",")[0]), 0.2)

    def test_learning_progress_is_reported(self):
        engine = self.start(learn_minutes=90)
        self.heat(engine, 0.0, 20)
        self.assertTrue(any("learn_minutes=71i" in p and "learn_needed=90i" in p and "learn_speeds=3i" in p for p in self.points))

    def test_learn_again_and_undo(self):
        engine = self.start()
        self.heat(engine, 0.0, 20)
        model = engine.directory / "rack_02.json"
        first = model.read_text(encoding="utf-8")

        def ask(*words):
            return subprocess.run([sys.executable, str(ROOT / "backend/predict/retrain.py"), *words],
                                  env={"MODEL_DIR": str(engine.directory), "PYTHONIOENCODING": "utf-8"}, capture_output=True, text=True)

        self.assertIn("learned from", ask("status").stdout)
        self.assertNotEqual(ask("learn", "../rack").returncode, 0)
        self.assertEqual(ask("learn", "rack_02").returncode, 0)
        self.source.readings["rack_02"].append(sample(30))
        engine.cycle(START + 31)
        self.assertFalse(model.exists())                    # old minutes are not used for the new learning
        self.assertIn("model_ready=0i", self.points[-1] if "model_ready" in self.points[-1] else
                      [p for p in self.points if "model_ready" in p][-1])
        self.assertEqual(ask("undo", "rack_02").returncode, 0)
        self.source.readings["rack_02"].append(sample(40))
        engine.cycle(START + 41)
        self.assertEqual(model.read_text(encoding="utf-8"), first)
        self.assertIn("rack_02", engine.models)

    def test_a_fan_speed_that_was_never_learned_is_not_called_unusual(self):
        engine = self.start()
        for second in range(0, 400, 10):
            self.source.readings["rack_02"].append(sample(second, fan_pwm=95, fan_rpm=2185, fan_w=2.6, sound_db=66))
            engine.cycle(START + second + 1)
        self.assertEqual(self.messages, [])
        self.assertTrue(any("outside_learning=1i" in p for p in self.points))


if __name__ == "__main__":
    unittest.main()
