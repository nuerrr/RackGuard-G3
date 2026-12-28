"""Supervised physical cooling comparison. Review docs/HANDOFF.md before use.

Three trials under the same conditions, each on the whole cooling system (every rack fan + both AC fans):
  fixed-high  every rack fan fixed at 100 %, AC at 100 %                 (ac_mode "full")
  fixed-low   every rack fan fixed at FIXED_LOW_FAN %, AC at AC_FIXED_LOW (ac_mode "low", 50 % by default)
  automatic   rack fans automatic, smart cooling on the AC               (ac_mode "smart")
Every rack gets the same heater duty in every trial, so each rack must be armed ("arm" on the rack) first.
Every measured sample must show the trial's speeds (fixed-high: all 100 %, fixed-low: all below 100 %), no backup
fan on and every AC fan above --ac-min-rpm; otherwise the trial stops as not comparable.
Run it WITHOUT ice: melting ice would change the conditions between trials. Keep the ice for the demo.

Energy uses the same sum as the backend's energy report (rules.py: cooling_w = every rack's fan_w + supply_w),
so the fixed-high average printed at the end is the FULL_COOLING_W value for backend.env.
"""
import argparse
import csv
import json
from math import isfinite
import os
from pathlib import Path
from threading import Event, Lock
import time

import paho.mqtt.client as mqtt

RACKS = ("rack_01", "rack_02")
HEAT_DUTY = 60
FIXED_LOW_FAN = 50            # % rack fan in "fixed-low"; the rack firmware never goes below its FAN_MIN_DUTY
LIMIT_C = 27.0
AC_MIN_RPM = 500              # set with --ac-min-rpm to the AC_ON_RPM measured for your fans
SETTLE_SECONDS = 5 * 60
MEASURE_SECONDS = 30 * 60
RACK_FIELDS = ("inlet_c", "outlet_c", "load_c", "heater_pwm", "fan_w", "fan_pwm", "sound_db")
POWER_FIELDS = ("supply_w", "supply_pwm")


def cooling_turns(power):
    """Every AC fan that is switched on must turn: from its run flag (fans without a speed wire) or its RPM."""
    units = [u for u in (1, 2) if power.get(f"ac{u}_on") == 1]
    return bool(units) and all(power[f"ac{u}_run"] == 1 if f"ac{u}_run" in power else
                               (power.get(f"ac{u}_rpm") or 0) >= AC_MIN_RPM for u in units)


TESTS = (                     # name, rack fan command, AC mode, speeds every measured sample must show
    ("fixed-high", {"fan_mode": "fixed", "fan_pwm": 100}, "full", "high"),
    ("fixed-low", {"fan_mode": "fixed", "fan_pwm": FIXED_LOW_FAN}, "low", "low"),
    ("automatic", {"fan_mode": "auto"}, "smart", None),
)


