"""Exercise the standalone RackGuard simulation broker using four MQTT node identities."""
import argparse
import json
from pathlib import Path
import secrets
import time
from collections import deque

import paho.mqtt.client as mqtt
from simulation_stack import settings

BROKER = "127.0.0.1"
PORT = 11883
USERS = {"rack_01": "rack01", "rack_02": "rack02", "power": "power01", "room": "room01"}
SCENARIOS = (
    "normal", "hot-rack1", "hot-rack2", "fan-rack2", "both-fans-rack2", "ac1-fault",
    "ac1-stop", "both-ac-fault", "both-ac-stop", "weak-cooling", "sound-rack2",
    "overload-rack1", "mains", "front-door", "rear-door", "main-door", "offline-rack2",
)


class Node:
    def __init__(self, name, password):
        self.name = name
        self.topic = f"datacenter/{name}"
        self.boot = secrets.randbits(32)
        self.session = 0
        self.sequence = 0
        self.stale = 0
        self.backup_command = False
        self.heater_cap = 80
        self.active_units = (1, 0)
        self.supply_duty = 100
        self.history = deque(maxlen=360)
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, f"simulation-{name}", clean_session=True)
        self.client.username_pw_set(USERS[name], password)
        self.client.will_set(f"{self.topic}/status", "offline", qos=1, retain=True)
        self.client.on_connect = self.connected
        self.client.on_message = self.command

    def connected(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            raise RuntimeError(f"{self.name}: connection was refused")
        self.session = secrets.randbits(32)
        client.publish(f"{self.topic}/status", "online", qos=1, retain=True)
        client.subscribe(f"{self.topic}/cmd", qos=1)

    def command(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
            if not isinstance(data, dict):
                return
            ts = data.get("ts", int(time.time()))
            if (msg.retain or data.get("sess") != self.session or type(ts) is not int
                    or abs(time.time() - ts) > 30):
                self.stale += 1
                return
            if self.name == "power" and "ac_on" in data:
                units, pwm = data["ac_on"], data.get("supply_pwm")
                if units in ([1, 0], [0, 1], [1, 1]) and type(pwm) is int:
                    self.active_units = tuple(units)
                    self.supply_duty = max(40, min(pwm, 100))
            if self.name.startswith("rack_"):
                if "backup_fan" in data:
                    self.backup_command = data["backup_fan"] == 1
                if data.get("mains_ok") in (0, 1):
                    self.heater_cap = 80 if data["mains_ok"] else 30
        except (TypeError, ValueError):
            return

    def start(self):
        self.client.connect(BROKER, PORT, keepalive=12)
        self.client.loop_start()

    def stop(self):
        if self.client.is_connected():
            status = self.client.publish(f"{self.topic}/status", "offline", qos=1, retain=True)
            status.wait_for_publish(2)
        self.client.disconnect()
        self.client.loop_stop()

    def sample(self, scenario):
        self.sequence += 1
        payload = {
            "node": self.name.upper(), "simulated": True, "boot": self.boot, "seq": self.sequence,
            "sess": self.session, "ts": int(time.time()), "stale_cmds": self.stale, "rssi_dbm": -59,
        }
        if self.name == "power":
            fault = (scenario in ("ac1-fault", "both-ac-fault"), scenario == "both-ac-fault")
            stopped = (scenario in ("ac1-stop", "both-ac-stop"), scenario == "both-ac-stop")
            on1, on2 = self.active_units
            rpm1, rpm2 = (int(19 * self.supply_duty * on * (not stop))
                          for on, stop in zip(self.active_units, stopped))
            w1, w2 = (round(0.5 + rpm / 1000, 2) if rpm else 0 for rpm in (rpm1, rpm2))
            delta = 0.4 if scenario == "weak-cooling" else 5.5
            payload.update(ac1_on=on1, ac2_on=on2, ac1_rpm=rpm1, ac2_rpm=rpm2, ac1_w=w1, ac2_w=w2,
                           ac1_alarm=int(fault[0]), ac2_alarm=int(fault[1]), supply_rpm=max(rpm1, rpm2),
                           supply_w=w1 + w2, supply_c=24 - delta, return_c=24, delta_c=delta,
                           supply_pwm=self.supply_duty, ac_state=int(bool(rpm1 or rpm2)) * (1 if delta < 3 else 2),
                           mains_ok=int(scenario != "mains"), sensor_fault=0)
        elif self.name == "room":
            payload.update(temperature_c=23.8, humidity_pct=46.1, door_open=scenario == "main-door",
                           sensor_ok=True)
        else:
            rack2 = self.name == "rack_02"
            failed = rack2 and scenario in ("fan-rack2", "both-fans-rack2")
            degraded = rack2 and scenario == "both-fans-rack2"
            hot = scenario in (("hot-rack2" if rack2 else "hot-rack1"), "weak-cooling")
            backup = failed or hot or self.backup_command
            inlet = 28.5 if hot else (23.9 if rack2 else 23.4)
            heater = 0 if degraded else min(60, self.heater_cap)
            heat_w = round(14.4 * heater / 100, 2)
            fan_w = 2.5 if backup else 1.0
            sound = rack2 and scenario == "sound-rack2"
            front, rear = not rack2 and scenario == "front-door", not rack2 and scenario == "rear-door"
            payload.update(inlet_c=inlet, outlet_c=inlet + 5, load_c=38 if heater else 30, hum=43.2,
                           state=2 if degraded else int(failed or hot), fan_auto=1, fan_pwm=100 if backup else 48,
                           fan_rpm=0 if failed else 1200, fan_failed=int(failed), backup_on=int(backup),
                           backup_failed=int(degraded), backup_rpm=1600 if backup and not degraded else 0,
                           heater_pwm=heater, heater_armed=1, heater_w=heat_w, fan_w=fan_w,
                           power_w=26 if not rack2 and scenario == "overload-rack1" else heat_w + fan_w,
                           sound_db=59 if sound else 54, sound_dev_db=5 if sound else 0,
                           hf_db=43 if sound else 32, hf_dev_db=11 if sound else 0,
                           tone_hz=140, tone_expected_hz=140, sound_abnormal=int(sound), sound_cause=2 if sound else 0,
                           door_front=int(front), door_rear=int(rear), door=int(front or rear), sensor_fault=0, learning=0,
                           band_63=40, band_125=64, band_250=50, band_500=39, band_1k=38,
                           band_2k=43 if sound else 32, band_4k=42 if sound else 31, band_8k=25)
        return payload

    def publish(self, scenario, offline):
        payload = self.sample(scenario)
        if offline or not self.client.is_connected():
            self.history.append(dict(payload, buffered=1))
            return
        while self.history:
            if not self.send(self.history[0]):
                return
            self.history.popleft()
        self.send(payload)

    def send(self, payload):
        info = self.client.publish(f"{self.topic}/telemetry", json.dumps(payload), qos=1)
        return info.rc == mqtt.MQTT_ERR_SUCCESS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS, default="normal")
    parser.add_argument("--scenario-file", type=Path, help="Text file containing the active scenario name")
    parser.add_argument("--seconds", type=float, default=0, help="Exit after this many seconds; 0 keeps running")
    parser.add_argument("--stack", type=Path, required=True, help="Path prepared by simulation_stack.py")
    args = parser.parse_args()
    env = settings(args.stack)
    if env.get("RACKGUARD_MODE") != "simulation":
        parser.error("The stack must have been prepared for simulation.")
    nodes = {name: Node(name, env[f"SIM_{user.upper()}_PASS"]) for name, user in USERS.items()}
    deadline = time.monotonic() + args.seconds if args.seconds > 0 else float("inf")
    prior = None
    try:
        for node in nodes.values():
            node.start()
        while time.monotonic() < deadline:
            scenario = args.scenario_file.read_text(encoding="utf-8-sig").strip() if args.scenario_file else args.scenario
            if scenario not in SCENARIOS:
                scenario = prior or args.scenario
            if scenario != prior:
                print(f"SIMULATION: {scenario}", flush=True)
                if scenario == "offline-rack2":
                    nodes["rack_02"].stop()
                elif prior == "offline-rack2":
                    nodes["rack_02"].start()
                prior = scenario
            for name, node in nodes.items():
                node.publish(scenario, scenario == "offline-rack2" and name == "rack_02")
            time.sleep(1)
    finally:
        for node in nodes.values():
            node.stop()


if __name__ == "__main__":
    main()
