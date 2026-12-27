"""Look at the learning, start it again, or go back to the previous learning.

Use 04 Demo / AI Learning.cmd, or with Docker:
  docker compose ... exec predict python retrain.py status
  docker compose ... exec predict python retrain.py learn rack_02
  docker compose ... exec predict python retrain.py undo rack_02

The service finds the request within about 10 seconds. The rack must be sending readings.
"""
import json
import os
from pathlib import Path
import re
import sys
import time

FOLDER = Path(os.getenv("MODEL_DIR", "/data"))


def status():
    models = [p for p in sorted(FOLDER.glob("rack_*.json")) if not p.name.endswith(".previous.json")]
    for path in models:
        samples = json.loads(path.read_text(encoding="utf-8"))["samples"]
        speeds = sorted({int(row[-1] // 10) * 10 for row in samples})
        age = (time.time() - path.stat().st_mtime) / 3600
        print(f"{path.stem}: learned from {len(samples)} healthy minutes, fan speeds {speeds} %, {age:.1f} hours ago")
    if not models:
        print("Nothing learned yet. The service learns by itself while the racks run healthy.")
    for path in sorted(FOLDER.glob("rack_*.learn")):
        print(f"{path.stem}: a new learning was requested")


def main():
    global FOLDER
    args = sys.argv[1:]
    if args[:1] == ["--windows-live"]:
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        from state_paths import state_directory

        FOLDER = state_directory() / "live" / "native-state" / "predict-models"
        args = args[1:]
    action = args[0] if args else "status"
    if action == "status":
        return status()
    node = args[1] if len(args) > 1 else ""
    if action not in ("learn", "undo") or not re.fullmatch(r"rack_[0-9]{2,}", node):
        sys.exit(__doc__)
    if action == "undo" and not (FOLDER / f"{node}.previous.json").is_file():
        sys.exit(f"{node} has no previous learning to go back to.")
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / f"{node}.{action}").write_text("", encoding="utf-8")
    print(f"{node}: request saved. " + ("Keep the rack healthy while it learns." if action == "learn"
                                         else "The previous learning will be used again."))


if __name__ == "__main__":
    main()