class Trial:
    def __init__(self, host, port=1883):
        self.latest = {}
        self.lock = Lock()
        self.connected = Event()
        self.request_id = int(time.time())
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="rackguard-supervised-energy")
        self.client.username_pw_set("admin", os.environ["ADMIN_PASS"])
        self.client.on_connect = self.on_connect
        self.client.on_disconnect = self.on_disconnect
        self.client.on_message = self.on_message
        self.client.connect(host, port, keepalive=10)
        self.client.loop_start()

    def on_connect(self, client, userdata, flags, reason, properties):
        if not reason.is_failure:
            client.subscribe([*((f"datacenter/{r}/telemetry", 1) for r in RACKS), ("datacenter/power/telemetry", 1)])
            self.connected.set()

    def on_disconnect(self, client, userdata, flags, reason, properties):
        with self.lock:
            self.latest.clear()
        self.connected.clear()

    def on_message(self, client, userdata, msg):
        node = msg.topic.split("/")[1]
        try:
            payload = json.loads(msg.payload)
            if isinstance(payload, dict) and not (msg.retain or payload.get("buffered") or payload.get("simulated")):
                with self.lock:
                    self.latest[node] = (time.monotonic(), payload)
        except (TypeError, ValueError):
            pass

    def data(self, node):
        with self.lock:
            sample = self.latest.get(node)
        if not self.connected.is_set() or not sample or time.monotonic() - sample[0] > 12:
            raise RuntimeError(f"Fresh live telemetry unavailable for {node}")
        return sample[1]

    def send(self, node, fields):
        if not self.connected.is_set():
            raise RuntimeError("Disconnected from MQTT")
        info = self.client.publish(f"datacenter/{node}/cmd", json.dumps(fields), qos=1)
        info.wait_for_publish(timeout=2)
        if not info.is_published():
            raise RuntimeError("Control request was not acknowledged by the broker")

    def rack(self, node, fields):
        sample = self.data(node)
        session, ts = sample.get("sess"), sample.get("ts")
        if type(session) is not int or type(ts) is not int or abs(time.time() - ts) > 15:
            raise RuntimeError(f"{node}: rack session and synchronized clock are required")
        self.request_id += 1
        self.send(node, dict(fields, sess=session, ts=int(time.time()), request_id=self.request_id))
        return self.request_id

    def safe_samples(self):
        racks = {node: self.data(node) for node in RACKS}
        power = self.data("power")
        for node, rack in racks.items():
            if any(type(rack.get(k)) not in (int, float) or not isfinite(rack[k]) for k in RACK_FIELDS):
                raise RuntimeError(f"{node}: incomplete rack measurements")
            problems = [why for why, bad in (
                ("sensor fault", rack.get("sensor_fault") != 0), ("not armed", not rack.get("heater_armed")),
                ("fan failed", rack.get("fan_failed") != 0), ("alarm state", rack.get("state") != 0),
                ("backup fan on (not comparable)", rack.get("backup_on") != 0),
                (f"inlet above {LIMIT_C} °C", rack["inlet_c"] > LIMIT_C), ("exhaust above 45 °C", rack["outlet_c"] > 45),
                ("heater plate at 80 °C", rack["load_c"] >= 80)) if bad]
            if problems:
                raise RuntimeError(f"{node}: {', '.join(problems)}")
        if any(type(power.get(k)) not in (int, float) or not isfinite(power[k]) for k in POWER_FIELDS):
            raise RuntimeError("Incomplete cooling measurements")
        if power.get("mains_ok") != 1 or power.get("sensor_fault") != 0 or not cooling_turns(power):
            raise RuntimeError("Cooling node check failed (mains, sensors or AC not turning)")
        return racks, power

    def phase(self, mode, fan, ac_mode, expect, duration, writer=None):
        self.send("central", {"ac_mode": ac_mode})
        end = time.monotonic() + duration
        prior = None
        results = []
        while time.monotonic() < end:
            self.safe_samples()
            requests = {node: self.rack(node, dict(fan, heater_pwm=HEAT_DUTY, workload=0)) for node in RACKS}
            for _ in range(4):
                time.sleep(1)
                racks, power = self.safe_samples()
                if all(racks[n].get("applied_seq") == requests[n] and racks[n].get("heater_pwm") == HEAT_DUTY
                       for n in RACKS):
                    break
            else:
                raise RuntimeError("A rack did not confirm the requested heater duty")
            if writer is not None:
                speeds = [racks[n]["fan_pwm"] for n in RACKS] + [power["supply_pwm"]]
                if (expect == "high" and min(speeds) < 100) or (expect == "low" and max(speeds) >= 100):
                    raise RuntimeError(f"{mode}: fan speeds {speeds} are not the trial's fixed speeds "
                                       "(an alarm or a missed command); this trial is not comparable")
                now = time.monotonic()
                row = {"trial": mode, "epoch_s": time.time(),
                       **{f"{n}_{k}": racks[n][k] for n in RACKS for k in RACK_FIELDS},
                       **{k: power[k] for k in POWER_FIELDS}}
                row["cooling_w"] = sum(racks[n]["fan_w"] for n in RACKS) + power["supply_w"]
                row["max_inlet_c"] = max(racks[n]["inlet_c"] for n in RACKS)
                writer.writerow(row)
                results.append((now, row))
                if prior is not None and now - prior > 8:
                    raise RuntimeError("Power sample gap exceeded eight seconds")
                prior = now
        return results

    def cooldown(self, ambient):
        for node in RACKS:
            self.rack(node, {"heater_pwm": 0, "fan_mode": "auto"})
        self.send("central", {"ac_mode": "full"})
        end = time.monotonic() + 20 * 60
        while time.monotonic() < end:
            racks = {node: self.data(node) for node in RACKS}
            if all(r["heater_pwm"] == 0 and abs(r["inlet_c"] - ambient) <= 1.0 for r in racks.values()):
                return
            time.sleep(2)
        raise RuntimeError("A rack did not return within 1 °C of the recorded ambient")

    def close(self):
        for node in RACKS:
            try:
                self.rack(node, {"heater_pwm": 0, "disarm": 1, "fan_mode": "auto"})
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"{node}: emergency OFF could not be confirmed: {exc}. Rack heat lease expires locally.")
        try:
            self.send("central", {"ac_mode": "smart"})
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Automatic cooling restore not confirmed: {exc}")
        finally:
            self.client.disconnect()
            self.client.loop_stop()


