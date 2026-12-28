"""RackGuard phone API. Only routed ACK and verified cooling modes can be requested."""
import argparse
import csv
import ipaddress
import json
import logging
import math
import os
import secrets
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, ProxyHandler, build_opener
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent / "rules"))
import routing
import mobile_cooling
import mobile_dashboards

LOG = logging.getLogger("rackguard.mobile")
NODES = {"rack_01": "Rack 1", "rack_02": "Rack 2", "power": "Cooling", "room": "Room Sensor"}
ROLE_GROUPS = {"NOC": {"NOC"}, "NOC_LEAD": {"NOC", "NOC_LEAD"}, "HVAC": {"HVAC"}, "ELEC": {"ELEC"},
               "IT": {"TECH", "NETWORK", "SYSADMIN"}, "SECURITY": {"SECURITY"},
               "MANAGER": {"MANAGER"}}
VISIBLE = {"NOC": set(NODES), "NOC_LEAD": set(NODES), "HVAC": set(NODES), "ELEC": set(NODES),
           "IT": {"rack_01", "rack_02"}, "SECURITY": {"rack_01", "rack_02", "room"}, "MANAGER": set(NODES)}
ENERGY_ROLES = {"NOC", "NOC_LEAD", "HVAC", "ELEC", "MANAGER"}
MEASUREMENTS = {"telemetry", "status", "predictions", "active_alert", "events",
                "energy_today", "energy_ratio", "kpi_month", "alert_log", "cooling_mode"}
LOCAL_HTTP = build_opener(ProxyHandler({}))
CAIRO = ZoneInfo("Africa/Cairo")


class ApiError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def read_env(path):
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines()
                if line and not line.lstrip().startswith("#") and "=" in line)


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def field_visible(role, node, key):
    if role == "SECURITY":
        return key in {"door_open", "main_door", "door", "door_front", "door_rear"}
    if role in {"HVAC", "ELEC"} and key in {"door_open", "main_door", "door", "door_front", "door_rear"}:
        return False
    if key in {"rssi_dbm", "fan_pwm", "supply_pwm"} and role not in {"IT", "HVAC", "ELEC"}:
        return False
    return node in VISIBLE[role]


def backup_evidence(node):
    """A relay command on its own never proves a running fan."""
    if node.get("state") != "Online":
        return None
    fields = node["readings"]
    at = node.get("at")
    if not at or not -2 <= time.time() - instant(at) < 30:
        return None
    values = {k: v["value"] for k, v in fields.items() if v["at"] == at}
    if values.get("backup_failed") == 1:
        return False
    if values.get("backup_run") in (0, 1) and values.get("backup_failed") == 0:   # fans without a speed wire
        return values["backup_run"] == 1 if values.get("backup_on") == 1 else (
            False if values.get("backup_on") == 0 and values["backup_run"] == 0 else None)
    rpm = values.get("backup_rpm")
    if not isinstance(rpm, (int, float)) or rpm < 0:
        return None
    if values.get("backup_on") == 1 and values.get("backup_failed") == 0:
        return rpm >= getattr(routing, "BACKUP_OK_RPM", 500)
    return False if values.get("backup_on") == 0 and rpm == 0 else None


