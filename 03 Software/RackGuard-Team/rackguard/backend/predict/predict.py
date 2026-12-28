"""RackGuard predictions, version 2. Reads stored telemetry and advises operators. It has no MQTT client,
so it can never switch a fan, a heater or the cooling.

Changes from version 1:
 1. rapid_rise warning: a fast temperature rise is found within about one minute. Temperature warnings now also
    work during a fan fault (before, they were off exactly then).
 2. The overheat forecast can warn from 24.5 C (was 25.5 C) if the trend is clear and is a new high.
 3. A check every 10 s (was 60 s). Slow warnings still need about 3 minutes of proof.
 4. The temperature expected in 5 minutes is saved (measurement "forecast") and later compared with the real one.
 5. Learning progress is reported, and retrain.py can start the learning again for one rack.
"""
from collections import deque
from dataclasses import dataclass, field
import json
import logging
import math
import os
from pathlib import Path
import re
import time

from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS
import numpy as np
import requests
from sklearn.ensemble import IsolationForest

log = logging.getLogger("predict")
FEATURES = ("inlet_c", "outlet_c", "fan_rpm", "fan_w", "heater_w", "sound_db", "hf_db")
CORE = ("inlet_c", "outlet_c", "fan_w")            # a rack may lack the speed wire, heater meter or microphone, not these
FLAGS = ("state", "fan_failed", "backup_on", "learning", "sensor_fault")
RACK_FIELDS = FEATURES + FLAGS + ("fan_pwm", "hf_dev_db", "fan_run")
AC_FIELDS = ("delta_c", "supply_pwm", "supply_rpm", "ac1_on", "ac2_on", "sensor_fault", "ac1_run", "ac2_run")
FLOORS = dict(zip(FEATURES, (0.5, 0.5, 50, 0.1, 0.5, 1, 1)))
RACK_ID = re.compile(r"rack_[0-9]{2,}")
LIMIT_C = 27.0
HORIZON_MIN = 5                    # how far ahead the saved temperature forecast looks
CROSSINGS = {
    "rapid_rise": ("inlet_c", ">=", LIMIT_C),
    "overheat_forecast": ("inlet_c", ">=", LIMIT_C),
    "ac_capacity": ("delta_c", "<", 3.0),
    "noise_rising": ("hf_dev_db", ">=", 6.0),
}


@dataclass(frozen=True)
class Policy:
    every: int = 10
    learn_minutes: int = 90
    overheat_ahead: float = 15
    ac_ahead: float = 30
    max_age: int = 45
    expiry: int = 3600
    warn_from: float = 24.5        # earliest inlet temperature for the overheat forecast
    rapid_rate: float = 0.5        # C per minute
    rapid_ahead: float = 5         # minutes to 27 C

    def hold(self, kind):
        """How many checks in a row are needed before a warning starts or stops."""
        if kind == "rapid_rise":
            return 2
        seconds = 60 if kind == "overheat_forecast" else 180         # slow changes need about 3 minutes of proof
        return min(18, max(3, round(seconds / self.every)))


def valid(value):
    return type(value) in (int, float) and math.isfinite(value)


def complete(row, fields):
    return all(valid(row.get(f)) for f in fields)


def healthy(row):
    return all(row.get(key) == 0 for key in FLAGS) and ((row.get("fan_rpm") or 0) > 0 or row.get("fan_run") == 1)


def supply_turning(row):
    return row.get("ac1_run") == 1 or row.get("ac2_run") == 1 or (row.get("supply_rpm") or 0) >= 200