def integral(samples, field):
    return sum((b[0] - a[0]) * (a[1][field] + b[1][field]) / 7200 for a, b in zip(samples, samples[1:]))


def live_stack(folder):
    """Port and admin login of the team's live setup, read from its private .env (never printed)."""
    env = dict(line.split("=", 1) for line in (folder / ".env").read_text(encoding="utf-8").splitlines()
               if "=" in line and not line.startswith("#"))
    if env.get("RACKGUARD_MODE") != "live":
        raise SystemExit("This folder is not the live setup. Run START-LIVE.cmd once first.")
    return int(env["MQTT_HOST_PORT"]), env["LIVE_ADMIN_PASS"]


def save_settings(folder, values):
    """Write FULL_COOLING_W and PRICE_PER_KWH into the live .env. Every other line stays as it is."""
    path = folder / ".env"
    lines = path.read_text(encoding="utf-8").splitlines()
    for key, value in values.items():
        lines = [line for line in lines if not line.startswith(key + "=")] + [f"{key}={value}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    global AC_MIN_RPM
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", required=True, help="Live hardware MQTT broker")
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--live-stack", type=Path, help="Folder of the live setup: read its port and login, save the result")
    parser.add_argument("--price-egp", type=float, help="Electricity price in EGP per kWh, saved with the result")
    parser.add_argument("--settle-min", type=float, default=SETTLE_SECONDS / 60, help="Minutes before measuring starts")
    parser.add_argument("--measure-min", type=float, default=MEASURE_SECONDS / 60, help="Measured minutes per trial")
    parser.add_argument("--skip-fixed-low", action="store_true", help="Only compare fixed-high with automatic")
    parser.add_argument("--ambient-c", required=True, type=float)
    parser.add_argument("--output", required=True, type=Path, help="New CSV for this supervised run")
    parser.add_argument("--trial", choices=[t[0] for t in TESTS],
                        help="Run one trial after an earlier safety abort")
    parser.add_argument("--confirm-supervision", action="store_true", required=True)
    parser.add_argument("--confirm-no-ice", action="store_true", required=True,
                        help="Confirms no ice is in the duct (ice changes the conditions between trials)")
    parser.add_argument("--ac-min-rpm", type=int, default=AC_MIN_RPM,
                        help="Lowest AC fan RPM accepted as running (use the AC_ON_RPM measured for your fans)")
    args = parser.parse_args()
    AC_MIN_RPM = args.ac_min_rpm
    if not 15 <= args.ambient_c < LIMIT_C:
        parser.error("Ambient must be within the planned range and below the inlet limit")
    if not (args.settle_min >= 1 and args.measure_min >= 5):
        parser.error("Settle for at least 1 minute and measure for at least 5 minutes")
    if args.price_egp is not None and not 0 < args.price_egp < 20:
        parser.error("Give the electricity price in EGP per kWh, for example 2.5")
    if args.live_stack:
        args.port, os.environ["ADMIN_PASS"] = live_stack(args.live_stack)
    trial = Trial(args.host, args.port)
    summary = {}
    try:
        for _ in range(18):
            time.sleep(1)
            try:
                trial.safe_samples()
                break
            except RuntimeError:
                continue
        else:
            raise RuntimeError("A rack is not armed, or fresh and safe data did not arrive")
        fields = ("trial", "epoch_s", *(f"{n}_{k}" for n in RACKS for k in RACK_FIELDS), *POWER_FIELDS,
                  "cooling_w", "max_inlet_c")
        with args.output.open("x", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            for name, fan, ac, expect in TESTS:
                if (args.trial and name != args.trial) or (args.skip_fixed_low and name == "fixed-low"):
                    continue
                trial.cooldown(args.ambient_c)
                trial.phase(name, fan, ac, expect, args.settle_min * 60)
                samples = trial.phase(name, fan, ac, expect, args.measure_min * 60, writer)
                file.flush()
                if len(samples) < 2:
                    raise RuntimeError("Insufficient measurements")
                hours = (samples[-1][0] - samples[0][0]) / 3600
                cooling_wh = integral(samples, "cooling_w")
                max_inlet = max(row["max_inlet_c"] for _, row in samples)
                summary[name] = (cooling_wh, cooling_wh / hours, max_inlet)
                parts = ", ".join(f"{n} fan {integral(samples, f'{n}_fan_w'):.3f} Wh" for n in RACKS)
                print(f"{name}: cooling {cooling_wh:.3f} Wh (average {cooling_wh / hours:.2f} W; {parts}, "
                      f"AC fans {integral(samples, 'supply_w'):.3f} Wh), hottest inlet {max_inlet:.2f} °C")
    finally:
        trial.close()
    if "fixed-high" in summary:
        print(f"FULL_COOLING_W={summary['fixed-high'][1]:.2f}   (put this line in backend.env)")
    if "fixed-high" in summary and "automatic" in summary:
        # average power, so two trials of slightly different length still compare fairly
        high, auto = summary["fixed-high"][1], summary["automatic"][1]
        print(f"Automatic vs fixed-high: {100 * (high - auto) / high:+.1f} % cooling energy, "
              f"hottest inlet {summary['automatic'][2]:.2f} °C (must stay under {LIMIT_C} °C)")
        print(f"Measured {args.measure_min:g} minutes per trial on the model. Say this next to the number.")
        if args.price_egp:
            month = (high - auto) * 24 * 30 / 1000
            print(f"At {args.price_egp:g} EGP per kWh: {month * args.price_egp:+.2f} EGP per month for this small model.")
    if args.live_stack and "fixed-high" in summary:
        values = {"FULL_COOLING_W": f"{summary['fixed-high'][1]:.2f}"}
        if args.price_egp:
            values["PRICE_PER_KWH"] = f"{args.price_egp:g}"
        save_settings(args.live_stack, values)
        print("Saved. Restart the live system once, then the app shows the savings.")
    if "fixed-low" in summary and "automatic" in summary:
        print(f"Fixed-low hottest inlet {summary['fixed-low'][2]:.2f} °C vs automatic {summary['automatic'][2]:.2f} °C "
              f"at {summary['fixed-low'][0]:.3f} vs {summary['automatic'][0]:.3f} Wh")


if __name__ == "__main__":
    main()
