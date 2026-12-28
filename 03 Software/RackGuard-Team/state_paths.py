"""Keep Windows session data outside the folder shared with the team."""

import argparse
import hashlib
import os
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[2]
SCENARIOS = ("normal", "fan-rack2", "ac1-fault", "main-door", "offline-rack2", "hot-rack2")


def state_directory():
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    project_id = hashlib.sha256(os.fsencode(os.path.normcase(PROJECT))).hexdigest()[:12]
    return local / "RackGuard G3" / project_id


def scenario_path():
    return state_directory() / "phone-scenario.txt"


def telegram_settings_path():
    return state_directory() / "telegram.env"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--set-scenario", choices=SCENARIOS)
    action.add_argument("--show-scenario", action="store_true")
    action.add_argument("--live-dir", action="store_true")
    args = parser.parse_args()
    if args.live_dir:
        print(state_directory() / "live")
        raise SystemExit(0)
    path = scenario_path()
    if args.set_scenario:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{args.set_scenario}\n", encoding="ascii")
    elif path.is_file():
        print(f"Current scenario: {path.read_text(encoding='ascii').strip()}")
