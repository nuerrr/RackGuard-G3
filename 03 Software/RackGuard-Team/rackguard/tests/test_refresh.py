"""An existing live setup must run the project's newest code and keep its logins and learning."""
from pathlib import Path
import sys
import tempfile
import unittest

TEAM = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(TEAM), str(TEAM / "rackguard/tests")]
import simulation_stack
import team_start


class RefreshTest(unittest.TestCase):
    def test_old_live_setup_gets_new_code_and_keeps_private_data(self):
        with tempfile.TemporaryDirectory() as folder:
            stack = Path(folder) / "live"
            simulation_stack.prepare(stack, "live")
            env = (stack / ".env").read_text()
            acl = (stack / "mosquitto/acl").read_text()
            (stack / "mosquitto/passwd").write_text("private")
            (stack / "native-state/predict-models").mkdir(parents=True)
            (stack / "native-state/predict-models/rack_01.json").write_text("learned")
            (stack / "rules/rules.py").write_text("old")
            (stack / "predict/predict.py").write_text("old")
            team_start.refresh_code(stack, "live")
            backend = TEAM / "rackguard/backend"
            for name in ("rules/rules.py", "predict/predict.py", "bridge/bridge.py", "telemetry.py"):
                self.assertEqual((stack / name).read_bytes(), (backend / name).read_bytes(), name)
            self.assertEqual((stack / ".env").read_text(), env)
            self.assertEqual((stack / "mosquitto/acl").read_text(), acl)
            self.assertEqual((stack / "mosquitto/passwd").read_text(), "private")
            self.assertEqual((stack / "native-state/predict-models/rack_01.json").read_text(), "learned")


if __name__ == "__main__":
    unittest.main()
