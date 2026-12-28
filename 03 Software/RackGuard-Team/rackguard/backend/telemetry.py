"""Shared validation for the bridge and the rules service."""
import json
import os
import re

MODE = os.getenv("RACKGUARD_MODE", "live")
if MODE not in ("live", "simulation", "room", "room-test"):
    raise ValueError("Unknown RackGuard telemetry mode")
SIMULATION = MODE in ("simulation", "room-test")
ROOM_ONLY = MODE in ("room", "room-test")
NODE = re.compile(r"(?:rack_[0-9]{2,}|power|room)\Z")


def permitted_node(node):
    return node == "room" if ROOM_ONLY else bool(NODE.fullmatch(node))

FIELDS = {
    "inlet_c": (-10, 80), "outlet_c": (-10, 100), "load_c": (-10, 125),
    "hum": (0, 100), "fan_rpm": (0, 10000), "fan_pwm": (0, 100),
    "backup_rpm": (0, 10000), "heater_pwm": (0, 100), "heater_w": (0, 100),
    "fan_w": (0, 50), "power_w": (0, 150), "bus_v": (0, 30),
    "sound_db": (0, 200), "sound_dev_db": (-80, 80), "state": (0, 3),
    "hf_db": (0, 250), "hf_dev_db": (-80, 80), "tone_hz": (0, 8000),
    "tone_expected_hz": (0, 5000), "sound_cause": (0, 3),
    **dict.fromkeys(
        ("band_63", "band_125", "band_250", "band_500", "band_1k", "band_2k", "band_4k", "band_8k"),
        (0, 250),
    ),
    "supply_rpm": (0, 10000), "supply_v": (0, 30), "supply_a": (0, 5),
    "supply_w": (0, 60), "supply_c": (-10, 80), "return_c": (-10, 80),
    "delta_c": (-40, 40), "ac_state": (0, 2), "supply_pwm": (0, 100),
    "ac1_rpm": (0, 10000), "ac2_rpm": (0, 10000), "ac1_w": (0, 60), "ac2_w": (0, 60),
    "ac1_ma": (-50, 5000), "ac2_ma": (-50, 5000), "fan_ma": (-50, 5000),
    "temp": (-10, 80), "temperature_c": (-10, 80), "temperature_max_c": (-10, 80),
    "humidity_pct": (0, 100), "rssi_dbm": (-120, 0),
    "buf_count": (0, 1000), "buf_dropped": (0, 10**9), "stale_cmds": (0, 10**9),
    "clock_offset_s": (-10**6, 10**6), "applied_seq": (0, 2**32 - 1),
    "queue_len": (0, 1000), "dropped": (0, 2**32 - 1), "samples": (0, 1000),
}
ENUMS = {"state", "ac_state", "sound_cause", "applied_seq"}
FLAGS = {
    "door", "door_front", "door_rear", "door_open", "main_door", "fan_failed", "backup_on",
    "backup_failed", "sound_abnormal", "learning", "fan_auto", "workload", "ac1_on", "ac2_on",
    "ac1_run", "ac2_run", "fan_run", "backup_run", "ac1_alarm", "ac2_alarm", "sensor_fault", "mains_ok", "buffered", "heater_armed", "sensor_ok",
}


def turning(data, run, rpm, minimum):
    """Is this fan turning? True, False, or None when the node did not say.
    Fans without a speed wire report only the run flag (judged from their measured current); others report RPM."""
    if data.get(run) in (0, 1):
        return data[run] == 1
    value = data.get(rpm)
    return None if value is None else value >= minimum


def object_payload(payload):
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def telemetry(payload, now):
    data = object_payload(payload)
    simulated = data.get("simulated", False)
    if type(simulated) is not bool or simulated != SIMULATION:
        raise ValueError("Telemetry mode does not match the backend")
    fields = {}
    for name, value in data.items():
        if name in FLAGS and type(value) in (int, bool) and value in (0, 1):
            fields[name] = int(value)
        elif name in FIELDS and type(value) in (int, float):
            low, high = FIELDS[name]
            if low <= value <= high and (name not in ENUMS or value == int(value)):
                fields[name] = value
    if not fields or fields.keys() == {"buffered"}:
        raise ValueError("No valid telemetry fields")
    for key in ("boot", "seq", "sess"):
        value = data.get(key)
        if type(value) is int and 0 <= value < 2**32:
            fields[key] = value
    timestamp = data.get("ts", data.get("timestamp"))
    if type(timestamp) is int and 1_700_000_000 < timestamp <= now + 300:
        fields["ts"] = timestamp
    return fields
