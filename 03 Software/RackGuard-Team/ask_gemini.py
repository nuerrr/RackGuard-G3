"""Read Rack 1 USB measurements and ask Gemini from the Windows host."""

import csv
from datetime import datetime
import io
import json
import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk

import requests
from state_paths import state_directory, telegram_settings_path

QUESTION = "What is Rack 1's inlet temperature and when was it measured?"
SYSTEM = """You answer questions about a tabletop data center. Use only the timestamped
Rack 1 USB sample and the written procedure tool. Reply in the question's language.
Include measurement time and units. Door flags 1 and 0 mean open and closed.
Zero RPM alone does not diagnose a failed fan. Missing fields are unknown.
You have no equipment controls. Never invent a reading or an alert."""
FIELDS = {
    "inlet_c", "outlet_c", "fan_rpm", "fan_w", "door_front", "door_rear",
    "sensor_fault", "fan_failed", "backup_on", "sound_abnormal",
}


def settings(path):
    return dict(
        line.split("=", 1)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip() and not line.startswith("#")
    )


def read_sample(profile):
    bucket = json.dumps(profile.get("INFLUX_BUCKET") or "serverroom")
    query = (
        f"from(bucket:{bucket}) |> range(start:-25s) "
        '|> filter(fn:(r)=>r._measurement=="telemetry" and r.node=="rack_01" '
        'and r.source=="usb_bench") |> last()'
    )
    port = int(profile["INFLUX_HOST_PORT"])
    with requests.Session() as session:
        session.trust_env = False
        response = session.post(
            f"http://127.0.0.1:{port}/api/v2/query",
            params={"org": "zewail"},
            json={"query": query, "type": "flux", "dialect": {"annotations": []}},
            headers={"Authorization": "Token " + profile["INFLUX_TOKEN"]},
            timeout=3,
        )
        response.raise_for_status()
    rows = [
        row for row in csv.DictReader(io.StringIO(response.text))
        if row.get("_time") and row.get("_field") in FIELDS
    ]
    if not rows:
        return {"rack_01": "No fresh USB data within 25 seconds."}
    timestamp = max(row["_time"] for row in rows)
    readings = {row["_field"]: row["_value"] for row in rows if row["_time"] == timestamp}
    measured = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone()
    return {"rack_01": readings, "measurement_time": measured.isoformat(timespec="seconds")}


def main():
    profile_path = state_directory() / "live" / ".env"
    if not profile_path.exists() or not telegram_settings_path().exists():
        sys.exit("Start Live USB and configure the private Gemini key first.")
    profile = settings(profile_path)
    if profile.get("RACKGUARD_MODE") != "live":
        sys.exit("This demo needs a Live profile.")
    private = settings(telegram_settings_path())
    if private.get("AI_PROVIDER") != "gemini" or not private.get("AI_API_KEY"):
        sys.exit("Run Configure Gemini Key.cmd first.")
    os.environ.update(
        AI_PROVIDER="gemini",
        AI_API_KEY=private["AI_API_KEY"],
        AI_MODEL=private.get("AI_MODEL") or "gemini-flash-lite-latest",
    )
    sys.path.insert(0, str(Path(__file__).resolve().parent / "rackguard/backend/rules"))
    import agent
    import procedures

    agent.TOOLS = [tool for tool in agent.TOOLS if tool[0] == "get_procedure"]
    agent.SYSTEM = SYSTEM

    root = tk.Tk()
    root.title("RackGuard | Ask Gemini")
    frame = ttk.Frame(root, padding=22)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Ask Gemini about Rack 1", font=("Segoe UI", 18, "bold")).pack(anchor="w")
    ttk.Label(
        frame,
        text="Your question and any fresh Rack 1 USB readings are sent to Google.",
    ).pack(anchor="w", pady=6)
    entry = ttk.Entry(frame, width=72, font=("Segoe UI", 11))
    entry.pack(fill="x", pady=6)
    entry.insert(0, QUESTION)
    result = queue.Queue()

    def run(event=None):
        question = entry.get().strip()
        if not question or button.instate(["disabled"]):
            return
        button.state(["disabled"])
        output.delete("1.0", "end")
        output.insert("end", "Waiting for Gemini…")

        def work():
            try:
                sample = read_sample(profile)
                context = json.dumps(sample) + "\nQuestion: " + question[:1000]
                reply, _ = agent.ask(context, ["viewer"], {"get_procedure": procedures.find})
                result.put(reply)
            except requests.RequestException:
                result.put("Could not read live data. Check the Live USB window.")
            except Exception:
                result.put("Could not complete the question. Check the connection and try again.")

        def poll():
            if result.empty():
                root.after(100, poll)
                return
            output.delete("1.0", "end")
            output.insert("end", result.get_nowait())
            button.state(["!disabled"])

        threading.Thread(target=work, daemon=True).start()
        root.after(100, poll)

    button = ttk.Button(frame, text="Ask Gemini", command=run)
    button.pack(anchor="e", pady=6)
    output = tk.Text(frame, height=10, width=64, wrap="word", font=("Segoe UI", 12), padx=10, pady=10)
    output.pack(fill="both", expand=True)
    root.bind("<Return>", run)
    entry.focus_set()
    root.mainloop()


if __name__ == "__main__":
    main()
