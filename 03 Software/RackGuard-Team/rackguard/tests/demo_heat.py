"""Plays the servers' heat for the live demo. Someone must stay beside the heaters.

Rack 1 stays at a normal load. Rack 2 can get busy, which starts the demo story. Type `arm` in both racks' Serial
Monitors first. The racks still protect themselves: a fault, 27 C at the inlet or a lost connection cuts the heat, and it
stays off until someone types `arm` again. Closing this window switches the heat off within 15 seconds.

Keys:  1 normal load   2 Rack 2 gets busy   + / - busier or less busy   0 heat off   Q stop
"""
import argparse
from collections import deque
import json
from pathlib import Path
from threading import Lock
import time

import paho.mqtt.client as mqtt

from three_way_test import live_stack

RACKS = ("rack_01", "rack_02")
BUSY = "rack_02"
MAX_DUTY = 80                       # same limit as HEATER_MAX in the rack firmware
RENEW_S = 5                         # well inside the rack's 15 s heat lease
READY = (23.5, 24.8)                # Rack 2 inlet before the demo starts
GOOD_RISE = (0.8, 1.6)              # C per minute after Rack 2 gets busy


def rise(samples):
    """C per minute over the last 45 seconds or so, None until there is enough to say."""
    if len(samples) < 2 or samples[-1][0] - samples[0][0] < 25:
        return None
    return 60 * (samples[-1][1] - samples[0][1]) / (samples[-1][0] - samples[0][0])


def advice(mode, inlet, speed, armed, slope, seconds):
    """One line that says what to do now."""
    if not all(armed.values()):
        return "NOT ARMED: type  arm  in the Serial Monitor of " + ", ".join(r for r in RACKS if not armed[r])
    if inlet is None or speed is None:
        return "Waiting for Rack 2 and the cooling node"
    if mode == "normal":
        if inlet < READY[0]:
            return "WARMING UP: Rack 2 must reach 23.5 C before you start"
        if inlet > READY[1]:
            return "TOO WARM: press 0, wait for 24 C, then press 1"
        if speed >= 100:
            return "WAIT: cooling is still at full speed"
        return "READY: start the demo, then press 2"
    if mode == "busy" and slope is not None and seconds >= 40:
        if slope < GOOD_RISE[0]:
            return "TOO SLOW: press + (note the setting for the demo)"
        if slope > GOOD_RISE[1]:
            return "TOO FAST: press - (note the setting for the demo)"
        return "GOOD SPEED: keep this setting for the demo"
    return ""


class DemoHeat:
    def __init__(self, client, normal, busy):
        self.client, self.normal, self.busy = client, normal, busy
        self.mode, self.changed = "normal", time.time()
        self.latest, self.lock = {}, Lock()
        self.trend = deque(maxlen=60)
        self.request_id = int(time.time())
        client.on_message = self.on_message

    def on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
        except ValueError:
            return
        if not isinstance(data, dict) or msg.retain or data.get("buffered") or data.get("simulated"):
            return
        node = msg.topic.split("/")[1]
        with self.lock:
            self.latest[node] = (time.time(), data)
            if node == BUSY and isinstance(data.get("inlet_c"), (int, float)):
                self.trend.append((time.time(), data["inlet_c"]))

    def fresh(self, node):
        with self.lock:
            at, data = self.latest.get(node, (0, None))
        return data if time.time() - at <= 12 else None

    def duty(self, rack):
        return 0 if self.mode == "off" else self.busy if self.mode == "busy" and rack == BUSY else self.normal

    def send(self, rack, duty, **extra):
        data = self.fresh(rack)
        if data is None or type(data.get("sess")) is not int:
            return False
        self.request_id += 1
        body = dict(heater_pwm=duty, workload=0, sess=data["sess"], ts=int(time.time()), request_id=self.request_id, **extra)
        self.client.publish(f"datacenter/{rack}/cmd", json.dumps(body), qos=1)
        return True

    def key(self, key):
        modes = {"0": "off", "1": "normal", "2": "busy"}
        if key in modes and self.mode != modes[key]:
            self.mode, self.changed = modes[key], time.time()
        elif key in "+=":
            self.busy = min(MAX_DUTY, self.busy + 5)
        elif key == "-":
            self.busy = max(self.normal, self.busy - 5)

    def step(self):
        """Renew the heat and return one status line. A rack that disarmed itself gets no heat request."""
        nodes = {r: self.fresh(r) for r in RACKS}
        armed = {r: bool(nodes[r] and nodes[r].get("heater_armed")) for r in RACKS}
        for rack in RACKS:
            if nodes[rack]:
                self.send(rack, self.duty(rack) if armed[rack] else 0)      # 0 also lets the rack accept `arm` again
        now, seconds = time.time(), time.time() - self.changed
        with self.lock:
            slope = rise([s for s in self.trend if s[0] >= max(now - 50, self.changed + 10)])
        power = self.fresh("power") or {}
        inlet = [(nodes[r] or {}).get("inlet_c") for r in RACKS]
        show = [f"{v:4.1f}" if isinstance(v, (int, float)) else " -- " for v in inlet]
        rate = f"{slope:+.1f}" if slope is not None else " -- "
        return (f"{time.strftime('%H:%M:%S')}  Rack 1 {show[0]} C   Rack 2 {show[1]} C  {rate} C/min   "
                f"cooling {power.get('supply_pwm', '--')} %   {self.mode} (busy = {self.busy} %)   "
                + advice(self.mode, inlet[1], power.get("supply_pwm"), armed, slope, seconds))

    def stop(self):
        for rack in RACKS:
            self.send(rack, 0, disarm=1)


def pressed():
    try:
        import msvcrt
    except ImportError:
        return ""
    return msvcrt.getwch().lower() if msvcrt.kbhit() else ""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live-stack", type=Path, required=True, help="Folder of the live setup")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--normal", type=int, default=30, help="heat of a normal load in %%")
    parser.add_argument("--busy", type=int, default=60, help="heat when Rack 2 gets busy in %%")
    parser.add_argument("--confirm-supervision", action="store_true", required=True,
                        help="someone stays beside the heaters, and the guard, cutoff and fuse are fitted")
    args = parser.parse_args()
    if not 5 <= args.normal <= args.busy <= MAX_DUTY:
        parser.error(f"Use 5 <= normal <= busy <= {MAX_DUTY}")
    port, password = live_stack(args.live_stack)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="rackguard-demo-heat")
    client.username_pw_set("admin", password)
    topics = [(f"datacenter/{n}/telemetry", 1) for n in (*RACKS, "power")]
    client.on_connect = lambda c, u, f, reason, p: None if reason.is_failure else c.subscribe(topics)
    heat = DemoHeat(client, args.normal, args.busy)
    client.connect(args.host, port, keepalive=10)
    client.loop_start()
    print(__doc__)
    due = 0.0
    try:
        while True:
            key = pressed()
            if key == "q":
                break
            if key:
                heat.key(key)
                due = 0.0
            if time.time() >= due:
                due = time.time() + RENEW_S
                print(heat.step(), flush=True)
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        heat.stop()
        time.sleep(0.5)
        client.disconnect()
        client.loop_stop()
        print("Heat off requested. The racks also switch it off by themselves within 15 seconds.")


if __name__ == "__main__":
    main()