def pwm_bin(pwm):
    return int(pwm // 10) * 10


def trend(rows, name, now, minutes, minimum=5):
    """Fit a centered straight line to samples covering at least half the window."""
    values = sorted((r["t"], r[name]) for r in rows if now - minutes * 60 <= r["t"] <= now and valid(r.get(name)))
    if len(values) < minimum or values[-1][0] - values[0][0] < minutes * 30:
        return None
    x = np.array([(t - values[-1][0]) / 60 for t, _ in values], dtype=float)
    y = np.array([v for _, v in values], dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    variance = np.square(y - y.mean()).sum()
    goodness = 1 - np.square(y - (x * slope + intercept)).sum() / variance if variance > 1e-9 else 0
    return float(slope), float(intercept), float(goodness)


def forecast(fit, limit, min_rate):
    if fit is None:
        return None
    slope, value, goodness = fit
    if goodness < 0.6 or slope * min_rate < min_rate**2:
        return None
    eta = (limit - value) / slope
    return eta if eta > 0 else None


class Baseline:
    def __init__(self, samples, names=FEATURES):
        self.samples = samples
        self.names = tuple(names)
        power = self.names.index("fan_w")
        speed = self.names.index("fan_rpm") if "fan_rpm" in self.names else None
        self.curve = {}
        groups = {}
        for row in samples:
            groups.setdefault(pwm_bin(row[-1]), []).append(row)
        for duty, readings in groups.items():
            if len(readings) >= 3:
                self.curve[duty] = (
                    float(np.median([r[power if speed is None else speed] for r in readings])),
                    1.0 if speed is None else float(np.median([r[power] / r[speed] for r in readings])),
                )
        features = np.array([r[:-1] for r in samples])
        self.median = np.median(features, axis=0)
        self.mad = np.maximum(np.median(np.abs(features - self.median), axis=0) * 1.4826, [FLOORS[n] for n in self.names])
        self.forest = IsolationForest(n_estimators=200, contamination="auto", random_state=0).fit(features)

    def power_ratio(self, readings):
        """Fan power now against the learned power at the same duty, in %, for fans without a speed wire."""
        found = [(row["fan_w"], self.curve.get(pwm_bin(row["fan_pwm"]))) for row in readings
                 if healthy(row) and complete(row, ("fan_pwm", "fan_w"))]
        ratios = [100 * watts / nominal[0] for watts, nominal in found if nominal and nominal[0] > 0]
        return float(np.median(ratios)) if len(ratios) >= 3 else None

    def fan_ratios(self, readings):
        if "fan_rpm" not in self.names:
            return None
        ratios = []
        for row in readings:
            if not healthy(row) or not complete(row, ("fan_pwm", "fan_rpm", "fan_w")):
                continue
            nominal = self.curve.get(pwm_bin(row["fan_pwm"]))
            if nominal and nominal[0] > 0 and nominal[1] > 0:
                ratios.append((100 * row["fan_rpm"] / nominal[0], 100 * row["fan_w"] / row["fan_rpm"] / nominal[1]))
        if len(ratios) >= 3:
            return tuple(float(v) for v in np.median(ratios, axis=0))
        return None

    def anomaly(self, row):
        x = np.array([row[name] for name in self.names], dtype=float)
        score = float(-self.forest.score_samples([x])[0])
        z = np.abs((x - self.median) / self.mad)
        worst = int(np.argmax(z))
        return score, float(z[worst]), self.names[worst]


@dataclass
class WarningState:
    count: int = 0
    active: bool = False
    raised: float | None = None


@dataclass
class Evaluation:
    metrics: dict = field(default_factory=dict)
    conditions: dict = field(default_factory=dict)
    expected: float | None = None      # inlet temperature expected in HORIZON_MIN minutes
    still_rising: str = ""             # keeps a temperature warning open while 27 C is still ahead
    reached: bool = False              # the inlet is already at the limit


def temperature(result, rows, fine, last, now, policy):
    """Forecast the inlet temperature. It also works during a fan fault: that is when it matters most."""
    inlet = last.get("inlet_c")
    if last.get("sensor_fault") != 0 or not valid(inlet):
        return
    result.reached = inlet >= LIMIT_C
    slow = trend(rows, "inlet_c", now, 10)
    recent = trend(rows, "inlet_c", now, 4, minimum=3)
    before = trend(rows, "inlet_c", now - 240, 4, minimum=3)
    fast = trend(fine, "inlet_c", now, 1, minimum=5)
    steady = trend(fine, "inlet_c", now, 2, minimum=9)
    clear_fast = bool(fast and abs(fast[0]) >= policy.rapid_rate and fast[2] >= 0.85)
    rapid = clear_fast and fast[0] > 0
    if slow:
        result.metrics.update(inlet_slope_c_min=slow[0], inlet_r2=slow[2])
    if fast:
        result.metrics["inlet_fast_slope_c_min"] = fast[0]

    # A rise that is slowing down settles at some temperature. bend is how quickly it slows down (per minute).
    bend = 0.0
    if recent and before and before[0] > recent[0] > 0.02 and before[2] >= 0.6:
        bend = math.log(before[0] / recent[0]) / 4
    settles = inlet + recent[0] / bend if bend > 0.01 else math.inf

    # The cooling normally moves the inlet between about 24 and 25.5 C, so a rise inside that range is not news.
    earlier = [r["inlet_c"] for r in rows if r["t"] < now - 300 and valid(r.get("inlet_c"))]
    new_high = len(earlier) >= 10 and inlet >= max(earlier) + 0.1

    # Temperature expected in 5 minutes: follow a clear trend, otherwise expect no change.
    unusual = new_high or inlet >= 25.5                    # outside the normal moves of the cooling

    def believable(fit, goodness):
        return bool(fit and fit[2] >= goodness and (abs(fit[0]) >= policy.rapid_rate
                                                    or (unusual and fit[0] >= policy.rapid_rate / 2)))

    if believable(steady, 0.85):
        change = steady[0] * HORIZON_MIN                   # two minutes of proof give a smoother line than one
    elif believable(fast, 0.6):
        change = fast[0] * HORIZON_MIN
    elif slow and slow[2] >= 0.6 and recent and recent[0] > 0.02 and unusual:
        change = recent[0] * HORIZON_MIN if bend <= 0.01 else recent[0] / bend * (1 - math.exp(-bend * HORIZON_MIN))
    else:
        change = 0.0
    result.expected = min(90.0, max(0.0, inlet + change))
    if result.reached:
        return

    eta = (LIMIT_C - inlet) / fast[0] if rapid else None
    if eta is None and recent and recent[0] >= 0.02 and settles >= LIMIT_C:
        eta = forecast(slow, LIMIT_C, 0.05)
    if eta is None and fast and fast[0] >= policy.rapid_rate / 2 and fast[2] >= 0.6:
        eta = (LIMIT_C - inlet) / fast[0]                  # not fast enough to warn, but enough to show the minutes left
    if eta is not None:
        result.metrics["eta_overheat_min"] = eta
    if eta is None or eta > policy.overheat_ahead:
        return
    result.still_rising = f"Inlet {inlet:.1f} °C is still rising. May reach 27 °C in about {max(1, round(eta))} min."
    if rapid and eta <= policy.rapid_ahead:
        cause = "The main fan has stopped. Check it now." if last.get("fan_failed") == 1 else "Check the rack fan, the airflow and the server load."
        result.conditions["rapid_rise"] = (f"Inlet {inlet:.1f} °C is rising fast, {fast[0]:.1f} °C per minute. "
                                           f"May reach 27 °C in about {max(1, round(eta))} min. {cause}")
    if not slow or inlet < policy.warn_from or recent is None or recent[0] < 0.05:
        return
    if inlet < 25.5 and (slow[2] < 0.8 or not new_high):   # early warning only for a very clear trend at a new high
        return
    result.conditions["overheat_forecast"] = (f"Inlet {inlet:.1f} °C is rising {slow[0]:.2f} °C/min. "
                                              f"Forecast to reach 27 °C in {eta:.1f} min. Check airflow.")


def rack_metrics(rows, last, baseline, now, policy, fine=()):
    result = Evaluation(dict(eta_overheat_min=-1.0, eta_noise_min=-1.0, fan_health_pct=-1.0,
                             model_ready=int(baseline is not None)))
    stable_samples = healthy(last)
    temperature(result, rows, fine, last, now, policy)
    hot = bool(result.conditions) or bool(result.still_rising) or result.reached   # already reported as temperature

    noise_rows = [r for r in rows if healthy(r)]
    noise_fit = trend(noise_rows, "hf_dev_db", now, 30)
    hf = last.get("hf_dev_db")
    noise_eta = forecast(noise_fit, 6, 0.02) if stable_samples and valid(hf) and hf < 6 else None
    if noise_fit:
        result.metrics["hf_slope_db_min"] = noise_fit[0]
    if noise_eta is not None:
        result.metrics["eta_noise_min"] = noise_eta
        if noise_eta <= 30:
            result.conditions["noise_rising"] = f"High-frequency sound is rising {noise_fit[0]:.2f} dB/min. The relative +6 dB limit is about {noise_eta:.1f} min away. Inspect acoustics."

    if baseline and stable_samples:
        ratios = baseline.fan_ratios([r for r in rows if now - 180 <= r["t"] <= now])
        if ratios:
            speed, watts = ratios
            result.metrics.update(fan_health_pct=speed, fan_w_per_rpm_pct=watts)
            if speed <= 90 or watts >= 115:
                result.conditions["fan_wear"] = f"Primary fan is at {speed:.0f}% of its learned RPM and {watts:.0f}% of its learned power per RPM at comparable duty. Inspect the fan."
        power = None if "fan_rpm" in baseline.names else baseline.power_ratio([r for r in rows if now - 180 <= r["t"] <= now])
        if power is not None:
            # 100 % = draws the same power as when it was healthy; more or less than normal both lower it
            result.metrics.update(fan_power_pct=power, fan_health_pct=min(power, 10000 / power) if power > 0 else 0.0)
            if power <= 75 or power >= 130:
                result.conditions["fan_wear"] = f"Primary fan uses {power:.0f}% of its learned power at comparable duty. Inspect the fan."
        # A fan speed that was never learned is not a fault, so it is not judged.
        known_speed = valid(last.get("fan_pwm")) and pwm_bin(last["fan_pwm"]) in baseline.curve
        result.metrics["outside_learning"] = int(not known_speed)
        if known_speed and complete(last, baseline.names):
            score, z, worst = baseline.anomaly(last)
            result.metrics.update(anomaly_score=score, max_z=z, unusual_field=worst)
            if (score > 0.68 or z > 6) and not hot:
                result.conditions["anomaly"] = f"Unusual operation. Isolation Forest score {score:.2f}. Most unusual field is {worst} at {z:.1f} robust deviations."
    return result


def ac_metrics(rows, last, now, policy):
    result = Evaluation(dict(eta_ac_weak_min=-1.0))
    if last.get("sensor_fault") != 0 or not supply_turning(last) or not complete(last, ("supply_pwm", "delta_c", "ac1_on", "ac2_on")):
        return result
    comparable = [r for r in rows if r.get("sensor_fault") == 0 and supply_turning(r)
                  and (r.get("ac1_on"), r.get("ac2_on")) == (last["ac1_on"], last["ac2_on"])
                  and valid(r.get("supply_pwm")) and abs(r["supply_pwm"] - last["supply_pwm"]) <= 10]
    fit = trend(comparable, "delta_c", now, 20)
    eta = forecast(fit, 3, -0.03) if last["delta_c"] > 3 else None
    if fit:
        result.metrics.update(delta_slope_c_min=fit[0], ac_r2=fit[2])
    if eta is not None:
        result.metrics["eta_ac_weak_min"] = eta
        if eta <= policy.ac_ahead:
            result.conditions["ac_capacity"] = f"Supply/return ΔT is dropping at comparable duty. Forecast to fall below 3 °C in {eta:.1f} min. Inspect the cooling unit."
    return result


class Predictor:
    def __init__(self, source, publish, notify, directory, dataset, policy):
        self.source = source
        self.publish = publish
        self.notify = notify
        self.directory = directory
        self.dataset = dataset
        self.policy = policy
        self.models = {}
        self.learned_at = {}
        self.states = {}
        self.last_sample = {}
        self.progress = {}                                 # node -> (healthy minutes, fan speeds) while learning
        self.pending = {}                                  # node -> forecasts waiting for their real temperature
        self.checked = {}                                  # node -> (forecast error, error of "no change")

    def requests(self, node, now):
        """retrain.py leaves a small file here. "learn" forgets the model, "undo" brings the previous one back."""
        path, previous, since = (self.directory / f"{node}{end}" for end in (".json", ".previous.json", ".since"))
        learn, undo = self.directory / f"{node}.learn", self.directory / f"{node}.undo"
        try:
            if learn.is_file():
                if path.is_file():
                    path.replace(previous)
                since.write_text(str(int(now)), encoding="utf-8")
                learn.unlink()
                self.models.pop(node, None)
                self.learned_at.pop(node, None)
                self.notify(f"AI learning started again · {node}. Keep the rack healthy for {self.policy.learn_minutes} minutes.")
            elif undo.is_file():
                if previous.is_file():
                    previous.replace(path)
                    self.models.pop(node, None)
                    self.learned_at.pop(node, None)
                    self.notify(f"AI model restored · {node}. The previous learning is used again.")
                undo.unlink()
        except OSError:
            log.warning("%s learning request could not be completed", node)

    def since(self, node):
        try:
            return float((self.directory / f"{node}.since").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0.0

    def model(self, node, now):
        if node in self.models:
            return self.models[node]
        path = self.directory / f"{node}.json"
        first_visit = node not in self.learned_at
        if not first_visit and now - self.learned_at[node] < 120:
            return None
        self.learned_at[node] = now
        if first_visit and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                rows = data["samples"]
                names = tuple(data["features"])
                if (data["version"] == 1 and data["dataset"] == self.dataset
                        and names == tuple(f for f in FEATURES if f in names) and set(CORE) <= set(names) and self.policy.learn_minutes <= len(rows) <= 1440
                        and all(len(r) == len(names) + 1 and all(valid(v) for v in r) and r[2] > 0 for r in rows)):
                    self.models[node] = Baseline(rows, names)
                    log.info("%s loaded normal-running model", node)
                    return self.models[node]
            except (OSError, ValueError, TypeError, KeyError):
                log.warning("%s model cache could not be used", node)

        readings = self.source.rows(node, RACK_FIELDS, max(now - 86400, self.since(node)), now)
        usable = [r for r in readings if healthy(r)]
        names = tuple(f for f in FEATURES if f in CORE or
                      sum(valid(r.get(f)) for r in usable) >= 0.9 * max(1, len(usable))) if usable else FEATURES
        healthy_minutes = {int(r["t"] // 60): r for r in readings
                           if healthy(r) and complete(r, (*names, "fan_pwm")) and 0 < r["fan_w"]}
        speeds = {}
        for r in healthy_minutes.values():
            speeds[pwm_bin(r["fan_pwm"])] = speeds.get(pwm_bin(r["fan_pwm"]), 0) + 1
        self.progress[node] = (len(healthy_minutes), sum(count >= 3 for count in speeds.values()))
        if len(healthy_minutes) < self.policy.learn_minutes:
            missing = sorted({f for r in readings[-10:] for f in (*names, "fan_pwm") if not valid(r.get(f))})
            log.info("%s learning normal running, %d/%d minutes, fan speeds %s%s", node, len(healthy_minutes),
                     self.policy.learn_minutes, sorted(speeds), f", missing readings: {', '.join(missing)}" if missing else "")
            return None
        samples = [[r[name] for name in (*names, "fan_pwm")] for r in healthy_minutes.values()]
        result = Baseline(samples, names)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "dataset": self.dataset, "features": names,
                                       "samples": samples}, allow_nan=False), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            log.warning("%s could not persist its model; continuing with the in-memory model", node)
        self.models[node] = result
        log.info("%s learned from %d normal minutes at fan speeds %s", node, len(samples), sorted(result.curve))
        return result

    def check_forecast(self, node, fine, expected, now, sampled):
        """Save the temperature expected in 5 minutes, and measure how good the older forecasts were."""
        waiting = self.pending.setdefault(node, deque())
        errors = self.checked.setdefault(node, deque(maxlen=max(10, int(3600 / self.policy.every))))
        measured = [(r["t"], r["inlet_c"]) for r in fine if valid(r.get("inlet_c"))]
        while waiting and waiting[0][0] <= sampled:
            target, guess, start = waiting.popleft()
            near = min(measured, key=lambda m: abs(m[0] - target), default=None)
            if near and abs(near[0] - target) <= 30:
                errors.append((abs(guess - near[1]), abs(start - near[1])))
        if expected is not None and measured:
            target = sampled + HORIZON_MIN * 60
            waiting.append((target, expected, measured[-1][1]))
            self.publish(Point("forecast").tag("node", node).field("inlet_c", float(expected))
                         .time(int(target * 1e9), WritePrecision.NS))
        if len(errors) < 10:
            return {}
        guess_error, same_error = np.mean(errors, axis=0)
        return dict(forecast_error_c=float(guess_error), no_change_error_c=float(same_error), forecast_checks=len(errors))

    def cycle(self, now):
        for node in sorted(set(self.source.nodes(now)) | {node for node, _ in self.states}):
            if node != "power" and not RACK_ID.fullmatch(node):
                continue
            fields = AC_FIELDS if node == "power" else RACK_FIELDS
            last = self.source.latest(node, fields, now - self.policy.max_age, now)
            online = self.source.online(node, now - self.policy.max_age, now)
            fresh = bool(last and online and now - last["t"] <= self.policy.max_age)
            repeated = fresh and last["t"] <= self.last_sample.get(node, 0)
            if fresh and not repeated:
                self.last_sample[node] = last["t"]
                rows = self.source.rows(node, fields, now - 1800, now)
                if node == "power":
                    result = ac_metrics(rows, last, now, self.policy)
                else:
                    self.requests(node, now)
                    fine = self.source.fine_rows(node, ("inlet_c",), now - 180, now)
                    result = rack_metrics(rows, last, self.model(node, now), now, self.policy, fine)
                    result.metrics.update(self.check_forecast(node, fine, result.expected, now, last["t"]))
                    if result.expected is not None:
                        result.metrics["inlet_expected_c"] = result.expected
                    if not result.metrics["model_ready"] and node in self.progress:
                        minutes, speeds = self.progress[node]
                        result.metrics.update(learn_minutes=minutes, learn_needed=self.policy.learn_minutes, learn_speeds=speeds)
                point = Point("predictions").tag("node", node).field("fresh", 1)
                for name, value in result.metrics.items():
                    point.field(name, value)
                self.publish(point)
                self.update_warnings(node, result.conditions, now, result.reached, result.still_rising)
            elif not fresh:
                self.publish(Point("predictions").tag("node", node).field("fresh", 0))
                self.update_warnings(node, {}, now)
            self.measure_crossings(node, now)

    def update_warnings(self, node, conditions, now, reached=False, still_rising=""):
        forecasting = self.states.get((node, "overheat_forecast"))
        rapid = self.states.get((node, "rapid_rise"))
        conditions = dict(conditions)
        for kind, state in (("rapid_rise", rapid), ("overheat_forecast", forecasting)):
            if state and state.active and still_rising:
                conditions.setdefault(kind, still_rising)
        if ("rapid_rise" in conditions or (rapid and rapid.active)) and not (forecasting and forecasting.active):
            conditions.pop("overheat_forecast", None)      # one message, not two
        ended = False
        known = set(conditions) | {kind for n, kind in self.states if n == node}
        for kind in sorted(known):
            state = self.states.setdefault((node, kind), WarningState())
            reason = conditions.get(kind)
            state.count = max(0, state.count) + 1 if reason else min(0, state.count) - 1
            event = None
            title = f"Rack {int(node.split('_')[-1])}" if node.startswith("rack_") else "Shared cooling"
            if reason and state.count >= self.policy.hold(kind) and not state.active:
                state.active = True
                if kind in CROSSINGS and state.raised is None:
                    state.raised = now
                event = f"Early warning · {title}. {reason}"
            elif state.active and reached and kind in ("rapid_rise", "overheat_forecast"):
                state.active = False                       # the forecast came true: this is not a "cleared" warning
                event = f"Early warning ended · {title} reached 27 °C. Follow the hot rack alert."
                if ended:                                  # both warnings were open: say it once
                    event = None
                ended = True
            elif not reason and state.active and state.count <= -self.policy.hold(kind):
                state.active = False
                event = f"Early warning cleared · {title} {kind.replace('_', ' ')}."
            if event:
                self.publish(Point("events").tag("node", node).tag("rule", f"predict_{kind}")
                             .field("active", int(state.active)).field("message", event))
                self.notify(event)
            if state.active or event:
                self.publish(Point("active_alert").tag("node", node).tag("rule", f"{node}:predict_{kind}")
                             .field("active", int(state.active)).field("message", reason or event or "Advisory"))

    def measure_crossings(self, node, now):
        for (n, kind), state in self.states.items():
            if n != node or state.raised is None or now <= state.raised + 0.001:
                continue
            threshold = CROSSINGS[kind]
            crossing = self.source.crossing(node, *threshold, state.raised, min(now, state.raised + self.policy.expiry))
            point = Point("predictions").tag("node", node).tag("kind", kind).field("warning_epoch_s", state.raised)
            if crossing is not None:
                lead = (crossing - state.raised) / 60
                self.publish(point.field("lead_time_min", lead).field("crossing_epoch_s", crossing))
                log.info("%s %s lead time %.2f min", node, kind, lead)
                state.raised = None
            elif now - state.raised >= self.policy.expiry:
                self.publish(point.field("not_reached", 1))
                state.raised = None


class InfluxSource:
    def __init__(self, client, bucket):
        self.query = client.query_api()
        self.bucket = json.dumps(bucket)

    def records(self, query):
        return [r for table in self.query.query(query) for r in table.records]

    def data(self, node, fields, start, stop, measure="telemetry"):
        names = json.dumps(list(fields))
        return (f'from(bucket: {self.bucket}) |> range(start: time(v: {int(start * 1e9)}), '
                f'stop: time(v: {int(stop * 1e9) + 1})) '
                f'|> filter(fn: (r) => r._measurement == "{measure}" and r.node == {json.dumps(node)} '
                f'and not exists r.history and contains(value: r._field, set: {names}))')

    def fine_rows(self, node, fields, start, stop):
        return self.rows(node, fields, start, stop, "10s")

    def rows(self, node, fields, start, stop, every="1m"):
        q = (self.data(node, fields, start, stop)
             + f' |> aggregateWindow(every: {every}, fn: mean, createEmpty: false, timeSrc: "_start")'
             + ' |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")')
        return sorted((dict(r.values, t=r.get_time().timestamp()) for r in self.records(q)), key=lambda r: r["t"])

    def latest(self, node, fields, start, stop):
        q = (self.data(node, fields, start, stop)
             + ' |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")'
             + ' |> sort(columns: ["_time"], desc: true) |> limit(n: 1)')
        data = self.records(q)
        if not data:
            return None
        r = max(data, key=lambda record: record.get_time())
        return dict(r.values, t=r.get_time().timestamp())

    def online(self, node, start, stop):
        data = self.records(self.data(node, ("online",), start, stop, "status") + " |> last()")
        return bool(data and max(data, key=lambda r: r.get_time()).get_value() == 1)

    def crossing(self, node, name, operator, limit, start, stop):
        q = self.data(node, (name,), start + 0.001, stop)
        data = self.records(q + f' |> filter(fn: (r) => r._value {operator} {limit}) |> first()')
        return min((r.get_time().timestamp() for r in data), default=None)

    def nodes(self, now):
        q = ('import "influxdata/influxdb/schema"\n'
             f'schema.tagValues(bucket: {self.bucket}, tag: "node", start: -45m, '
             'predicate: (r) => r._measurement == "telemetry" and not exists r.history)')
        return [r.get_value() for r in self.records(q)]


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    mode = os.getenv("RACKGUARD_MODE", "live")
    org = os.getenv("INFLUX_ORG", "zewail")
    bucket = os.getenv("INFLUX_BUCKET", "serverroom")
    client = InfluxDBClient(url=os.getenv("INFLUX_URL", "http://influxdb:8086"),
                            token=os.getenv("INFLUX_TOKEN", ""), org=org, timeout=7000)
    writer = client.write_api(write_options=SYNCHRONOUS)
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    policy = Policy(every=max(1 if mode == "simulation" else 10, int(os.getenv("PREDICT_EVERY_S", "10"))),
                    learn_minutes=max(5 if mode == "simulation" else 20, int(os.getenv("LEARN_MIN", "90"))),
                    overheat_ahead=float(os.getenv("WARN_AHEAD_MIN", "15")),
                    warn_from=float(os.getenv("WARN_FROM_C", "24.5")))

    # Early warnings go to the NOC and to Facilities (HVAC), as in the routing table (Scope doc 6.5).
    noc = os.getenv("TG_CHAT_NOC") or chat
    targets = list(dict.fromkeys(c for c in (noc, os.getenv("TG_CHAT_HVAC") or noc) if c))

    def notify(message):
        log.info("%s", message)
        if mode == "live" and token and targets:
            text = message if message.startswith(("Early warning cleared", "Early warning ended", "AI ")) else "WARNING · " + message + "\nFor: NOC operations, Facilities (HVAC)"
            for target in targets:
                try:
                    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                      json={"chat_id": target, "text": text}, timeout=4)
                    r.raise_for_status()
                except requests.RequestException:
                    log.warning("Telegram advisory could not be delivered")

    service = Predictor(InfluxSource(client, bucket), lambda point: writer.write(bucket=bucket, record=point),
                        notify, Path(os.getenv("MODEL_DIR", "/data")), f"{mode}/{org}/{bucket}", policy)
    log.info("Predict v2 started, cadence %s seconds, learning %s normal minutes", policy.every, policy.learn_minutes)
    while True:
        started = time.monotonic()
        try:
            service.cycle(time.time())
        except Exception:
            log.exception("Prediction cycle failed")
        time.sleep(max(0, policy.every - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