class Gateway:
    def __init__(self, env, state, demo_token=None, *, usb_role=None, local_base=None):
        self.env, self.state, self.demo_token = env, state, demo_token
        self.mode = env["RACKGUARD_MODE"]
        self.bucket = env.get("INFLUX_BUCKET", "serverroom")
        self.roles = json.loads(os.getenv("RG_ROLE_MAP", "{}"))
        if demo_token and self.mode != "simulation":
            raise ValueError("Simulator codes cannot authenticate a physical stack.")
        if usb_role and (usb_role not in ROLE_GROUPS or self.mode != "live" or demo_token):
            raise ValueError("USB pairing requires a dedicated live stack and a known role.")
        self.usb_role = usb_role
        self.usb_code = secrets.token_hex(12) if usb_role else None
        self.pair_until = time.monotonic() + 4 * 3600
        self.preview_origin, self.viewer_name = None, None
        self.handoff = None
        self.demo_codes = {}
        if demo_token:
            self.demo_codes = {r: secrets.token_hex(10) for r in ROLE_GROUPS if r != "NOC"}
        self.grafana = mobile_dashboards.dashboard_links(env, local_base)
        self.firebase = None
        if not demo_token and not usb_role:
            import firebase_admin
            self.firebase = firebase_admin.initialize_app()
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS device (token TEXT PRIMARY KEY, uid TEXT, updated REAL);
                CREATE TABLE IF NOT EXISTS sent (token TEXT, incident TEXT, PRIMARY KEY (token, incident));
            """)

    def db(self):
        return sqlite3.connect(self.state)

    def identity(self, header):
        import hmac
        if not header.startswith("Bearer ") or len(header) > 8192:
            raise ApiError(401, "Sign in to RackGuard.")
        token = header[7:]
        if not token or not token.isascii():
            raise ApiError(401, "Sign in to RackGuard.")
        if getattr(self, "usb_role", None):
            if time.monotonic() > self.pair_until or not hmac.compare_digest(token, self.usb_code):
                raise ApiError(401, "Incorrect or expired live USB code. Check the laptop.")
            return "usb-" + self.usb_role.lower(), "Local USB operator", self.usb_role
        if self.demo_token:
            if hmac.compare_digest(token, self.demo_token):
                return "local-simulator", "Local simulator", "NOC"
            for role, code in getattr(self, "demo_codes", {}).items():
                if hmac.compare_digest(token, code):
                    return "sim-" + role.lower(), "Simulator · " + role, role
            raise ApiError(401, "Incorrect simulator access code.")
        from firebase_admin import auth
        try:
            claims = auth.verify_id_token(token, check_revoked=True)
        except (ValueError, auth.InvalidIdTokenError, auth.UserDisabledError):
            raise ApiError(401, "Your sign-in has expired. Sign in again.") from None
        uid = claims["uid"]
        role = self.roles.get(uid)
        if role not in ROLE_GROUPS:
            raise ApiError(403, "Your account has no RackGuard role.")
        return uid, claims.get("email", uid), role

    def rows(self, measurement, hours=1, node=None, latest=False, limit=180, *,
             since=None, until=None, inlet_peak=False, receipt=False):
        if measurement not in MEASUREMENTS or (node is not None and node not in NODES):
            raise ValueError("Unknown measurement or equipment")
        filters = f'r._measurement == "{measurement}"'
        if node:
            filters += f' and r.node == "{node}"'
        if measurement == "telemetry":
            filters += ' and (not exists r.history or r.history != "backfill")'
        if measurement == "energy_today":
            today = datetime.fromtimestamp(time.time(), CAIRO).date().isoformat()
            filters += f' and r.day == "{today}"'
        if inlet_peak:
            filters += ' and r._field == "inlet_c"'
        if receipt:
            filters += ' and (r._field == "mobile_status" or r._field == "mobile_accepted_at" or r._field == "mobile_finished_at" or r._field == "mobile_simulated")'
        start = f'-{int(hours)}h' if since is None else f'time(v: {int(since * 1e9)})'
        stop = "now()" if until is None else f'time(v: {int(until * 1e9)})'
        flux = (f'from(bucket: {json.dumps(self.bucket)}) |> range(start: {start}, stop: {stop})'
                f' |> filter(fn: (r) => {filters})')
        if inlet_peak:
            flux += ' |> max()'
        elif receipt:
            flux += (' |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")'
                     ' |> filter(fn: (r) => exists r.mobile_status and r.mobile_status == "confirmed" and'
                     ' exists r.mobile_simulated and r.mobile_simulated == 0 and exists r.mobile_accepted_at and'
                     ' exists r.mobile_finished_at and r.mobile_finished_at > r.mobile_accepted_at)'
                     f' |> filter(fn: (r) => r.mobile_accepted_at >= {float(since)} and r.mobile_finished_at <= {float(until)})'
                     ' |> map(fn: (r) => ({_time:r._time, _value:r.mobile_finished_at - r.mobile_accepted_at}))'
                     ' |> sort(columns: ["_time"]) |> limit(n: 1)')
        elif latest:
            flux += ' |> last()'
        else:
            flux += f' |> sort(columns: ["_time"], desc: true) |> limit(n: {int(limit)})'
        url = f'http://127.0.0.1:{int(self.env["INFLUX_HOST_PORT"])}/api/v2/query?'
        req = Request(url + urlencode({"org": self.env.get("INFLUX_ORG", "zewail")}),
                      data=json.dumps({"query": flux, "dialect": {"annotations": ["datatype"]}}).encode(),
                      headers={"Authorization": "Token " + self.env["INFLUX_TOKEN"],
                               "Content-Type": "application/json", "Accept": "application/csv"})
        with LOCAL_HTTP.open(req, timeout=6) as response:
            raw = response.read(8_000_001)
        if len(raw) > 8_000_000:
            raise ApiError(503, "Too much history. Try a shorter period.")
        types, names = [], []
        rows = []
        import io
        for row in csv.reader(io.StringIO(raw.decode())):
            if not row:
                names = []
            elif row[0] == "#datatype":
                types = row
            elif not row[0].startswith("#"):
                if not names or "_value" in row and "_time" in row:
                    names = row
                    continue
                item = dict(zip(names, row))
                index = names.index("_value")
                if types[index] in ("long", "unsignedLong", "double"):
                    item["_value"] = float(item["_value"])
                    if not math.isfinite(item["_value"]):
                        continue
                rows.append(item)
        return rows

    def incidents(self, role=None, equipment=None):
        from urllib.parse import quote
        events = {}
        def collect(records, only=None):
            for row in records:
                key = row.get("rule", "")
                if ":" not in key:
                    key = f'{row.get("node", "")}:{key}'
                if only is not None and key not in only:
                    continue
                entry = events.setdefault((key, row["_time"]), {"rule": key, "at": row["_time"]})
                entry[row["_field"]] = row["_value"]
        collect(self.rows("events", 24, limit=100))
        active = {}
        for row in self.rows("active_alert", 24, latest=True):
            key = row.get("rule", "")
            field = row["_field"]
            record = active.setdefault(key, {})
            if field not in record or instant(row["_time"]) > instant(record[field][0]):
                record[field] = (row["_time"], row["_value"])
        # Keep the original opening timestamp and ID for an unresolved multi-day fault.
        old = {key for key, fields in active.items() if fields.get("active", ("",0))[1] == 1
               and -2 <= time.time() - instant(fields["active"][0]) < 120} - {k for k, _ in events}
        if old:
            collect(self.rows("events", 720, limit=2), old)
        lifecycle = {}
        for row in self.rows("alert_log", 720 if old else 24, limit=150):
            entry = lifecycle.setdefault((row.get("rule"), row["_time"]), {"kind": row.get("type")})
            entry[row["_field"]] = row["_value"]
        result = []
        by_node = {n["id"]: n for n in (equipment or [])}
        current = set()
        next_event_by_rule = {}
        for (key, at), item in sorted(events.items(), key=lambda pair: instant(pair[0][1]), reverse=True):
            started = instant(at)
            next_event = next_event_by_rule.get(key, float("inf"))
            next_event_by_rule[key] = started
            if item.get("active") != 1:
                continue
            # A door's recorded classification belongs to this opening, not its next reopening.
            _, kind = min(((instant(stamp), record["kind"]) for (rule, stamp), record in lifecycle.items()
                           if rule == key and record.get("state") == "raised" and record["kind"] in routing.TYPES
                           and started <= instant(stamp) < next_event), default=(0, None))
            if kind is None:
                work_start = int(self.env.get("WORK_START") or os.getenv("WORK_START") or 8)
                work_end = int(self.env.get("WORK_END") or os.getenv("WORK_END") or 18)
                after_hours = routing.out_of_hours(datetime.fromtimestamp(started, CAIRO), work_start, work_end)
                kind = routing.alert_type(key, after_hours)
            recipients = set(routing.recipients(kind))
            primary = set(routing.TYPES[kind][1])
            responders = recipients - ({"MANAGER"} - primary)
            if role and role not in {"NOC", "NOC_LEAD", "MANAGER"} and not recipients.intersection(ROLE_GROUPS[role]):
                continue
            fields = active.get(key, {})
            stamp, value = fields.get("active", (at, 0))
            resolution = min((other["at"] for (rule, when), other in events.items()
                              if rule == key and instant(when) >= instant(at) and other.get("active") == 0),
                             key=instant, default=None)
            opened = (value == 1 and not resolution and key not in current and next_event == float("inf")
                      and instant(stamp) >= started - 1 and -2 <= time.time() - instant(stamp) < 120)
            if opened:
                current.add(key)
                msg_time, msg = fields.get("message", (None, None))
                if msg and msg_time == stamp:
                    item["message"] = msg
            end = min(next_event, instant(resolution) if resolution else float("inf"))
            records = sorted(((t, rec) for (rule, t), rec in lifecycle.items()
                              if rule == key and started <= instant(t) <= end), key=lambda pair: instant(pair[0]))
            ack_at, ack = next(((t, rec) for t, rec in records if rec.get("state") == "acknowledged"), (None, {}))
            escalated_at, escalation = next(((t, rec) for t, rec in records if rec.get("state") == "escalated"), (None, {}))
            escalation_role = routing.escalation(kind)[1] if escalated_at else None
            if escalation_role:
                recipients.add(escalation_role)
                if escalation_role != "MANAGER":
                    responders.add(escalation_role)
            who = ack.get("by")
            if opened and fields.get("acked_by", (None,))[0] == stamp:
                who = who or fields["acked_by"][1] or None
            backup = None
            if opened and key.endswith(":fan"):
                node = key.split(":")[0]
                if node in ("rack_01", "rack_02"):
                    if node not in by_node:
                        by_node[node] = self.equipment(role or "NOC", node)
                    backup = backup_evidence(by_node[node])
                    guidance = ("Backup fan is running. Check the main fan." if backup else
                                "Backup fan failed. Check both fans immediately." if
                                by_node[node]["readings"].get("backup_failed", {}).get("value") == 1 else
                                "Backup fan operation unconfirmed. Check both fans.")
                    item["message"] = f"{NODES[node]} main fan fault. {guidance}"
            result.append(dict(item, id=quote(key + "|" + at, safe=""), active=opened,
                               severity=routing.severity(kind), resolved_at=resolution,
                               resolution_message=events.get((key, resolution), {}).get("message"),
                               recipients=sorted(recipients), team=", ".join(routing.ROLES[r] for r in sorted(primary)),
                               acked_by=who, acknowledged_at=ack_at, escalated_at=escalated_at,
                               escalated_to=routing.ROLES.get(escalation_role), backup_running=backup,
                               response_s=ack.get("seconds"), duration_s=instant(resolution)-started if resolution else None,
                               can_ack=bool(opened and role and role != "MANAGER" and kind != "forecast"
                                            and responders.intersection(ROLE_GROUPS[role])
                                            and not who and self.ack_enabled)))
        priority = {"critical": 0, "warning": 1, "info": 2}
        return sorted(result, key=lambda item: priority[item["severity"]] if item["active"] else 3)

    def incident_details(self, item, role):
        node = item["rule"].partition(":")[0]
        item["peak_inlet_c"] = None
        item["verified_cooling_s"] = None
        if node in {"rack_01", "rack_02"} and role != "SECURITY":
            start = instant(item["at"])
            end = instant(item["resolved_at"]) if item["resolved_at"] else time.time()
            if end > start:
                points = self.rows("telemetry", node=node, since=start, until=end, inlet_peak=True)
                item["peak_inlet_c"] = max((r["_value"] for r in points), default=None)
                if self.mode == "live" and role in ENERGY_ROLES and item["resolved_at"]:
                    receipts = self.rows("cooling_mode", since=start, until=end, receipt=True)
                    if receipts:
                        item["verified_cooling_s"] = receipts[0]["_value"]
        return item

    @property
    def ack_enabled(self):
        return bool(self.env.get("RG_ACK_MQTT_PASSWORD") or
                    (self.mode == "simulation" and self.env.get("SIM_ADMIN_PASS")))

    def acknowledge(self, incident, uid):
        if not incident["can_ack"]:
            raise ApiError(403, "This role cannot acknowledge this incident, or it is already closed.")
        from paho.mqtt import publish
        topic = ("datacenter/central/mobile-ack" if self.env.get("RG_ACK_MQTT_PASSWORD")
                 else "datacenter/central/cmd")
        publish.single(topic, json.dumps({"ack": incident["rule"], "by": "mobile:" + uid}),
                       qos=1, hostname="127.0.0.1", port=int(self.env["MQTT_HOST_PORT"]),
                       auth={"username": self.env.get("RG_ACK_MQTT_USER", "admin"),
                             "password": self.env.get("RG_ACK_MQTT_PASSWORD") or self.env["SIM_ADMIN_PASS"]})

    def latest(self, measurement, role, node=None, hours=1):
        values = {}
        for row in self.rows(measurement, hours, node, latest=True):
            key = row["_field"]
            if node and measurement == "telemetry" and not field_visible(role, node, key):
                continue
            if key not in values or instant(row["_time"]) > instant(values[key]["at"]):
                values[key] = {"value": row["_value"], "at": row["_time"]}
        return values

    def equipment(self, role, node):
        readings = self.latest("telemetry", role, node)
        status = self.latest("status", role, node).get("online")
        at = max((field["at"] for field in readings.values()), key=instant, default=None)
        age = time.time() - instant(at) if at else None
        stale_after, offline_after = ((85, int(self.env.get("ROOM_OFFLINE_S") or 150))
                                      if node == "room" else (30, 60))
        state = ("Offline" if status and status["value"] == 0 else "Awaiting data" if age is None
                 else "Offline" if age >= offline_after else "Stale" if age >= stale_after or age < -2 else "Online")
        # A missing field in the latest packet must not inherit a value from a previous one.
        readings = {k: v for k, v in readings.items() if v["at"] == at and state == "Online"}
        if node == "power" and state == "Online":
            readings.update({k: v for k, v in self.latest("cooling_mode", role).items()
                             if not k.startswith("mobile_") and -2 <= time.time() - instant(v["at"]) < 30})
        info = {"id": node, "name": NODES[node], "state": state, "at": at, "readings": readings}
        if node.startswith("rack_") and role != "SECURITY":
            info["backup_running"] = backup_evidence(info)
        return info

    def details(self, role, node):
        current = self.equipment(role, node)
        predictions = {}
        if role != "SECURITY" and current["state"] == "Online":
            model = self.latest("predictions", role, node)
            fresh = model.get("fresh")
            if fresh and fresh["value"] == 1 and -2 <= time.time() - instant(fresh["at"]) < 120:
                predictions = {k: v for k, v in model.items() if v["at"] == fresh["at"]}
        history = [{"field": v["_field"], "value": v["_value"], "at": v["_time"]}
                   for v in self.rows("telemetry", 1, node, limit=180)
                   if field_visible(role, node, v["_field"]) and
                   (v["_field"] == "inlet_c" if node.startswith("rack_") and role != "SECURITY" else
                    v["_field"] in {"temperature_c", "humidity_pct", "door", "door_open", "door_front",
                                    "door_rear", "supply_c", "return_c", "ac1_rpm", "ac2_rpm"})]
        return {"node": current, "predictions": predictions,
                "history": sorted(history, key=lambda r: instant(r["at"]))}

    def energy(self, role, month=False):
        if role not in ENERGY_ROLES:
            raise ApiError(403, "Energy data is unavailable to this role.")
        daily = self.latest("energy_today", role, hours=25)
        last = max((v["at"] for v in daily.values()), key=instant, default=None)
        daily = {k: v for k, v in daily.items() if v["at"] == last}
        def value(k):
            return daily.get(k, {}).get("value", 0)
        measured = bool(self.mode == "live" and value("comparison_hours") > 0
                        and value("baseline_wh") > 0 and "saved_pct" in daily)
        if not measured:
            daily = {k: v for k, v in daily.items() if not k.startswith(("saved_", "baseline_", "comparison_"))}
        current = self.latest("energy_ratio", role)
        stamp = max((v["at"] for v in current.values()), key=instant, default=None)
        current = {k: v for k, v in current.items()
                   if v["at"] == stamp and -2 <= time.time() - instant(v["at"]) < 30}
        data = {"today": daily, "is_measured": measured, "power": current}
        if month:
            data["month"] = self.latest("kpi_month", role, hours=744)
        return data

    def delivery(self):
        if self.demo_token:
            return "Simulator only · No external notifications"
        telegram = bool(os.getenv("RG_TELEGRAM_CONFIGURED") == "1" or
                        (self.env.get("TELEGRAM_TOKEN") and self.env.get("TELEGRAM_CHAT_ID")))
        return ("Telegram configured" if telegram else "Telegram not configured") + (
            " · Push requires phone permission" if self.firebase else " · No Android push in USB mode")

    def push_loop(self):
        from firebase_admin import messaging
        while True:
            try:
                with closing(self.db()) as db, db:
                    db.execute("DELETE FROM device WHERE updated <= ?", (time.time()-2592000,))
                    db.execute("DELETE FROM sent WHERE token NOT IN (SELECT token FROM device)")
                    devices = db.execute("SELECT token, uid FROM device WHERE updated > ?", (time.time()-2592000,)).fetchall()
                if devices and (self.mode in {"room", "live"} or getattr(self, "push_simulation", False)):
                    for incident in self.incidents():
                        if (not incident["active"] or incident["severity"] not in {"critical", "warning"}
                                or not -2 <= time.time() - instant(incident["at"]) <= 120):
                            continue
                        for token, uid in devices:
                            role = self.roles.get(uid)
                            if role not in ROLE_GROUPS or not ROLE_GROUPS[role].intersection(incident["recipients"]):
                                continue
                            with closing(self.db()) as db, db:
                                if not db.execute("SELECT 1 FROM device WHERE token=? AND uid=?", (token, uid)).fetchone():
                                    continue
                                if db.execute("SELECT 1 FROM sent WHERE token=? AND incident=?", (token, incident["id"])).fetchone():
                                    continue
                                try:
                                    heading = "Simulation" if self.mode == "simulation" else "RackGuard"
                                    # A notification payload can be displayed when Android has backgrounded the app.
                                    messaging.send(messaging.Message(
                                        token=token, android=messaging.AndroidConfig(
                                            priority="high", ttl=timedelta(seconds=120)),
                                        notification=messaging.Notification(
                                            title=heading + " · " + incident["severity"].capitalize(),
                                            body="Open RackGuard to review the incident."),
                                        data={"incident_id": incident["id"], "mode": self.mode}))
                                except messaging.UnregisteredError:
                                    db.execute("DELETE FROM device WHERE token=?", (token,))
                                except Exception:
                                    LOG.warning("Push delivery failed. Retrying while this fault is recent.")
                                else:
                                    db.execute("INSERT OR IGNORE INTO sent VALUES (?,?)", (token, incident["id"]))
            except Exception:
                LOG.warning("Push scan failed. Retrying.")
            time.sleep(4)


def handler(api):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            # Never log pairing codes, identifiers, URLs, cookies or query strings.
            return

        def setup(self):
            super().setup()
            self.connection.settimeout(20)

        def do_GET(self):
            self.handle_request()

        def do_POST(self):
            self.handle_request()

        def handle_request(self):
            if self.path == "/grafana/session":
                if not getattr(api, "handoff", None):
                    return self.send_error(404)
                return api.handoff.open(self, api)
            if self.path.startswith("/grafana/"):
                return mobile_dashboards.proxy_simulator(self, api)
            try:
                payload = self.dispatch()
                status = 200
            except (ApiError, mobile_cooling.CoolingError) as error:
                payload, status = {"error": error.message}, error.status
            except (ValueError, KeyError):
                payload, status = {"error": "Invalid request."}, 400
            except Exception:
                LOG.warning("RackGuard request failed. Check the stack services.")
                payload, status = {"error": "RackGuard backend unavailable."}, 503
            data = json.dumps(payload, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (ConnectionError, TimeoutError):
                self.close_connection = True

        def read_object(self, limit):
            size = int(self.headers.get("Content-Length", 0))
            if not 1 <= size <= limit or self.headers.get("Transfer-Encoding"):
                raise ApiError(400, "Invalid request size.")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ApiError(400, "Invalid request.")
            return payload

        def dispatch(self):
            path = urlsplit(self.path).path
            if path == "/health" and self.command == "GET":
                return {"mode": api.mode}
            uid, email, role = api.identity(self.headers.get("Authorization", ""))
            available = {"room"} if api.mode in {"room", "room-test"} else set(NODES)
            handoff = getattr(api, "handoff", None)
            if path == "/v1/dashboard-ticket" and self.command == "POST":
                if not handoff or role not in api.grafana:
                    raise ApiError(403, "Dashboard pairing unavailable.")
                if self.read_object(64):
                    raise ApiError(400, "Unexpected dashboard settings.")
                expiry = api.pair_until if api.usb_role else float("inf")
                return {"ticket": handoff.issue(role, expiry)}
            if path == "/v1/me" and self.command == "GET":
                return {"email": email, "role": role, "mode": api.mode, "grafana": api.grafana.get(role),
                        "dashboard_handoff": bool(handoff and role in api.grafana),
                        "capabilities": mobile_cooling.capabilities(api, role),
                        "delivery": api.delivery(), "push": bool(api.firebase and (
                            api.mode in {"room", "live"} or getattr(api, "push_simulation", False)))}
            if path == "/v1/cooling":
                if self.command == "GET":
                    return mobile_cooling.status(api, role)
                body = self.read_object(128)
                if set(body) != {"mode"} or not isinstance(body["mode"], str) or body["mode"] not in ("full", "smart"):
                    raise ApiError(400, "Choose full or smart cooling.")
                return mobile_cooling.request(api, role, uid, body["mode"])
            if path == "/v1/overview" and self.command == "GET":
                nodes = [api.equipment(role, n) for n in NODES if n in VISIBLE[role] & available]
                summary = {"nodes": nodes, "incidents": api.incidents(role, nodes), "mode": api.mode,
                           "power": {}, "today": {}, "is_measured": False}
                if role in ENERGY_ROLES and "power" in available:
                    summary["cooling"] = mobile_cooling.status(api, role)
                    summary.update(api.energy(role))
                return summary
            if path == "/v1/energy" and self.command == "GET":
                return api.energy(role, month=True)
            if path.startswith("/v1/nodes/") and self.command == "GET":
                node = path.split("/")[-1]
                if node not in VISIBLE[role] & available:
                    raise ApiError(403, "Equipment is unavailable to this role.")
                return api.details(role, node)
            if path.startswith("/v1/incidents/"):
                incident_id = path.split("/")[-1]
                found = next((i for i in api.incidents(role) if i["id"] == incident_id), None)
                if not found:
                    raise ApiError(404, "Incident unavailable for this account or mode.")
                if self.command == "POST":
                    api.acknowledge(found, uid)
                    return {"submitted": True}
                return api.incident_details(found, role)
            if path == "/v1/device" and self.command == "POST":
                if not api.firebase:
                    raise ApiError(400, "Push registration unavailable.")
                body = self.read_object(4096)
                token = body.get("token")
                if (not isinstance(token, str) or not 10 <= len(token) <= 2048
                        or type(body.get("enabled")) is not bool):
                    raise ApiError(400, "Invalid device registration.")
                with closing(api.db()) as db, db:
                    if body.get("enabled") is True:
                        db.execute("INSERT OR REPLACE INTO device VALUES (?,?,?)", (token, uid, time.time()))
                    else:
                        db.execute("DELETE FROM device WHERE token=? AND uid=?", (token, uid))
                return {"saved": True}
            raise ApiError(404, "Endpoint not found.")

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stack", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--simulator-wifi", help="Bind the demo API to this private Wi-Fi IPv4 address")
    parser.add_argument("--local-simulator", action="store_true")
    parser.add_argument("--usb-role", choices=tuple(ROLE_GROUPS),
                        help="Trusted local operator role for this live USB session only")
    parser.add_argument("--preview-dashboards", action="store_true",
                        help="Expose the disposable simulator Grafana UI under /grafana/")
    parser.add_argument("--test-push", action="store_true", help="Enable explicitly labeled simulator pushes")
    args = parser.parse_args()
    env = read_env(args.stack / ".env")
    demo = os.getenv("RG_SIMULATOR_CODE") if args.local_simulator else None
    if args.local_simulator and (env["RACKGUARD_MODE"] != "simulation" or not demo or len(demo) < 20):
        parser.error("Local simulator access requires simulation mode and RG_SIMULATOR_CODE of at least 20 characters.")
    if demo and args.test_push:
        parser.error("Simulator push testing requires Firebase authentication.")
    if args.usb_role and (env["RACKGUARD_MODE"] != "live" or args.test_push or args.local_simulator
                          or args.simulator_wifi or args.port != 8765):
        parser.error("--usb-role requires live mode on 127.0.0.1:8765 without simulator authentication.")
    if args.preview_dashboards and not demo:
        parser.error("The preview proxy is only for a local simulator.")
    bind = "127.0.0.1"
    if args.simulator_wifi:
        address = ipaddress.IPv4Address(args.simulator_wifi)
        if not demo or not any(address in ipaddress.IPv4Network(network)
                               for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            parser.error("Wi-Fi binding requires local simulator mode and a private Wi-Fi IPv4 address.")
        bind = str(address)
    origin = f"http://{bind}:{args.port}"
    base = (origin + "/grafana" if args.preview_dashboards else
            "http://127.0.0.1:18765" if args.usb_role else None)
    api = Gateway(env, args.stack / "mobile.sqlite3", demo, usb_role=args.usb_role, local_base=base)
    server = ThreadingHTTPServer((bind, args.port), handler(api))
    if base:
        try:
            for attempt in range(3):
                try:
                    user, password = mobile_dashboards.ensure_viewer(args.stack, env)
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    print("Waiting for the local Grafana Viewer login...", flush=True)
                    time.sleep(2)
            api.viewer_name = user
            api.handoff = mobile_dashboards.ViewerHandoff(origin, user, password)
            if args.preview_dashboards:
                api.preview_origin = origin
            print("Grafana Viewer login (private)  ", user, "   Password  ", password, flush=True)
        except Exception:
            api.grafana = {}
            print("No Grafana viewer. Check the local Grafana login and Viewer access. The API remains available.", flush=True)
    if args.usb_role:
        print("Live USB only. The laptop operator assigned", args.usb_role, "for up to four hours.", flush=True)
        print("Private pairing code  ", api.usb_code, flush=True)
        print("USB routes needed on this laptop:", flush=True)
        print("adb reverse tcp:8765 tcp:8765", flush=True)
        print("adb reverse tcp:18765 tcp:" + env["GRAFANA_HOST_PORT"], flush=True)
    if demo:
        print("Simulation codes for this window only", flush=True)
        for name, code in {"NOC": demo, **api.demo_codes}.items():
            print(f"{name:<12}  {code}", flush=True)
    if api.firebase:
        if args.test_push and api.mode != "simulation":
            parser.error("--test-push is for simulation only.")
        if args.test_push:
            api.push_simulation = True
        Thread(target=api.push_loop, daemon=True).start()
    logging.basicConfig(level=logging.INFO)
    print(f"RackGuard Mobile API / {api.mode} / http://{bind}:{args.port}", flush=True)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    main()
