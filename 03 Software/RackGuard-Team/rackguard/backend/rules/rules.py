# rules.py - alert rules, automatic actions, smart cooling, AC lead/lag (N+1), underutilised-rack check, energy report,
#            role-based Telegram alerts (severity, recipients, escalation, acknowledgement log), daily summary,
#            monthly KPI report, operator buttons and commands, action log, e-mail
import json, logging, os, smtplib, ssl, threading, time
from math import isfinite
from collections import deque
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from queue import Full, Queue
from zoneinfo import ZoneInfo
import requests
import paho.mqtt.client as mqtt
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS
from telemetry import ROOM_ONLY, SIMULATION, object_payload, permitted_node, telemetry, turning
import routing
import agent
import procedures

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("rules")

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_USER = os.getenv("MQTT_USER", "backend")
MQTT_PASS = os.getenv("MQTT_PASS", "")
INFLUX_URL = os.getenv("INFLUX_URL", "http://influxdb:8086")
INFLUX_TOKEN = os.getenv("INFLUX_TOKEN", "")
INFLUX_ORG = os.getenv("INFLUX_ORG", "zewail")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "serverroom")
TG_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_TLS_CA = os.getenv("MQTT_TLS_CA", "")           # path to the broker's CA file -> TLS on port 8883 (deployment)
SMTP_HOST = os.getenv("SMTP_HOST", "")               # e-mail alerts, as most sites' NOC uses (Telegram may be blocked)
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
ALERT_EMAIL = os.getenv("ALERT_EMAIL", "")
# ---- people: who gets which alert (Scope doc 6.5). TG_CHAT_<ROLE> per role, TG_LANG_<ROLE> = en | ar | both ----
WORK_START, WORK_END = int(os.getenv("WORK_START", "8")), int(os.getenv("WORK_END", "18"))  # Sun-Thu; doors outside = security
REPORT_HOUR = int(os.getenv("REPORT_HOUR", "8"))     # daily summary (and monthly KPI report on the 1st) at 08:00 Cairo
ESCALATION_SCALE = float(os.getenv("ESCALATION_SCALE", "1"))  # demo: 0.1 = escalation times divided by 10

# ---- thresholds (see Revised Scope doc, Section 4) ----
T_HIGH = 27.0                                        # our chosen threshold: upper end of the ASHRAE recommended inlet range
OVERHEAT_S = 60                                      # confirmation time before alerting
HOTSPOT_C = 3.0                                      # a rack this much hotter than the others = hotspot
DOOR_OPEN_S = 300
OFFLINE_S = 60
ROOM_OFFLINE_S = int(os.getenv("ROOM_OFFLINE_S", "150"))  # G2 summaries come once a minute: 2.5 x, so one late frame is not "offline"
EXPECTED_RACKS = () if ROOM_ONLY else tuple(filter(None, os.getenv("RACK_NODES", "rack_01,rack_02").split(",")))
AC_OFF_RPM = float(os.getenv("AC_OFF_RPM", "500"))   # supply fan below this = "AC" off (set from baseline, 6.3)
FAN_FAIL_RPM = int(os.getenv("FAN_FAIL_RPM", "200"))  # match rack_node/config.h
BACKUP_OK_RPM = int(os.getenv("BACKUP_OK_RPM", "500"))
AC_DELTA_C = 3.0                                     # return minus supply air must be at least this (prototype value, to validate)
AC_CHECK_S = 120
RACK_LIMIT_W = float(os.getenv("RACK_LIMIT_W", "30"))  # simulated DC supply limit per rack, W
# ---- smart cooling: the "AC" follows the hottest rack instead of running at full power ----
AC_TARGET_LOW, AC_TARGET_HIGH = 24.0, 25.5           # keep the hottest inlet in this band (below the 27 C limit)
SUPPLY_MIN = 50                                      # % - same floor as the power node
AC_FIXED_LOW = int(os.getenv("AC_FIXED_LOW", str(SUPPLY_MIN)))  # % - AC speed in "low" mode (three-way test "Fixed low" only)
AC_STEP_S = 20                                       # one adjustment every 20 s (the power node falls back to 100 % after 60 s of silence)
# ---- two AC units: lead/lag rotation and automatic switchover (N+1) ----
AC_UNITS = int(os.getenv("AC_UNITS", "2"))
AC_ROTATE_S = int(os.getenv("AC_ROTATE_S", "86400"))  # swap the duty unit every 24 h (demo: 600)
AC_SPINUP_S = 10                                     # a unit must turn within 10 s of being switched on
AC_HANDOVER_S = 30                                   # both units run for 30 s during a rotation, so cooling never stops
# ---- idle servers ----
IDLE_WINDOW_S = int(os.getenv("IDLE_WINDOW_S", "604800"))  # flat power for 7 days = probably idle (demo: 300)
IDLE_BAND_W = 0.3                                    # "flat" = IT power stays within +/- this many W
IDLE_EXCLUDE = set(filter(None, os.getenv("IDLE_EXCLUDE", "").split(",")))  # racks with known steady workloads
# ---- sound ----
ROOM_NOISE_RACKS = 2                                 # this many racks louder at once = room noise, not one fan
# ---- energy and cost ----
PRICE_PER_KWH = float(os.getenv("PRICE_PER_KWH", "0"))       # your tariff (EGP per kWh); 0 = no cost line
FULL_COOLING_W = float(os.getenv("FULL_COOLING_W", "0"))     # cooling power with everything at 100 % (three-way test "Fixed high")
FULL_AC_W = float(os.getenv("FULL_AC_W", "0"))               # one AC unit at 100 % (step 6.3): fan affinity law reference

influx = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG, timeout=2500)
write_api = influx.write_api(write_options=SYNCHRONOUS)

latest = {}          # node -> last telemetry (+ "_t" arrival time)
online = {}          # node -> True / False from the status topic
lock = threading.Lock()
active = set()       # alerts currently raised
active_details = {}
first_seen = {}      # condition -> time it first became true
ac_mode = os.getenv("AC_MODE", "smart")             # "smart", "full" or "low" (fixed low speed, for the three-way test); changed live on datacenter/central/cmd
supply_cmd = 100
last_ac_step = 0.0
COST_ZONE = ZoneInfo("Africa/Cairo")
TOTALS = ("it_wh", "cooling_wh", "baseline_wh", "comparison_cooling_wh", "observed_seconds", "comparison_seconds")
AC_RUNTIME_FIELDS = ("ac1_runtime_h", "ac2_runtime_h")
DAILY_FIELDS = (*TOTALS, *AC_RUNTIME_FIELDS)
energy = dict(day=datetime.fromtimestamp(time.time(), COST_ZONE).date().isoformat(), **dict.fromkeys(DAILY_FIELDS, 0.0))
previous_power = None
report_now = False
lead = 1                                             # AC unit on duty
rotate_at = time.time() + AC_ROTATE_S
handover_until = 0.0
on_since = {1: 0.0, 2: 0.0}                          # when each unit was last switched on
failed = {1: False, 2: False}                        # any reason below
spin_fail = {1: False, 2: False}                     # switched on but not turning
nocool = {1: False, 2: False}                        # turning but not cooling (alarm contact or no supply/return difference)
units_now = (1,)
last_ac_cmd = (None, 0.0)                            # (command, time sent)
mobile_request = None                                # mutated only under lock
last_mobile_issue = 0.0
mobile_ids = deque(maxlen=128)
flat = {}                                            # rack -> [reference W, flat since]
idle_kept = set()                                    # racks an operator reviewed and chose to keep running
acked = {}                                           # alert key -> who acknowledged it
raised_at = {}                                       # alert key -> time it started
acked_at = {}                                        # alert key -> time it was acknowledged
alert_kind = {}                                      # alert key -> alert type (routing.TYPES)
working_on = {}                                      # node -> (until, person, reason): planned work, small alerts wait
held_back = set()                                    # alert keys not sent because of planned work
work_lock = threading.RLock()
last_beat = 0.0
escalated = set()                                    # alert keys already escalated
incidents = deque(maxlen=500)                        # finished alerts, for the daily summary when InfluxDB is unreachable
yesterday_energy = {}                                # energy totals of the previous day, for the daily summary
last_daily = None                                    # date the daily summary was last sent
last_monthly = None                                  # (year, month) the monthly report was last sent
clock_off = {}                                       # node -> its clock minus ours, from telemetry "ts" (None = not synced)
CLOCK_TOL_S = 20                                     # beyond this, command ages cannot be trusted
node_sess = {}                                       # node -> id of its current MQTT connection, from telemetry "sess"
node_seq = {}
rack_commands = {}
notifications = Queue(maxsize=100)
ai_jobs = Queue(maxsize=20)                          # incident summaries, written off the alert path
pending_actions = {}                                 # Confirm-button token -> (chat, action, alert, expiry)


def write(point):
    try:
        write_api.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=point)
    except Exception:
        log.exception("Could not write a rules measurement")


def telegram(text, buttons=None, chat=None, silent=False):
    """buttons: list of (label, callback data) shown under the message. chat: None = the NOC chat.
    silent: delivered without a notification sound (info severity)."""
    chat = chat or TG_CHAT
    if str(chat).startswith("-") and buttons:
        buttons = [(label, data) for label, data in buttons if data.startswith("ack|")] or None
    test_chat = os.getenv("RG_TELEGRAM_TEST_CHAT", "").strip() if SIMULATION else ""
    if test_chat and TG_TOKEN:
        enqueue(send_telegram, "[SIMULATION TEST] " + text, None, test_chat, silent)
        return
    if SIMULATION or not TG_TOKEN or not chat:
        log.info("Local notification%s: %s%s", f" to {chat}" if chat and chat != TG_CHAT else "", text,
                 f" · buttons: {[label for label, _ in buttons]}" if buttons else "")
        return
    enqueue(send_telegram, text, buttons, chat, silent)


def enqueue(action, *args):
    try:
        notifications.put_nowait((action, args))
    except Full:
        log.warning("Notification queue full")


def send_notifications():
    while True:
        action, args = notifications.get()
        action(*args)


def send_telegram(text, buttons, chat=None, silent=False):
    data = {"chat_id": chat or TG_CHAT, "text": text[:4000]}
    if silent:
        data["disable_notification"] = "true"
    if buttons:
        data["reply_markup"] = json.dumps({"inline_keyboard": [[{"text": t, "callback_data": c} for t, c in buttons]]})
    try:
        response = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", data=data, timeout=5)
        response.raise_for_status()
        if not response.json().get("ok"):
            log.warning("Telegram did not accept a notification")
    except (requests.RequestException, ValueError):
        log.warning("Telegram notification failed")


def buttons_for(key):
    """The actions an operator can take from an alert, right under the message."""
    b = [("Acknowledge", f"ack|{key}")]
    if key.endswith("_failed") or key == "power:ac_nocool":
        b.append(("Re-test ACs", "retest|"))
    if key.endswith(":idle"):
        b.append(("Keep running", f"keep|{key.split(':')[0]}"))
    return b


def log_action(by, action):
    """Audit log: every operator or automatic action, who did it and when (Grafana 'Action log' table)."""
    write(Point("actions").tag("by", by).field("action", action))
    log.info("action by %s: %s", by, action)


def email(text):
    if SIMULATION or not SMTP_HOST or not ALERT_EMAIL:
        return
    enqueue(send_email, text)


def send_email(text):
    try:
        m = EmailMessage()
        m["Subject"], m["From"], m["To"] = "RackGuard: " + text[:70], SMTP_USER or ALERT_EMAIL, ALERT_EMAIL
        m.set_content(text)
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as s:
            s.starttls(context=ssl.create_default_context())
            if SMTP_USER:
                s.login(SMTP_USER, SMTP_PASS)
            s.send_message(m)
    except (OSError, smtplib.SMTPException) as e:
        log.warning("e-mail failed: %s", e)


def notify(text):
    telegram(text)
    email(text)


def chats():
    """role -> Telegram chat. Read at call time so a missing role falls back to the NOC chat."""
    test_chat = os.getenv("RG_TELEGRAM_TEST_CHAT", "").strip() if SIMULATION else ""
    if test_chat:
        return dict.fromkeys(routing.ROLES, test_chat)
    return routing.chat_table({**os.environ, "TELEGRAM_CHAT_ID": TG_CHAT})


def languages():
    return {role: routing.chat_language(role) for role in routing.ROLES}


def roles_of_chat(chat_id):
    """The roles a Telegram chat stands for (a chat can hold several, e.g. the NOC chat in a one-chat demo)."""
    return {role for role, chat in chats().items() if chat and str(chat) == str(chat_id)}


def send_to_roles(kind, text, roles, buttons=None, prefix=""):
    """One message per chat, in each chat's language; info is delivered silently."""
    silent = routing.severity(kind) == routing.INFO
    for chat, for_roles, lang in routing.deliveries(roles, chats(), languages()):
        telegram(routing.compose(kind, text, for_roles, lang, prefix), buttons, chat=chat, silent=silent)


def alert_log(key, state, roles=(), by="", seconds=None):
    """Alert log (Grafana 'Alert and acknowledgement log'): raised, escalated, acknowledged, resolved."""
    kind = alert_kind.get(key) or routing.alert_type(key)
    p = (Point("alert_log").tag("rule", key).tag("type", kind).tag("severity", routing.severity(kind))
         .field("state", state).field("recipients", ", ".join(roles)).field("by", by or ""))
    if seconds is not None:
        p.field("seconds", float(seconds))
    write(p)


def log_event(key, node, text, is_active):
    p = (Point("events").tag("node", node).tag("rule", key.split(":")[-1])
         .field("message", text).field("active", 1 if is_active else 0))
    write(p)


rack_view = []                                       # one [inlet C or None, short fault text] per rack, for the cooling node's LCD


def rack_display(snap, racks):
    """What the person standing at the equipment needs: each rack's temperature and its most urgent fault.

    Texts are at most 16 characters, one LCD line. An offline rack never shows an old temperature."""
    view = []
    for n in racks:
        d = snap.get(n)
        if d is None:
            view.append([None, "Node offline"])
            continue
        inlet = num(d, "inlet_c")
        checks = (
            (d.get("fan_failed") == 1 and d.get("backup_failed") == 1, "Both fans failed"),
            (d.get("fan_failed") == 1, "Check main fan"),
            (inlet is not None and inlet > T_HIGH, "Too hot now"),
            (d.get("sensor_fault") == 1, "Check sensors"),
            (f"{n}:sound" in active, "Check fan noise"),
            (d.get("door") == 1 or d.get("door_front") == 1 or d.get("door_rear") == 1, "Door open"),
        )
        view.append([None if inlet is None else round(inlet, 1), next((text for bad, text in checks if bad), "")])
    return view


def cmd(node, payload, by="rules"):
    with lock:
        off = clock_off.get(node)
        session = node_sess.get(node)
    if session is None or not client.is_connected():
        return False
    if off is not None and abs(off) <= CLOCK_TOL_S:       # send time: the node ignores a command more than 30 s old
        payload = dict(payload, ts=int(time.time()))      # (left out when the node's clock is unset or wrong, so a valid
                                                          #  command is never refused; local protection does not depend on it)
    if node == "power" and "ac_on" in payload and rack_view:
        payload = dict(payload, racks=rack_view)          # shown on the LCD beside the cooling units
    payload = dict(payload, sess=session)
    result = client.publish(f"datacenter/{node}/cmd", json.dumps(payload), qos=0, retain=False)
    if result.rc != mqtt.MQTT_ERR_SUCCESS:
        return False
    if by != "rules" or "ac_on" not in payload:
        log_action(by, f"{node} <- {json.dumps(payload)}")
    return True


def held(key, condition, seconds):
    """True once `condition` has been true continuously for `seconds`."""
    if not condition:
        first_seen.pop(key, None)
        return False
    first_seen.setdefault(key, time.time())
    return time.time() - first_seen[key] >= seconds


def deliver_alert(key, node, kind, text, prefix=""):
    roles = routing.recipients(kind)
    log.warning("ALERT %s %s -> %s", routing.severity(kind), text, ",".join(roles))
    send_to_roles(kind, text, roles, buttons_for(key), prefix=prefix)
    if routing.severity(kind) != routing.INFO:
        email(f"{routing.severity(kind).upper()}: {text}")
    if routing.severity(kind) == routing.CRITICAL or key.endswith(":fan"):
        try:
            ai_jobs.put_nowait((key, node, text))
        except Full:
            log.warning("Incident summary queue full")
    return roles


def alert(key, node, condition, text, resolved_text=None, *, backup_speed_confirmed=False):
    """Send each alert once when it starts and once when it clears, to the roles in the routing table."""
    now = time.time()
    if condition and key not in active:
        kind = routing.alert_type(key, routing.out_of_hours(datetime.fromtimestamp(now, COST_ZONE), WORK_START, WORK_END))
        active.add(key)
        active_details[key] = (node, text)
        alert_kind[key], raised_at[key] = kind, now
        acked.pop(key, None)
        acked_at.pop(key, None)
        escalated.discard(key)
        with work_lock:
            planned = working_on.get(node)
            quiet = (planned is not None and now < planned[0] and routing.severity(kind) != routing.CRITICAL
                     and (kind in {"door_open", "underutilised"} or backup_speed_confirmed))
            if quiet:
                held_back.add(key)
        log_event(key, node, text, True)
        alert_log(key, "raised", () if quiet else deliver_alert(key, node, kind, text))
    elif condition and key.endswith(":fan") and not backup_speed_confirmed:
        with work_lock:
            send_now = key in held_back
            if send_now:
                held_back.remove(key)
                active_details[key] = (node, text)
        if send_now:
            roles = deliver_alert(key, node, alert_kind[key], text, prefix="BACKUP FAN NOT CONFIRMED")
            alert_log(key, "notified", roles)
    elif not condition and key in active:
        kind = alert_kind.get(key) or routing.alert_type(key)
        with work_lock:
            active.discard(key)
            active_details.pop(key, None)
            quiet = key in held_back
            held_back.discard(key)
        who = acked.pop(key, None)
        start, ack_time = raised_at.pop(key, now), acked_at.pop(key, None)
        done = "Resolved: " + (resolved_text or text.split(". ")[0]) + (f" (acknowledged by {who})" if who else "")
        write(Point("active_alert").tag("node", node).tag("rule", key).field("active", 0).field("message", done))
        roles = routing.recipients(kind)
        if not quiet and routing.severity(kind) == routing.INFO:
            for chat, _, _ in routing.deliveries(roles, chats(), languages()):
                telegram(done, chat=chat, silent=True)
        elif not quiet:
            for chat, _, _ in routing.deliveries(roles, chats(), languages()):
                last_resolved.append((str(chat), key, now))
                telegram(done + f"\nIt took {routing.fmt_duration(now - start)}. "
                         f"To save what fixed it, send /fixed {key} followed by a few words.", chat=chat)
            email(done)
        log_event(key, node, done, False)
        record = dict(key=key, type=kind, severity=routing.severity(kind), text=text,
                      start=datetime.fromtimestamp(start, COST_ZONE).strftime("%H:%M"), end_t=now,
                      by=who, response_s=(ack_time - start) if ack_time else None,
                      duration_s=now - start, escalated=key in escalated)
        incidents.append(record)
        p = (Point("incident").tag("rule", key).tag("type", kind).tag("severity", record["severity"])
             .field("duration_s", float(record["duration_s"])).field("acknowledged", int(who is not None))
             .field("escalated", int(record["escalated"])).field("text", text[:200]))
        if record["response_s"] is not None:
            p.field("response_s", float(record["response_s"]))
        write(p)
        alert_log(key, "resolved", roles, who or "", now - start)
        alert_kind.pop(key, None)
        escalated.discard(key)


MAX_WORK_MIN = 120


def node_from(text):
    """Resolve a configured rack name for maintenance."""
    name = text.casefold()
    number = name.removeprefix("rack").removeprefix("_").strip()
    if not name.startswith("rack") or not number.isascii() or not number.isdigit() or len(number) > 2:
        return None
    node = f"rack_{int(number):02d}"
    return node if node in EXPECTED_RACKS else None


def end_work(node, by, *, expires_by=None):
    """Alerts that are still open after the work are sent now: a forgotten fault must never stay silent."""
    with work_lock:
        planned = working_on.get(node)
        if planned is None or (expires_by is not None and planned[0] > expires_by):
            return None
        del working_on[node]
        left = [(key, text, alert_kind[key]) for key, (owner, text) in sorted(active_details.items())
                if owner == node and key in held_back]
        for key, _, _ in left:
            held_back.remove(key)
    for key, text, kind in left:
        roles = deliver_alert(key, node, kind, text, prefix="STILL OPEN AFTER THE WORK")
        alert_log(key, "notified", roles)
    log_action(by, f"planned work on {node_label(node)} ended, {len(left)} alerts still open")
    return f"Work on {node_label(node)} is finished. " + (f"{len(left)} deferred alert(s) still open." if left else "No deferred alerts are still open.")


def plan_work(text, by):
    """/work rack 1 30 changing the fan | /work rack 1 done"""
    words = text.split()
    size = 2 if len(words) > 1 and words[0].lower() == "rack" else 1
    node = node_from(" ".join(words[:size])) if words else None
    rest = words[size:]
    if node is None or not rest:
        with work_lock:
            windows = sorted(working_on.items())
        now_on = "; ".join(f"{node_label(n)}: {why} ({who}, until {datetime.fromtimestamp(t, COST_ZONE).strftime('%H:%M')})"
                           for n, (t, who, why) in windows)
        return ("Planned work now: " + (now_on or "none") + "\nStart: /work rack 1 30 changing the fan   (30 = minutes)\nFinish: /work rack 1 done")
    if rest[0].lower() == "done":
        return end_work(node, by) or f"There is no planned work on {node_label(node)}."
    if not (rest[0].isascii() and rest[0].isdigit() and len(rest[0]) <= 3 and 1 <= int(rest[0]) <= MAX_WORK_MIN):
        return f"Write the minutes, 1 to {MAX_WORK_MIN}: /work rack 1 30 changing the fan"
    until, why = time.time() + 60 * int(rest[0]), " ".join(rest[1:])[:120] or "planned work"
    with work_lock:
        working_on[node] = (until, by, why)
    log_action(by, f"planned work on {node_label(node)} for {rest[0]} min: {why}")
    return (f"{by} works on {node_label(node)} until {datetime.fromtimestamp(until, COST_ZONE).strftime('%H:%M')}: {why}.\n"
            "Eligible rack maintenance alerts are recorded quietly. Safety and security alerts still come, and automatic protection stays on.")


def check_work(now):
    with work_lock:
        expired = [node for node, (until, _, _) in working_on.items() if now >= until]
    for node in expired:
        result = end_work(node, "rules", expires_by=now)
        if result:
            notify(result)


def beat(now):
    """Dead man's switch: tell an outside service every minute that RackGuard is alive. If this laptop, its power or its
    internet dies, that service sends the alarm, because RackGuard itself no longer can."""
    global last_beat
    url = os.getenv("HEARTBEAT_URL", "").strip()
    if SIMULATION or ROOM_ONLY or not url.startswith("https://") or now - last_beat < 60:
        return
    last_beat = now
    threading.Thread(target=send_beat, args=(url,), daemon=True).start()


def send_beat(url):
    try:
        reply = requests.post(url, timeout=5, allow_redirects=False)
        if not 200 <= reply.status_code < 300:
            log.warning("The outside heartbeat service did not accept the ping")
    except requests.RequestException:
        log.warning("The outside heartbeat service did not answer")


def escalate(now):
    """An alert nobody acknowledged in time goes to the next person (Scope doc 6.5, last column)."""
    for key in sorted(active):
        if key in acked or key in escalated or key not in raised_at or key in held_back:
            continue
        kind = alert_kind.get(key) or routing.alert_type(key)
        after, role = routing.escalation(kind)
        if after is None or now - raised_at[key] < after * ESCALATION_SCALE:
            continue
        escalated.add(key)
        roles = tuple(dict.fromkeys((role, "NOC")))
        text = (active_details.get(key, ("", key))[1]
                + f" Not acknowledged for {routing.fmt_duration(now - raised_at[key])}.")
        send_to_roles(kind, text, roles, buttons_for(key), prefix="ESCALATION")
        email(f"ESCALATION: {text}")
        alert_log(key, "escalated", roles, seconds=now - raised_at[key])
        log_action("rules", f"{key} escalated to {routing.ROLES[role]}")


def num(d, k):
    v = (d or {}).get(k)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def current(now):
    with lock:
        known = set(latest) | set(online)
        fresh = {
            node: dict(data) for node, data in latest.items()
            if online.get(node) is not False and now - data["_t"] < (ROOM_OFFLINE_S if node == "room" else OFFLINE_S)
        }
    return known, fresh


def record_door(node, field, title, data):
    value = data.get(field)
    if value is None:
        return
    alert(f"{node}:{field}", node, value == 1, f"{title} opened. Check access if unexpected.",
          resolved_text=f"{title} closed")


def unit_turning(pw, unit):
    return turning(pw, f"ac{unit}_run", f"ac{unit}_rpm", AC_OFF_RPM)


def supply_turning(pw):
    """True when at least one cooling fan turns, None when the node did not say."""
    if "ac1_run" in pw or "ac2_run" in pw:
        return pw.get("ac1_run") == 1 or pw.get("ac2_run") == 1
    rpm = num(pw, "supply_rpm")
    return None if rpm is None else rpm >= AC_OFF_RPM


def rack_fan_alert(node, name, data, now):
    """A backup command alone says nothing about whether the fan is turning."""
    key = f"{node}:fan"
    fresh = (0 <= now - data.get("_t", 0) < routing.COOLING_FRESH_S
             and 0 <= now - data.get("ts", now) < routing.COOLING_FRESH_S)
    primary = num(data, "fan_rpm")
    recovered = (fresh and data.get("fan_failed") == 0
                 and turning(data, "fan_run", "fan_rpm", FAN_FAIL_RPM) is True)
    if recovered:
        alert(key, node, False, f"{name} primary fan fault.",
              resolved_text=f"{name} primary fan is running again"
              + (f" at {primary:.0f} RPM" if primary is not None else ""))
        return
    if data.get("fan_failed") != 1 and key not in active:
        return
    backup = num(data, "backup_rpm")
    if fresh and data.get("backup_failed") == 1:
        detail = "The backup fan also failed. Inspect both fans immediately."
    elif (fresh and data.get("backup_on") == 1 and data.get("backup_failed") == 0
          and turning(data, "backup_run", "backup_rpm", BACKUP_OK_RPM) is True):
        detail = "Backup fan is running. Check the main fan."
        if backup is not None:
            detail += f" Backup speed is {backup:.0f} RPM."
    else:
        detail = "Backup fan operation is unconfirmed. Check both fans immediately."
    speed = f" ({primary:.0f} RPM)" if fresh and primary is not None else ""
    text = f"{name} primary fan fault{speed}. {detail}"
    alert(key, node, True, text, backup_speed_confirmed=(
        fresh and data.get("backup_on") == 1 and data.get("backup_failed") == 0
        and backup is not None and backup >= BACKUP_OK_RPM))
    # Keep the active view and later escalations current during backup spin-up.
    active_details[key] = (node, text)


def fan_text(data):
    if data.get("fan_rpm") is not None:
        return f"{data['fan_rpm']} RPM"
    return {1: "running", 0: "stopped"}.get(data.get("fan_run"), "?")


def node_label(node):
    if node.startswith("rack_"):
        return f"Rack {int(node.split('_')[1])}"
    return "Cooling power node" if node == "power" else "Room"


def evaluate():
    now = time.time()
    known, snap = current(now)
    racks = sorted(set(EXPECTED_RACKS) | {n for n in known if n.startswith("rack_")})
    for n in sorted(known):
        alert(f"{n}:offline", n, n not in snap,
              "Room offline or fresh readings unavailable. Check Node 4 power and Wi-Fi." if n == "room"
              else f"{n} offline or awaiting fresh readings.",
              resolved_text="Room online. Fresh sensor readings received" if n == "room"
              else f"{node_label(n)} is back online. Fresh readings received")
    for n in snap:
        if n == "room":
            continue
        off = clock_off.get(n)
        alert(f"{n}:clock", n, held(f"{n}:clock", off is None or abs(off) > CLOCK_TOL_S, 60),
              f"{n} clock {'not set (no NTP)' if off is None else f'{off:+.0f} s from the central node'}. Check NTP.",
              resolved_text=f"{node_label(n)} clock alert cleared")

    inlets = {n: num(snap[n], "inlet_c") for n in racks if n in snap}
    loud_only = [n for n in inlets if snap[n].get("sound_abnormal") == 1 and snap[n].get("sound_cause") == 1]
    room_noise = len(loud_only) >= ROOM_NOISE_RACKS
    for n, inlet in inlets.items():
        d = snap[n]
        name = node_label(n)
        rack_fan_alert(n, name, d, now)
        if "state" in d:
            alert(f"{n}:degraded", n, d["state"] == 2,
                  f"{name} DEGRADED: required ventilation is unavailable and simulated heat is off. Inspect both fans.",
                  resolved_text=f"{name} left degraded mode. Check current fan readings")
        alert(f"{n}:sensor", n, d.get("sensor_fault") == 1,
              f"{name}: temperature sensor fault. Check the sensor wiring and verify heat is off.",
              resolved_text=f"{name} temperature sensor alert cleared")
        hot = held(f"{n}:hot", inlet is not None and inlet > T_HIGH, OVERHEAT_S)
        alert(f"{n}:hot", n, hot, f"{name} inlet above {T_HIGH} C. Check airflow at {name}.",
              resolved_text=f"{name} high inlet temperature alert cleared")
        others = [v for r, v in inlets.items() if r != n and v is not None]
        hotspot = inlet is not None and bool(others) and inlet > sum(others) / len(others) + HOTSPOT_C
        alert(f"{n}:hotspot", n, held(f"{n}:hotspot", hotspot, OVERHEAT_S),
              f"{name} is a hotspot. Check blocked vents and airflow.",
              resolved_text=f"{name} hotspot alert cleared")
        cause = d.get("sound_cause", 0)
        abnormal = d.get("sound_abnormal") == 1 and not (room_noise and cause == 1)
        dev = num(d, "hf_dev_db" if cause >= 2 else "sound_dev_db")
        detail = f" ({dev:+.1f} dB against baseline)" if dev is not None else ""
        alert(f"{n}:sound", n, abnormal,
              f"{name}: abnormal fan acoustics at comparable speed{detail}. Inspect the fan.",
              resolved_text=f"{name} fan noise alert cleared")
        for field, side in (("door_front", "front"), ("door_rear", "rear")):
            record_door(n, field, f"{name} {side} door", d)
        door = d.get("door") == 1 or d.get("door_front") == 1 or d.get("door_rear") == 1
        alert(f"{n}:door", n, held(f"{n}:door", door, DOOR_OPEN_S),
              f"{name} door open for more than {DOOR_OPEN_S // 60} min. Close the door to restore aisle airflow.",
              resolved_text=f"{name} prolonged door opening alert cleared")
        watts = num(d, "power_w")
        alert(f"{n}:power", n, watts is not None and watts > 0.8 * RACK_LIMIT_W,
              f"{name} draws {watts or 0:.1f} W, above 80% of its {RACK_LIMIT_W} W limit. Do not add load.",
              resolved_text=f"{name} power limit alert cleared")

    room = snap.get("room")
    if room:
        record_door("room", "door_open", "Main entrance", room)
        if "sensor_ok" in room:
            alert("room:sensor", "room", room["sensor_ok"] == 0,
                  "Room DHT22 sensor fault. Check the sensor and wiring.",
                  resolved_text="Room DHT22 healthy. Sensor readings restored")
        temperature = num(room, "temperature_c")
        if temperature is not None and room.get("sensor_ok", 1) == 1:
            room_hot = temperature > 27.5 if "room:hot" in active else temperature >= 28.0
            alert("room:hot", "room", room_hot, "Room temperature is at or above 28 °C. Check room ventilation.",
                  resolved_text="Room temperature returned to 27.5 °C or below")
    humidity = num(room, "humidity_pct") if room and room.get("sensor_ok", 1) == 1 else None
    sustained_humidity = held("room:humid", humidity is not None and 65 <= humidity <= 100, 300)
    if humidity is not None and 0 <= humidity <= 100:
        humid = humidity >= 60 if "room:humid" in active else sustained_humidity
        alert("room:humid", "room", humid, f"Room humidity is {humidity:.0f}%. Check the cooling units and the door.",
              resolved_text="Room humidity returned below 60%")
    pw = snap.get("power")
    if pw:
        blowing = supply_turning(pw)
        no_rpm = blowing is False
        delta = num(pw, "delta_c")
        good_inlets = [v for v in inlets.values() if v is not None]
        weak = (blowing is True and pw.get("sensor_fault") == 0
                and delta is not None and delta < AC_DELTA_C and supply_cmd == 100
                and bool(good_inlets) and max(good_inlets) > AC_TARGET_HIGH)
        if held("power:ac_weak", weak, AC_CHECK_S) and len(units_now) == 1:
            nocool[units_now[0]] = True
            first_seen.pop("power:ac_weak", None)
        ac_control(snap, EXPECTED_RACKS, pw, now)
        installed = range(1, AC_UNITS + 1)
        all_failed = all(failed[u] for u in installed)
        ac_off = held("power:ac_off", no_rpm, 10) and (all_failed or AC_UNITS == 1)
        no_cooling = all_failed or held("power:ac_weak2", weak, 2 * AC_CHECK_S)
        alert("power:ac_off", "power", ac_off, "No AC unit is running. Check both cooling units immediately.",
              resolved_text="AC shutdown alarm cleared. Verify current fan speeds")
        alert("power:ac_nocool", "power", no_cooling, "No AC unit is cooling. Check cooling units and verify auxiliary ventilation.",
              resolved_text="Cooling alarm cleared. Check supply and return temperatures")
        if "mains_ok" in pw:
            alert("power:mains", "power", pw["mains_ok"] == 0,
                  "Mains failure (simulated). Non-critical heat loads are limited to 30%.",
                  resolved_text="Power node reports mains power restored")
    else:
        for unit in (1, 2):
            key = f"power:ac{unit}_failed"
            if key in active:
                active_details[key] = ("power", f"AC {unit} fault remains open. Check both units. "
                                       "Standby operation is unconfirmed.")
    for n in racks:
        if n not in snap:
            if f"{n}:fan" in active:
                rack_fan_alert(n, node_label(n), {}, now)
            for kind in ("hot", "hotspot", "door"):
                first_seen.pop(f"{n}:{kind}", None)
            continue
        payload = {
            "backup_fan": int(any(k in active for k in (f"{n}:hot", "power:ac_off", "power:ac_nocool"))),
        }
        if pw is not None and "mains_ok" in pw:
            payload["mains_ok"] = pw["mains_ok"]
        last_payload, last_session, last_sent = rack_commands.get(n, (None, None, 0))
        session = snap[n].get("sess")
        if (payload != last_payload or session != last_session or now - last_sent >= AC_STEP_S) and cmd(n, payload):
            rack_commands[n] = (payload, session, now)
    account_energy(snap, time.monotonic())
    idle_check(snap, [n for n in racks if n in snap], now)
    escalate(now)
    scheduled_reports(now)
    active_points = [active_point(key, node, message, now) for key, (node, message) in active_details.items()]
    non_info = sum(routing.severity(alert_kind.get(key) or routing.alert_type(key)) != routing.INFO
                   for key in active_details)
    active_points.append(Point("rules_health").field("open_alerts", non_info))
    write(active_points)


def active_point(key, node, message, now):
    """One open alert for the NOC table: severity, team in charge, who acknowledged it and how long it has been open."""
    kind = alert_kind.get(key) or routing.alert_type(key)
    _, primary, *_ = routing.TYPES[kind]
    return (Point("active_alert").tag("node", node).tag("rule", key).tag("severity", routing.severity(kind))
            .field("active", 1).field("message", message).field("team", ", ".join(routing.ROLES[r] for r in primary))
            .field("acked_by", acked.get(key, "")).field("age_s", float(now - raised_at.get(key, now))))


def live_power(sample, now):
    """Require one complete, recent, synchronized power-node packet."""
    return (sample is not None and not sample.get("buffered")
            and all(k in sample for k in ("_t", "ts", "boot", "sess", "seq", "supply_pwm"))
            and all(0 <= now - sample[k] < routing.COOLING_FRESH_S for k in ("_t", "ts"))
            and all(f"ac{u}_{k}" in sample for u in (1, 2) for k in ("on", "alarm"))
            and all(unit_turning(sample, u) is not None for u in (1, 2)))


class CoolingConfirmation:
    """Track one accepted mode request against the power node's own fan measurements (RPM, or fan power without a speed wire)."""
    def __init__(self, body, sample, now):
        self.id, self.mode, self.issued = body["id"], body["mode"], body["issued"]
        self.accepted, self.sent, self.finished = now, None, 0.0
        self.baseline = self.latest = sample
        self.status = "waiting"
        self.count = 0

    def fail(self, now):
        if self.status != "unconfirmed":
            self.status, self.finished = "unconfirmed", now

    def active(self, now):
        if (ac_mode != self.mode or now < self.accepted or not live_power(self.latest, now)
                or (not self.finished and now - self.issued >= routing.COOLING_TIMEOUT_S)):
            self.fail(now)
        return self.status != "unconfirmed"

    def needs_command(self, speed):
        return self.status == "waiting" and self.sent is None and (self.mode == "smart" or speed == 100)

    def running(self, data):
        return (all(data[f"ac{u}_on"] == int(u in self.units) for u in (1, 2))
                and all(unit_turning(data, u) and data[f"ac{u}_alarm"] == 0
                        for u in self.units))

    def commanded(self, units, speed, now):
        if not self.active(now) or not self.needs_command(speed):
            return
        self.units, self.sent = units, now
        if not self.running(self.latest) or not self.running(self.baseline):
            self.fail(now)
            return
        # Do not attribute an increase that happened before dispatch to this request.
        self.already_full = max(self.baseline["supply_pwm"], self.latest["supply_pwm"]) == 100
        self.before = {u: max(self.effort(self.baseline, u), self.effort(self.latest, u)) for u in units}

    @staticmethod
    def effort(data, unit):
        """How hard a fan works: its RPM, or its measured power in W when it has no speed wire."""
        value = data.get(f"ac{unit}_rpm", data.get(f"ac{unit}_w"))
        return 0.0 if value is None else value

    def observe(self, data):
        now = data["_t"]
        if not self.active(now):
            return
        if (not live_power(data, now) or any(data[k] != self.baseline[k] for k in ("boot", "sess"))
                or data["seq"] <= self.latest["seq"] or data["ts"] < self.latest["ts"]):
            self.fail(now)
            return
        previous = self.latest
        self.latest = data
        if self.sent is None:
            return
        if not self.running(data):
            self.fail(now)
            return
        if min(now, data["ts"]) <= self.sent or data["ts"] <= previous["ts"]:
            return
        if self.mode == "smart":
            if not self.finished:
                self.status, self.finished = "restored", now
            return
        # Two distinct post-command samples. Each duty fan must rise above
        # both the 100 RPM noise floor and a 5% change, even during handover.
        # Without a speed wire the measured fan power must rise by 15% and 0.05 W.
        faster = all(self.effort(data, u) - was >= (max(100, was * 0.05) if f"ac{u}_rpm" in data else max(0.05, was * 0.15))
                     for u, was in self.before.items())
        if data["supply_pwm"] != 100 or not (self.already_full or faster):
            self.count = 0
            if self.finished:
                self.fail(now)
            return
        self.count += 1
        if self.count >= 2 and not self.finished:
            self.status = "already_full" if self.already_full else "confirmed"
            self.finished = now


def cooling_point(now):
    """Write mode and its matching receipt together, independently of energy coverage."""
    with lock:
        req = mobile_request
        if req and req.active(now) and req.sent is not None:
            if req.units != units_now or any(failed[u] for u in req.units) or (req.mode == "full" and supply_cmd != 100):
                req.fail(now)
        return (Point("cooling_mode").field("control_mode", ac_mode)
                .field("duty_unit", int(lead)).field("commanded_speed_pct", int(supply_cmd))
                .field("mobile_request_id", req.id if req else "")
                .field("mobile_status", req.status if req else "idle")
                .field("mobile_accepted_at", float(req.accepted if req else 0))
                .field("mobile_sample_at", float(req.latest["ts"] if req else 0))
                .field("mobile_finished_at", float(req.finished if req else 0))
                .field("mobile_simulated", int(SIMULATION)))


def ac_control(snap, racks, pw, now):
    """Which AC units run (lead/lag rotation, N+1 switchover) and how fast (smart cooling)."""
    global supply_cmd, last_ac_step, lead, rotate_at, handover_until, last_ac_cmd, units_now, rack_view
    other = 2 if lead == 1 else 1
    # 1. unit health: a unit switched on for AC_SPINUP_S that does not turn has failed
    for u in ((1, 2) if AC_UNITS == 2 else (1,)):
        on, turns = pw.get(f"ac{u}_on") == 1, unit_turning(pw, u)
        if on and on_since[u] == 0:
            on_since[u] = now
        if not on:
            on_since[u] = 0
        if on and turns is not None:
            if turns:
                spin_fail[u] = False
            elif now - on_since[u] > AC_SPINUP_S:
                spin_fail[u] = True
        alarm = pw.get(f"ac{u}_alarm") == 1                # the unit's own fault contact (compressor, refrigerant, filter)
        failed[u] = spin_fail[u] or alarm or nocool[u]
    # 2. which units run
    if AC_UNITS == 1:
        units = (1,)
    elif failed[lead] and not failed[other]:
        lead, other = other, lead                        # N+1: the standby takes over at once
        rotate_at, handover_until = now + AC_ROTATE_S, 0
        units = (lead,)
    elif failed[lead] and failed[other]:
        units = (1, 2)                                   # both failed: keep trying both
    elif handover_until and now >= handover_until:
        handover_until, rotate_at = 0, now + AC_ROTATE_S
        if not failed[other]:                            # rotation done: the new unit is on duty
            lead, other = other, lead
            log_event("power:ac_rotation", "power", f"AC rotation: AC {lead} now on duty", False)
        units = (lead,)                                  # a unit that failed its test run stays on standby
    elif handover_until or now >= rotate_at:             # also re-tests a failed standby unit after repair
        handover_until = handover_until or now + AC_HANDOVER_S
        units = (1, 2)                                   # both run during the handover
    else:
        units = (lead,)
    calm = all(snap.get(r, {}).get("state") == 0 and snap[r].get("sensor_fault") == 0 for r in racks)
    inlets = [num(snap.get(r), "inlet_c") for r in racks]
    doubt = not calm or None in inlets or not racks or pw.get("sensor_fault") != 0
    if doubt and (AC_UNITS == 1 or failed[1] == failed[2]):
        units = (1, 2) if AC_UNITS == 2 else (1,)        # any doubt: every unit on, full speed
    # 3. speed (smart cooling), one step every AC_STEP_S
    with lock:
        mode, request = ac_mode, mobile_request
    if doubt or all(failed[u] for u in range(1, AC_UNITS + 1)):
        supply_cmd = 100
    elif now - last_ac_step >= AC_STEP_S:
        last_ac_step = now
        if doubt or mode == "full":
            new = 100
        elif mode == "low":
            new = AC_FIXED_LOW                           # three-way test "Fixed low": fixed speed, no adjustment
        elif max(inlets) > AC_TARGET_HIGH:
            new = min(100, supply_cmd + 20)              # warming up: speed up fast
        elif max(inlets) < AC_TARGET_LOW:
            new = max(SUPPLY_MIN, supply_cmd - 10)       # cool enough: save energy slowly
        else:
            new = supply_cmd
        if new != supply_cmd:
            log.info("smart cooling: hottest inlet %s C, AC %d%% -> %d%%", max(inlets) if not doubt else "?", supply_cmd, new)
        supply_cmd = new
    # 4. send when something changed, and at least every AC_STEP_S so the node never times out
    units_now = units
    command = {"ac_on": [int(1 in units), int(2 in units)], "supply_pwm": supply_cmd}
    command_key = (command, pw.get("sess"))
    faults_before = [fault for _, fault in rack_view]
    rack_view = rack_display(snap, racks)
    new_fault = [fault for _, fault in rack_view] != faults_before      # a new rack fault reaches the LCD at once
    with lock:
        verify = request is not None and request is mobile_request and request.needs_command(supply_cmd)
    if verify or new_fault or command_key != last_ac_cmd[0] or now - last_ac_cmd[1] >= AC_STEP_S:
        if cmd("power", command):
            with lock:
                if verify and request is mobile_request:
                    request.commanded(units, supply_cmd, time.time())
            if command_key != last_ac_cmd[0]:
                log_action("rules", f"power <- {json.dumps(command)}")
            last_ac_cmd = (command_key, now)
    write(cooling_point(time.time()))
    # 5. alerts
    if AC_UNITS == 2:
        for u in (1, 2):
            o = 2 if u == 1 else 1
            why = ("not turning while on duty" if spin_fail[u] else
                   "its fault contact is active" if pw.get(f"ac{u}_alarm") == 1 else
                   "turning but not cooling (supply air not colder than return air)")
            other_running = (o in units and not failed[o] and pw.get(f"ac{o}_on") == 1
                             and pw.get(f"ac{o}_alarm") == 0 and unit_turning(pw, o) is True
                             and 0 <= now - pw.get("_t", 0) < routing.COOLING_FRESH_S
                             and 0 <= now - pw.get("ts", now) < routing.COOLING_FRESH_S)
            response = f"AC {o} is running." if other_running else "Check standby cooling."
            key = f"power:ac{u}_failed"
            text = f"AC {u} failed: {why}. {response} Repair AC {u}, then re-test."
            alert(key, "power", failed[u], text,
                  resolved_text=f"AC {u} fault cleared. Verify operation during re-test")
            if failed[u]:
                active_details[key] = ("power", text)


def span(seconds):
    return f"{seconds // 86400} days" if seconds >= 86400 else f"{seconds // 3600} h" if seconds >= 3600 else f"{seconds // 60} min"


def idle_check(snap, racks, now):
    """A rack whose IT power stays flat for IDLE_WINDOW_S looks underutilised: an info item for the SysAdmin's review."""
    for n in racks:
        w = num(snap.get(n), "heater_w")
        if w is None or w < 0.5 or n in IDLE_EXCLUDE:
            flat.pop(n, None)
            continue
        ref = flat.setdefault(n, [w, now])
        if abs(w - ref[0]) > IDLE_BAND_W:
            flat[n] = [w, now]                           # power moved: the rack is doing work
            idle_kept.discard(n)                         # a reviewed rack is watched again once its load changes
        idle = now - flat[n][1] >= IDLE_WINDOW_S and n not in idle_kept
        name = "Rack " + n.split("_")[1].lstrip("0")
        alert(f"{n}:idle", n, idle,
              f"{name} looks underutilised. Review its servers' CPU and network use. Power flat at {w:.1f} W "
              f"for {span(IDLE_WINDOW_S)} ({w * 24:.0f} Wh per day). Nothing is switched off automatically; "
              f"if it is a steady workload, press Keep running or send /keep {n}.",
              resolved_text=f"{name} underutilisation alert cleared")


def operating_cost(values, tariff):
    """Use a signed comparison over matched smart-mode coverage."""
    it, cool, baseline, matched, covered, comparison = (values[key] for key in TOTALS)
    fields = {"coverage_hours": covered / 3600, "comparison_hours": comparison / 3600}
    if tariff > 0:
        fields.update(cost_egp=(it + cool) * tariff / 1000, cooling_cost_egp=cool * tariff / 1000)
    if baseline > 0:
        saved = baseline - matched
        fields.update(saved_wh=saved, saved_pct=100 * saved / baseline)
        if tariff > 0:
            fields.update(baseline_cost_egp=baseline * tariff / 1000,
                          comparison_cooling_cost_egp=matched * tariff / 1000, saved_egp=saved * tariff / 1000)
            if comparison >= 15 * 60:
                fields["saved_egp_month"] = fields["saved_egp"] * (30 * 86400 / comparison)
    return fields


def account_energy(snap, now):
    """Integrate only intervals with complete, fresh branch measurements."""
    global previous_power, report_now
    if ROOM_ONLY:
        return
    wall = time.time()
    today = datetime.fromtimestamp(wall, COST_ZONE).date().isoformat()
    day_changed = today != energy["day"]
    if day_changed or report_now:
        it, cool = energy["it_wh"], energy["cooling_wh"]
        cost = operating_cost(energy, PRICE_PER_KWH)
        ratio = f" Model energy ratio {(it + cool) / it:.2f}." if it > 0 else ""
        text = f"Energy report {energy['day']}: IT {it:.2f} Wh, cooling {cool:.2f} Wh.{ratio}"
        if "cost_egp" in cost:
            text += f" Cost {cost['cost_egp']:.4f} EGP including {cost['cooling_cost_egp']:.4f} EGP for cooling."
        if "saved_wh" in cost:
            text += f" Cooling difference vs fixed high {cost['saved_wh']:+.2f} Wh ({cost['saved_pct']:+.1f}%)."
        if "saved_egp" in cost:
            text += f" Signed savings {cost['saved_egp']:+.4f} EGP."
        if "saved_egp_month" in cost:
            text += f" At the observed rate, projected 30-day savings {cost['saved_egp_month']:+.2f} EGP."
        notify(text)
        report_now = False
    if day_changed:
        yesterday_energy.clear()
        yesterday_energy.update(energy)
        energy.update(day=today, **dict.fromkeys(DAILY_FIELDS, 0.0))
        previous_power = None

    heaters = [num(snap.get(r), "heater_w") for r in EXPECTED_RACKS]
    fans = [num(snap.get(r), "fan_w") for r in EXPECTED_RACKS]
    supply = num(snap.get("power"), "supply_w")
    sources = [snap.get(n, {}) for n in (*EXPECTED_RACKS, "power")]
    if (not EXPECTED_RACKS or None in heaters or None in fans or supply is None
            or any(wall - src.get("_t", 0) > 20 for src in sources)):
        previous_power = None
        return
    it_w, cooling_w = sum(heaters), sum(fans) + supply
    smart = ac_mode == "smart" and all(snap[r].get("fan_auto") == 1 for r in EXPECTED_RACKS)
    ac_turns = [unit_turning(snap["power"], unit) for unit in (1, 2)]
    if previous_power is not None:
        before, prev_it, prev_cooling, was_smart, previous_turns = previous_power
        elapsed = now - before
        if 0 < elapsed <= 10:
            energy["it_wh"] += (prev_it + it_w) / 2 * elapsed / 3600
            interval_cooling = (prev_cooling + cooling_w) / 2 * elapsed / 3600
            energy["cooling_wh"] += interval_cooling
            energy["observed_seconds"] += elapsed
            for field, prior, current in zip(AC_RUNTIME_FIELDS, previous_turns, ac_turns):
                if prior is not None and current is not None:
                    fractions = int(prior) + int(current)
                    energy[field] += fractions * elapsed / 7200
            if FULL_COOLING_W > 0 and was_smart and smart:
                energy["baseline_wh"] += FULL_COOLING_W * elapsed / 3600
                energy["comparison_cooling_wh"] += interval_cooling
                energy["comparison_seconds"] += elapsed
    previous_power = (now, it_w, cooling_w, smart, ac_turns)

    today_point = Point("energy_today").tag("day", today)
    for name, value in {**{key: energy[key] for key in DAILY_FIELDS}, **operating_cost(energy, PRICE_PER_KWH)}.items():
        today_point.field(name, float(value))
    write(today_point)
    power_point = Point("energy_ratio").field("it_w", float(it_w)).field("cooling_w", float(cooling_w)).field("total_w", float(it_w + cooling_w))
    if energy["it_wh"] > 0 and it_w > 0:
        power_point.field("ratio", (energy["it_wh"] + energy["cooling_wh"]) / energy["it_wh"])
    write(power_point)
    if FULL_AC_W > 0:
        write(Point("ac_affinity").field("predicted_w", len(units_now) * FULL_AC_W * (supply_cmd / 100) ** 3)
              .field("measured_w", float(supply)).field("speed_pct", int(supply_cmd)))


def flux_time(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def flux_rows(query):
    """Run a Flux query and return every record as a dict (raises if InfluxDB cannot be reached)."""
    return [record.values for table in influx.query_api().query(query) for record in table.records]


def load_incidents(start, stop):
    """Finished alerts between two times, from InfluxDB (falls back to this run's memory)."""
    try:
        rows = flux_rows(
            f'from(bucket: {json.dumps(INFLUX_BUCKET)}) |> range(start: {flux_time(start)}, stop: {flux_time(stop)}) '
            f'|> filter(fn: (r) => r._measurement == "incident") '
            f'|> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")')
        out = []
        for r in rows:
            t = r.get("_time")
            out.append(dict(key=r.get("rule"), type=r.get("type"), severity=r.get("severity", routing.WARNING),
                            text=r.get("text") or r.get("rule", ""), by=None, response_s=r.get("response_s"),
                            duration_s=r.get("duration_s"), escalated=bool(r.get("escalated")),
                            start=(t - timedelta(seconds=r.get("duration_s") or 0)).astimezone(COST_ZONE).strftime("%H:%M")
                            if isinstance(t, datetime) else ""))
        return out
    except Exception:
        log.warning("Incidents could not be read from InfluxDB; using this run's memory")
        lo, hi = start.timestamp(), stop.timestamp()
        return [i for i in incidents if lo <= i["end_t"] < hi]


def month_kpis(start, stop):
    """Monthly KPIs for the manager (Scope doc 6.1): every value is measured, none is estimated."""
    k, rng = {}, f'from(bucket: {json.dumps(INFLUX_BUCKET)}) |> range(start: {flux_time(start)}, stop: {flux_time(stop)})'
    try:
        for r in flux_rows(f'{rng} |> filter(fn: (r) => r._measurement == "energy_today") '
                           f'|> group(columns: ["day", "_field"]) |> last() |> group(columns: ["_field"]) |> sum()'):
            if isinstance(r.get("_value"), (int, float)):
                k[r["_field"]] = float(r["_value"])
    except Exception:
        log.warning("Energy KPIs could not be read")
    if k.get("it_wh", 0) > 0:
        k["ratio"] = (k["it_wh"] + k.get("cooling_wh", 0)) / k["it_wh"]
    if k.get("baseline_wh", 0) > 0:
        k["saved_pct"] = 100 * (k["baseline_wh"] - k.get("comparison_cooling_wh", 0)) / k["baseline_wh"]
    if "observed_seconds" in k:
        k["coverage_h"] = k["observed_seconds"] / 3600
    try:                                              # hottest rack inlet per minute
        rows = flux_rows(f'{rng} |> filter(fn: (r) => r._measurement == "telemetry" and r._field == "inlet_c" '
                         f'and r.node =~ /^rack_/) |> toFloat() |> group() |> sort(columns: ["_time"]) '
                         f'|> aggregateWindow(every: 1m, fn: max, createEmpty: false)')
        values = [r["_value"] for r in rows if isinstance(r.get("_value"), (int, float))]
        if values:
            k["in_range_pct"] = 100 * sum(v <= T_HIGH for v in values) / len(values)
            k["max_inlet_c"] = max(values)
    except Exception:
        log.warning("Inlet KPIs could not be read")
    try:                                              # availability: minutes online / minutes the central node was running
        rows = flux_rows(f'{rng} |> filter(fn: (r) => r._measurement == "status" and r._field == "online") '
                         f'|> toFloat() |> aggregateWindow(every: 1m, fn: max, createEmpty: false)')
        minutes, up = set(), {}
        for r in rows:
            minutes.add(r["_time"])
            if r.get("_value", 0) >= 1:
                up[r["node"]] = up.get(r["node"], 0) + 1
            else:
                up.setdefault(r["node"], 0)
        if minutes:
            k["availability"] = {n: 100 * c / len(minutes) for n, c in up.items()}
    except Exception:
        log.warning("Availability could not be read")
    k["incidents"] = routing.incident_stats(load_incidents(start, stop))
    return k


def service_items():
    items = [f"Service AC {u} ({'not turning' if spin_fail[u] else 'not cooling'})"
             for u in (1, 2) if failed[u] or nocool[u]]
    with lock:
        racks = {n: dict(d) for n, d in latest.items() if n.startswith("rack_")}
    items += [f"Replace the primary fan of Rack {int(n.split('_')[1])}" for n, d in sorted(racks.items())
              if d.get("fan_failed") == 1]
    hours = [yesterday_energy.get(f) for f in AC_RUNTIME_FIELDS]
    if all(isinstance(h, (int, float)) for h in hours) and max(hours) > 2 and min(hours) < 0.25 * max(hours):
        items.append("AC run hours are uneven; check the rotation")
    return items


def daily_summary(now):
    stop = datetime.fromtimestamp(now, COST_ZONE)
    info = [active_details[k][1].split(". ")[0] for k in sorted(active)
            if routing.severity(alert_kind.get(k) or routing.alert_type(k)) == routing.INFO and k in active_details]
    ringing = [k for k in sorted(active)
               if routing.severity(alert_kind.get(k) or routing.alert_type(k)) != routing.INFO]
    text = routing.daily_summary_text(stop.strftime("%a %d %b %Y, %H:%M"), yesterday_energy, PRICE_PER_KWH,
                                      load_incidents(stop - timedelta(days=1), stop), ringing, info, service_items())
    send_report(text)
    log_action("rules", "daily summary sent")
    return text


def monthly_report(now, previous=True):
    start, stop, label = routing.month_bounds(datetime.fromtimestamp(now, COST_ZONE), previous)
    k = month_kpis(start, stop)
    text = routing.kpi_text(label, k, PRICE_PER_KWH)
    p = Point("kpi_month").tag("month", start.strftime("%Y-%m")).tag("partial", str(int(not previous)))
    for name, value in k.items():
        if isinstance(value, (int, float)):
            p.field(name, float(value))
    s = k["incidents"]
    for name in ("total", "escalated"):
        p.field(f"incidents_{name}", float(s[name]))
    for name in ("mtta_s", "mttr_s", "acked_pct"):
        if s[name] is not None:
            p.field(name, float(s[name]))
    write(p)
    send_report(text)
    log_action("rules", f"KPI report sent ({label})")
    return text


def send_report(text):
    """Reports go to the manager and the NOC, without a notification sound, and by e-mail."""
    for chat, _, _ in routing.deliveries(routing.recipients("report"), chats(), languages()):
        telegram(text, chat=chat, silent=True)
    email(text)


def scheduled_reports(now):
    global last_daily, last_monthly
    if ROOM_ONLY:
        return
    local = datetime.fromtimestamp(now, COST_ZONE)
    if last_daily is None:                           # first loop: do not resend a summary that is already due
        last_daily = local.date() if local.hour >= REPORT_HOUR else None
        last_monthly = (local.year, local.month) if (local.day > 1 or local.hour >= REPORT_HOUR) else None
        if last_daily is None:
            last_daily = local.date() - timedelta(days=1)
    if routing.due(local, last_daily, REPORT_HOUR):
        last_daily = local.date()
        daily_summary(now)
        if local.day == 1 and last_monthly != (local.year, local.month):
            last_monthly = (local.year, local.month)
            monthly_report(now, previous=True)


def restore_daily_totals():
    """Restore valid intervals already recorded today. Never bridge a restart gap."""
    if ROOM_ONLY:
        return
    day = energy["day"]
    before = (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()
    try:
        query = (f'from(bucket: {json.dumps(INFLUX_BUCKET)}) |> range(start: -49h) '
                 f'|> filter(fn: (r) => r._measurement == "energy_today" and (r.day == "{day}" or r.day == "{before}")) '
                 f'|> last()')
        tables = influx.query_api().query(query)
        for table in tables:
            for record in table.records:
                if record.get_field() in DAILY_FIELDS and isinstance(record.get_value(), (int, float)):
                    target = energy if record.values.get("day") == day else yesterday_energy
                    target[record.get_field()] = float(record.get_value())
        if yesterday_energy:
            yesterday_energy["day"] = before
    except Exception:
        log.warning("Daily energy totals could not be restored")


def accept_mobile_cooling(body):
    """Only a mode request is allowed on the gateway's write-only topic."""
    global ac_mode, last_mobile_issue, mobile_request
    if ROOM_ONLY or set(body) != {"id", "mode", "role", "by", "issued", "simulated"}:
        return
    mode, role, by, token = (body[k] for k in ("mode", "role", "by", "id"))
    issued, now = body["issued"], time.time()
    if (not all(isinstance(v, str) for v in (mode, role, by, token))
            or role not in routing.COOLING_ROLES.get(mode, ()) or body["simulated"] is not SIMULATION
            or not by.startswith("mobile:") or not 7 < len(by) <= 135 or not by.isprintable()
            or len(token) != 32 or any(c not in "0123456789abcdef" for c in token)
            or type(issued) not in (int, float) or not now - 10 < issued <= now):
        return
    with lock:
        sample = latest.get("power")
        if (token in mobile_ids or issued <= last_mobile_issue or online.get("power") is False
                or not live_power(sample, now)):
            return
        last_mobile_issue = issued
        mobile_ids.append(token)
        ac_mode = mode
        mobile_request = CoolingConfirmation(body, sample, now)
    log_action(by, f"AC mode set to {mode} by {role} (mobile request {token})")


def on_disconnect(c, userdata, flags, reason_code, properties):
    with lock:
        if mobile_request:
            mobile_request.fail(time.time())


def on_connect(c, userdata, flags, reason_code, properties):
    log.info("MQTT connected: %s", reason_code)
    if not reason_code.is_failure:
        c.subscribe([("datacenter/+/telemetry", 1), ("datacenter/+/status", 1),
                     ("datacenter/central/cmd", 1), ("datacenter/central/mobile-ack", 1),
                     (routing.COOLING_TOPIC, 1)])


def on_message(c, userdata, msg):
    try:
        root, node, kind = msg.topic.split("/")
        if root != "datacenter":
            return
        if node == "central" and kind == "cmd" and not msg.retain:
            body = object_payload(msg.payload)
            central(body, str(body.get("by", "mqtt admin"))[:64])
            return
        if node == "central" and kind == "mobile-ack" and not msg.retain:
            body = object_payload(msg.payload)
            if set(body) == {"ack", "by"} and isinstance(body["ack"], str) and isinstance(body["by"], str):
                central({"ack": body["ack"]}, body["by"][:64])
            return
        if msg.topic == routing.COOLING_TOPIC:
            if not msg.retain and len(msg.payload) <= 2048:
                accept_mobile_cooling(object_payload(msg.payload))
            return
        if not permitted_node(node):
            return
        with lock:
            if kind == "status" and msg.payload in (b"online", b"offline"):
                online[node] = msg.payload == b"online"
                if not online[node]:
                    latest.pop(node, None)
                    node_sess.pop(node, None)
                    if node == "power" and mobile_request:
                        mobile_request.fail(time.time())
                return
            if kind != "telemetry" or msg.retain:
                return
            now = time.time()
            data = telemetry(msg.payload, now)
            if data.get("buffered") or online.get(node) is False:
                return
            if node == "power" and "buffered" not in data and "buffered" in object_payload(msg.payload):
                # A malformed history flag was dropped by field validation.
                # Do not let that turn a replay into current power evidence.
                return
            seq, boot, session = (data.get(key) for key in ("seq", "boot", "sess"))
            previous = node_seq.get(node)
            if seq is not None and boot is not None:
                if previous and previous[0] == boot and seq <= previous[1]:
                    return
                node_seq[node] = (boot, seq)
            ts = data.get("ts")
            clock_off[node] = ts - now if ts is not None else None
            node_sess[node] = session
            data["_t"] = now
            latest[node] = data
            if node == "power" and mobile_request:
                mobile_request.observe(data)
    except ValueError as exc:
        log.warning("Ignored %s: %s", msg.topic, exc)


def central(body, by):
    """Operator commands, from datacenter/central/cmd or from Telegram. Each one is logged with who sent it."""
    global ac_mode, report_now, rotate_at
    done = []
    if body.get("ac_mode") in ("full", "smart", "low"):
        with lock:
            if mobile_request:
                mobile_request.fail(time.time())
            ac_mode = body["ac_mode"]
            done.append(f"AC mode set to {ac_mode}")
    if body.get("report"):
        report_now = True
        done.append("energy report requested")
    if body.get("ac_retest"):                            # after a repair: run both units now and re-check them
        rotate_at = time.time()
        nocool[1] = nocool[2] = False
        done.append("AC re-test started (both units run, then each is checked)")
    if isinstance(body.get("idle_keep"), str) and body["idle_keep"] in EXPECTED_RACKS:           # operator reviewed an idle alert: steady workload, keep it
        idle_kept.add(body["idle_keep"])
        done.append(f"{body['idle_keep']} marked as a steady workload")
    if isinstance(body.get("ack"), str) and body["ack"] in active and body["ack"] not in acked:
        key, now = body["ack"], time.time()
        acked[key], acked_at[key] = by, now
        response = now - raised_at.get(key, now)
        alert_log(key, "acknowledged", by=by, seconds=response)
        done.append(f"alert {key} acknowledged after {routing.fmt_duration(response)}")
    if body.get("summary"):
        daily_summary(time.time())
        done.append("daily summary sent")
    if body.get("kpi") in ("month", "last"):
        monthly_report(time.time(), previous=body["kpi"] == "last")
        done.append("KPI report sent")
    for d in done:
        log_action(by, d)
    return done


# ---------- AI assistant: read-only tools, incident context, hand-over (Scope doc 6.4) ----------
STATE_NAMES = ["NORMAL", "FAILOVER", "DEGRADED", "RECOVERY"]


def tool_status():
    now = time.time()
    known, snap = current(now)
    out = {"time": datetime.fromtimestamp(now, COST_ZONE).strftime("%Y-%m-%d %H:%M:%S"), "racks": {}, "alerts": []}
    for n in sorted(k for k in known | set(EXPECTED_RACKS) if k.startswith("rack_")):
        d = snap.get(n)
        if d is None:
            out["racks"][n] = "offline or no fresh data"
            continue
        r = {k: d.get(k) for k in ("inlet_c", "outlet_c", "fan_rpm", "fan_run", "backup_run", "backup_on", "power_w", "door_front", "door_rear",
                                    "fan_failed", "sensor_fault", "sound_abnormal") if d.get(k) is not None}
        st = d.get("state")
        r["state"] = STATE_NAMES[st] if isinstance(st, int) and 0 <= st < 4 else st
        r["data_age_s"] = round(now - d["_t"])
        out["racks"][n] = r
    pw = snap.get("power")
    out["cooling"] = "offline or no fresh data" if pw is None else dict(
        {k: pw.get(k) for k in ("ac1_rpm", "ac2_rpm", "ac1_run", "ac2_run", "ac1_alarm", "ac2_alarm", "supply_c", "return_c", "delta_c",
                                "supply_w", "mains_ok") if pw.get(k) is not None},
        mode=ac_mode, duty_unit=lead, units_on=list(units_now), speed_pct=supply_cmd,
        failed_units=[u for u in (1, 2) if failed[u] or nocool[u]], data_age_s=round(now - pw["_t"]))
    room = snap.get("room")
    out["room"] = "offline or no fresh data" if room is None else {
        k: room.get(k) for k in ("temperature_c", "humidity_pct", "door_open", "sensor_ok") if room.get(k) is not None}
    for key in sorted(active):
        kind = alert_kind.get(key) or routing.alert_type(key)
        out["alerts"].append(dict(alert=key, severity=routing.severity(kind), message=active_details.get(key, ("", ""))[1],
                                  team=", ".join(routing.ROLES[r] for r in routing.TYPES[kind][1]),
                                  acknowledged_by=acked.get(key), open_for_s=round(now - raised_at.get(key, now))))
    return out


def tool_history(node, field, minutes=60):
    import telemetry as tm
    minutes = max(1, min(int(minutes or 60), 1440))
    if node not in set(EXPECTED_RACKS) | {"power", "room"} or field not in (set(tm.FIELDS) | set(tm.FLAGS)):
        return {"error": "unknown node or field"}
    every = max(1, minutes // 12)
    rows = flux_rows(f'from(bucket: {json.dumps(INFLUX_BUCKET)}) |> range(start: -{minutes}m) '
                     f'|> filter(fn: (r) => r._measurement == "telemetry" and not exists r.hist and r.node == "{node}" '
                     f'and r._field == "{field}") |> toFloat() '
                     f'|> aggregateWindow(every: {every}m, fn: mean, createEmpty: false)')
    values = [(r["_time"], r["_value"]) for r in rows if isinstance(r.get("_value"), (int, float))]
    if not values:
        return {"node": node, "field": field, "minutes": minutes, "data": "no data"}
    nums = [v for _, v in values]
    return {"node": node, "field": field, "minutes": minutes, "min": round(min(nums), 2), "max": round(max(nums), 2),
            "last": round(nums[-1], 2), "points": [(t.astimezone(COST_ZONE).strftime("%H:%M"), round(v, 2))
                                                   for t, v in values[-12:]]}


def tool_incidents(hours=24):
    hours = max(1, min(int(hours or 24), 168))
    stop = datetime.fromtimestamp(time.time(), COST_ZONE)
    found = load_incidents(stop - timedelta(hours=hours), stop)
    return [{k: (round(v) if isinstance(v, float) else v) for k, v in i.items() if k in
             ("key", "severity", "text", "start", "by", "response_s", "duration_s", "escalated")} for i in found[-20:]]


def tool_procedure(situation):
    found = procedures.find(str(situation))
    return found or {"error": "no written steps for this; known: " + ", ".join(sorted(procedures.STEPS))}


fix_notes = deque(maxlen=200)         # what people wrote with /fixed (also stored in InfluxDB)
last_resolved = deque(maxlen=100)     # (recipient chat, incident key, resolution time)


def load_fix_notes(key):
    """[(time text, person, note)], newest first."""
    try:
        rows = flux_rows(f'from(bucket: {json.dumps(INFLUX_BUCKET)}) |> range(start: -90d) '
                         f'|> filter(fn: (r) => r._measurement == "fix_note" and r.rule == {json.dumps(key)}) '
                         f'|> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")')
        found = [(r["_time"], r.get("by", ""), r.get("note", "")) for r in rows]
    except Exception:
        found = []
    if not found:
        found = [(datetime.fromtimestamp(t, timezone.utc), by, note) for k, t, by, note in fix_notes if k == key]
    return [(t.astimezone(COST_ZONE).strftime("%d %b %H:%M"), by, note) for t, by, note in sorted(found, reverse=True)[:3]]


def tool_past_incidents(alert):
    alert = str(alert)
    if not alert.replace("_", "").replace(":", "").isalnum():
        return {"error": "unknown alert"}
    stop = datetime.fromtimestamp(time.time(), COST_ZONE)
    same = [i for i in load_incidents(stop - timedelta(days=30), stop) if i["key"] == alert]
    took = [i["duration_s"] for i in same if i.get("duration_s")]
    return {"alert": alert, "times_in_30_days": len(same),
            "average_minutes_to_solve": round(sum(took) / len(took) / 60, 1) if took else None,
            "what_people_wrote_that_fixed_it": [dict(when=t, by=b, note=n) for t, b, n in load_fix_notes(alert)]}


def save_fix(note, by, chat, sent_at=None):
    now = time.time()
    recent = {key for recipient, key, resolved in last_resolved
              if recipient == chat and now - resolved <= 1800
              and (not isinstance(sent_at, int) or sent_at >= int(resolved))}
    first, _, rest = " ".join(note.split()).partition(" ")
    target, _, incident_type = first.partition(":")
    if incident_type and (target.startswith("rack_") or target in {"room", "power"}):
        if first not in recent:
            return "That alert has no recent resolution in this chat. Use the alert key shown in a resolution message."
        key, note = first, rest
    elif len(recent) == 1:
        key, note = next(iter(recent)), (first + " " + rest).strip()
    elif recent:
        return "Several alerts resolved here. Use /fixed <alert key> <note>. Recent keys: " + ", ".join(sorted(recent))
    else:
        return "There is no recently resolved alert to add a note to in this chat."
    note = note[:200]
    if not note:
        return "Write what fixed it, for example: /fixed the power connector was loose"
    fix_notes.append((key, now, by, note))
    write(Point("fix_note").tag("rule", key).field("note", note).field("by", by))
    log_action(by, f"{key} fixed: {note}")
    node, _, what = key.partition(":")
    return f"Saved for {node_label(node)} ({what.replace('_', ' ')}): {note}\nNext time this happens, the team will see it."


def tool_kpis(period="this_month"):
    start, stop, label = routing.month_bounds(datetime.fromtimestamp(time.time(), COST_ZONE), period == "last_month")
    k = month_kpis(start, stop)
    k["period"] = label
    k["note"] = "measured during the demo period only"
    return k


TOOLBOX = {"get_status": tool_status, "get_history": tool_history, "list_incidents": tool_incidents, "get_kpis": tool_kpis,
           "get_procedure": tool_procedure, "get_past_incidents": tool_past_incidents}
# assistant action -> (command body, right needed from COMMAND_ROLES or None, button label)
AI_ACTIONS = {
    "ack": (lambda a: {"ack": a}, None, "Acknowledge {alert}"),
    "retest": (lambda a: {"ac_retest": 1}, "retest", "Re-test the AC units"),
    "cooling_full": (lambda a: {"ac_mode": "full"}, "mode", "Cooling to full"),
    "daily_summary": (lambda a: {"summary": 1}, "summary", "Send the daily summary"),
    "kpi_report": (lambda a: {"kpi": "month"}, "kpi", "Send the KPI report"),
}


def incident_context(key, node, text):
    """Plain facts around a critical alert, from the live snapshot (and the last 10 minutes when InfluxDB answers)."""
    s = tool_status()
    lines = [f"Alert: {text} ({datetime.fromtimestamp(raised_at.get(key, time.time()), COST_ZONE).strftime('%H:%M')})"]
    here = s["racks"].get(node) if node.startswith("rack_") else s["cooling"] if node == "power" else s["room"]
    lines.append(f"{node} now: {json.dumps(here, default=str)}")
    if node.startswith("rack_"):
        try:
            h = tool_history(node, "inlet_c", 10)
            if "min" in h:
                lines.append(f"{node} inlet last 10 min: {h['min']} to {h['max']} C, now {h['last']} C")
        except Exception:
            pass
    if node != "power":
        lines.append(f"Cooling now: {json.dumps(s['cooling'], default=str)}")
    others = [f"{a['alert']} ({a['severity']}, {a['open_for_s']} s)" for a in s["alerts"] if a["alert"] != key]
    lines.append("Other open alerts: " + (", ".join(others) if others else "none"))
    return "\n".join(lines)


# What a person should look at first, one line per alert type. Fixed text: it works without the AI.
FIRST_CHECK = {
    "fan": "the main fan's power connector, then anything blocking the blades. Switch its supply off before touching it.",
    "rack_hot": "Is the main fan turning? Is a door open? Then the cooling units.",
    "ac_failed": "Look at the failed unit's status and fan feedback. Notify the cooling lead.",
    "no_cooling": "Contact the cooling lead and watch the hottest rack's temperature.",
    "mains": "Check the reported power status and contact the electrical lead.",
}
SUMMARY_DELAY_S = 8        # the backup fan needs a few seconds to start: say what really happened, not what was asked


def minutes_to_limit(node):
    """The predictor's own estimate (minutes until 27 C), or None when there is no fresh one."""
    try:
        rows = flux_rows(f'from(bucket: {json.dumps(INFLUX_BUCKET)}) |> range(start: -90s) '
                         f'|> filter(fn: (r) => r._measurement == "predictions" and r.node == {json.dumps(node)} '
                         f'and r._field == "eta_overheat_min") |> last()')
        value = rows[0].get("_value") if rows else None
        return value if isinstance(value, (int, float)) and isfinite(value) and value >= 0 else None
    except Exception:
        return None


def situation(key, node):
    """Three short lines for a person who is not in the room: now, what the system already did, what to check first."""
    kind = alert_kind.get(key) or routing.alert_type(key)
    snap = current(time.time())[1]
    lines = []
    if node.startswith("rack_"):
        d = snap.get(node)
        if d is None:
            lines.append(f"Now: no fresh readings from {node_label(node)}.")
        else:
            inlet, outlet = num(d, "inlet_c"), num(d, "outlet_c")
            now = [f"air in {inlet:.1f} °C (limit 27 °C)"] if inlet is not None else []
            if outlet is not None:
                now.append(f"air out {outlet:.1f} °C")
            left = minutes_to_limit(node) if inlet is not None and inlet < T_HIGH else None
            if left is not None:
                now.append(f"about {left:.0f} min to 27 °C")
            if now:
                lines.append(f"Now: {node_label(node)}, " + ", ".join(now) + ".")
            did = []
            if d.get("backup_on") == 1:
                rpm = num(d, "backup_rpm")
                if rpm is not None and rpm >= BACKUP_OK_RPM and d.get("backup_failed") != 1:
                    did.append(f"backup fan started ({rpm:.0f} RPM measured)")
                elif rpm is None and d.get("backup_run") == 1:
                    did.append("backup fan current detected, rotation unverified")
                else:
                    did.append("backup fan switched on, but it is not confirmed running")
            if snap.get("power"):
                did.append(f"cooling demand set to {supply_cmd}%")
            if did:
                lines.append("The system already did: " + ", ".join(did) + ".")
    elif node == "power":
        pw = snap.get("power")
        if pw is None:
            lines.append("Now: no fresh readings from the cooling node.")
        else:
            running = [f"AC {u}" for u in (1, 2) if unit_turning(pw, u)]
            now = "fan activity reported by " + " and ".join(running) if running else "no cooling fan feedback"
            if pw.get("mains_ok") == 0:
                now += ", mains is lost"
            lines.append(f"Now: {now}.")
            hottest = max((t for n, d in snap.items() if n.startswith("rack_")
                           if (t := num(d, "inlet_c")) is not None), default=None)
            if hottest is not None:
                lines.append(f"Hottest rack: {hottest:.1f} °C (limit 27 °C).")
    if kind in FIRST_CHECK and (kind != "fan" or key.endswith(":fan")):
        lines.append("Check first: " + FIRST_CHECK[kind])
    past = load_fix_notes(key)
    if past:
        lines.append(f"Last time ({past[0][0]}): {past[0][2]}")
    lines.append(f"All steps: /steps {procedures.SAME_AS.get(kind, kind)}" if procedures.find(kind) else "")
    lines = [line for line in lines if line]
    who = acked.get(key)
    lines.append(f"In charge: {who}." if who else "Nobody has taken it yet. Press Acknowledge if you are going.")
    return "\n".join(lines)


def incident_summary(key, node, text):
    context = incident_context(key, node, text)
    explained = agent.summarize(context)
    kind = alert_kind.get(key) or routing.alert_type(key)
    plain = situation(key, node)
    body = (plain + "\n\nAI explanation:\n" + explained) if explained else plain
    for chat, _, _ in routing.deliveries(routing.recipients(kind), chats(), languages()):
        telegram(f"WHAT IS HAPPENING · {text.split('. ')[0].rstrip('.')}\n{body}", chat=chat, silent=True)


def ai_worker():
    while True:
        key, node, text = ai_jobs.get()
        try:
            time.sleep(SUMMARY_DELAY_S)
            if key in active:                    # already over: the "Resolved" message is enough
                incident_summary(key, node, text)
        except Exception:
            log.exception("Incident summary failed")


def handover_text():
    now = time.time()
    stop = datetime.fromtimestamp(now, COST_ZONE)
    done = load_incidents(stop - timedelta(hours=8), stop)
    lines = [f"Shift hand-over · {stop.strftime('%a %d %b %H:%M')} (last 8 h)"]
    lines.append(f"Incidents resolved: {len(done)}")
    for i in done[-8:]:
        lines.append(f"  {i['start']} {i['severity'][0].upper()} {i['text'][:80]}")
    lines.append("Still open:" if active else "Still open: nothing")
    for k in sorted(active):
        lines.append(f"  {active_details.get(k, ('', k))[1].split('. ')[0].rstrip('.')} - " + (f"with {acked[k]}" if k in acked else "NOBODY has taken it"))
    with work_lock:
        windows = sorted(working_on.items())
    for n, (until, who, why) in windows:
        lines.append(f"Work in progress: {node_label(n)}, {why} ({who}, until {datetime.fromtimestamp(until, COST_ZONE).strftime('%H:%M')})")
    try:
        rows = flux_rows(f'from(bucket: {json.dumps(INFLUX_BUCKET)}) |> range(start: -8h) '
                         '|> filter(fn: (r) => r._measurement == "fix_note") '
                         '|> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value") '
                         '|> group() |> sort(columns: ["_time"], desc: true) |> limit(n: 5)')
        fixes = [(r["rule"], r["_time"].timestamp(), r.get("by", ""), r["note"]) for r in rows if r.get("note")]
    except Exception:
        fixes = []
    if not fixes:
        fixes = [fix for fix in fix_notes if now - fix[1] < 8 * 3600][-5:]
    for key, _, who, note in sorted(fixes, key=lambda fix: fix[1]):
        lines.append(f"Fixed: {node_label(key.split(':')[0])}, {note} ({who})")
    items = service_items()
    if items:
        lines.append("To service: " + "; ".join(items))
    return "\n".join(lines)


talks = {}                 # chat -> (time of the last message, [(question, answer), ...]) so people can ask "and rack 1?"


def rounds_text():
    """The walk through the room at the start of a shift: what the sensors say, then what only a person can see and hear."""
    return (status_text() + "\n\nNow look with your own eyes:\n1. Do the fans turn, with no new noise or smell?\n"
            "2. Is anything blocking the air inlets?\n3. Are all doors closed?\n4. Do the cables and plugs look secure from the outside?\n"
            "5. Do the numbers on the screens match this message?\nReport anything strange, even if there is no alert.")


def answer_question(question, chat, roles, by, allow_actions=True):
    """Runs in its own thread: model calls take seconds and must not hold up commands or alerts."""
    if not agent.enabled() and active:             # no AI key or no internet plan: the written steps still help
        key = min(active, key=lambda k: (routing.severity(alert_kind.get(k) or routing.alert_type(k)) != routing.CRITICAL,
                                         raised_at.get(k, 0)))
        kind = alert_kind.get(key) or routing.alert_type(key)
        node, message = active_details.get(key, (key.split(":")[0], key))
        telegram(f"{message.split('. ')[0].rstrip('.')}.\n{situation(key, node)}\n\n{procedures.as_text(kind)}", chat=chat)
        return
    at, earlier = talks.get(str(chat), (0, []))
    earlier = earlier[-4:] if time.time() - at < 900 else []
    text, proposals = agent.ask(question, sorted(routing.ROLES[r] for r in roles), TOOLBOX, earlier)
    talks[str(chat)] = (time.time(), [*earlier, (question, text)])
    if not allow_actions and proposals:
        text += "\nUse Acknowledge on an alert or ask an authorized operator for controls."
        proposals = []
    buttons, refused = [], []
    for p in proposals[:3]:
        action = AI_ACTIONS.get(p["action"])
        if not action:
            continue
        make, right, label = action
        if right and not roles & COMMAND_ROLES[right]:
            refused.append(label.format(alert=p["alert"]))
            continue
        if p["action"] == "ack" and p["alert"] not in active:
            continue
        for old in [t for t, e in pending_actions.items() if time.time() > e[3]]:
            pending_actions.pop(old, None)
        token = os.urandom(6).hex()
        pending_actions[token] = (str(chat), p["action"], p["alert"], time.time() + 300)
        buttons.append(("Confirm: " + label.format(alert=p["alert"]), f"confirm|{token}"))
    if refused:
        text += "\nNot allowed from this chat: " + ", ".join(refused)
    log_action(by, "asked the AI assistant")
    telegram(text, buttons or None, chat=chat)


def confirm_action(token, chat, roles, by):
    entry = pending_actions.get(token)
    if not entry or time.time() > entry[3]:
        pending_actions.pop(token, None)
        return "This confirmation has expired. Ask again."
    if entry[0] != str(chat):                         # a button belongs to the chat it was shown in
        log_action(by, f"refused a Confirm button from another chat ({entry[1]})")
        return "This button belongs to another chat."
    pending_actions.pop(token, None)
    _, action, alert_key, _ = entry
    make, right, _ = AI_ACTIONS[action]
    if right and not roles & COMMAND_ROLES[right]:
        return "Not allowed from this chat."
    done = central(make(alert_key), f"{by} (via assistant)")
    return f"Done (by {by}): " + ", ".join(done) if done else "Nothing to do: the alert may already be closed."


def status_text():
    """One line per device in plain words. Details stay in the app and on the website."""
    known, snap = current(time.time())
    lines = ["RackGuard · " + datetime.fromtimestamp(time.time(), COST_ZONE).strftime("%H:%M")]
    names = {0: "OK", 1: "PROTECTING ITSELF", 2: "DEGRADED", 3: "recovering"}
    for n in sorted(k for k in known | set(() if ROOM_ONLY else EXPECTED_RACKS) if k.startswith("rack_")):
        d = snap.get(n)
        if d is None:
            lines.append(f"{node_label(n)}: no live readings")
            continue
        inlet = num(d, "inlet_c")
        lines.append(f"{node_label(n)}: {names.get(d.get('state'), 'state unknown')}, "
                     + (f"{inlet:.1f} °C" if inlet is not None else "temperature unknown") + f", fan {fan_text(d)}"
                     + (", backup output on" if d.get("backup_on") == 1 else "") + (", door open" if d.get("door") == 1 else ""))
    pw = snap.get("power")
    if pw:
        on = [f"AC {u}" for u in (1, 2) if unit_turning(pw, u)]
        lines.append(f"Cooling: {' and '.join(on) + ' report fan activity' if on else 'no fan feedback'}, demand {supply_cmd}% ({ac_mode})"
                     + (", mains lost" if pw.get("mains_ok") == 0 else ""))
    elif not ROOM_ONLY:
        lines.append("Cooling: no live readings")
    room = snap.get("room")
    if room:
        climate = (f"{room.get('temperature_c', '?')} °C, humidity {room.get('humidity_pct', '?')}%"
                   if room.get("sensor_ok", 1) == 1 else "sensor fault")
        door = {0: "closed", 1: "open"}.get(room.get("door_open"), "unknown")
        lines.append(f"Room: {climate}, main door {door}")
    else:
        lines.append("Room: no live readings")
    if active:
        lines.append("Open alerts:")
        for k in sorted(active):
            text = active_details.get(k, ("", k))[1].split(". ")[0].rstrip(".")
            lines.append(f"- {text} ({'taken by ' + acked[k] if k in acked else 'nobody has taken it'})")
    else:
        lines.append("Open alerts: none")
    return "\n".join(lines)


HELP = ("/status - racks, AC and active alerts\n/ack <alert> - acknowledge\n/retest - re-test the AC units after a repair\n"
        "/keep rack_02 - mark a steady workload (underutilised rack)\n/report - energy report now\n"
        "/summary - daily summary now\n/kpi - KPI report, month to date (/kpi last = previous month)\n"
        "/mode smart|full|low - AC control mode (low = fixed low speed, for the energy test)\n/whoami - the roles of this chat\n"
        "/handover - shift hand-over summary\n/steps fan - written steps for an alert\n"
        "/fixed <note> - what solved the last alert\n/work rack 1 30 <reason> - planned work, small alerts wait\n/rounds - checklist for a walk through the room\n/ask <question> - ask the AI assistant (in a private chat, just type)")

# Who may do what from Telegram. Every chat may /status, /ack and /whoami; the rest needs one of these roles.
COMMAND_ROLES = {
    "retest": {"NOC", "NOC_LEAD", "HVAC"},
    "keep": {"NOC", "NOC_LEAD", "SYSADMIN"},
    "mode": routing.COOLING_ROLES["full"],
    "mode_smart": routing.COOLING_ROLES["smart"],
    "report": {"NOC", "NOC_LEAD", "MANAGER"},
    "summary": {"NOC", "NOC_LEAD", "MANAGER"},
    "kpi": {"NOC", "NOC_LEAD", "MANAGER"},
}


if ROOM_ONLY:
    HELP = ("RackGuard Node 4\n/status - room connection, readings and active alerts\n"
            "/ack <alert> - acknowledge an active alert\n"
            "You can also use the Acknowledge button below an alert.")

telegram_bot_id = None
telegram_bot_name = ""


def load_telegram_identity():
    global telegram_bot_id, telegram_bot_name
    try:
        reply = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getMe", timeout=5)
        reply.raise_for_status()
        profile = reply.json()
        if profile.get("ok"):
            bot = profile["result"]
            telegram_bot_id = int(bot["id"])
            telegram_bot_name = bot["username"].casefold()
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        log.warning("Could not verify the Telegram bot identity yet")


def handle_telegram_update(update):
    """Process a command or an alert button from a configured chat (NOC or a role chat), within that chat's rights."""
    callback, message = update.get("callback_query"), update.get("message")
    source = callback.get("message") if isinstance(callback, dict) else message
    if not TG_CHAT or not isinstance(source, dict):
        return
    chat_info = source.get("chat", {})
    chat = str(chat_info.get("id"))
    group = chat_info.get("type") in {"group", "supergroup"} or chat.startswith("-")
    roles = roles_of_chat(chat)
    actor = (callback or message).get("from") or {}
    if not roles:
        return
    by = actor.get("username") or actor.get("first_name", "operator")
    if callback:
        action, _, argument = callback.get("data", "").partition("|")
        if group and action != "ack":
            if callback.get("id"):
                enqueue(answer_callback, callback["id"])
            telegram("Use the app or an authorized private chat for equipment controls.", chat=chat)
            return
        if action == "confirm":
            if callback.get("id"):
                enqueue(answer_callback, callback["id"])
            telegram(confirm_action(argument, chat, roles, by), chat=chat)
            return
        body = {"ack": {"ack": argument}, "retest": {"ac_retest": 1},
                "keep": {"idle_keep": argument}}.get(action, {})
        if callback.get("id"):
            enqueue(answer_callback, callback["id"])
    else:
        words = (message.get("text") or "").split()
        first = words[0] if words else ""
        command, _, addressed_to = first.partition("@")
        command = command.lower()
        if command.startswith("/") and addressed_to and telegram_bot_name and addressed_to.casefold() != telegram_bot_name:
            return
        argument = words[1] if len(words) > 1 else ""
        action = command.lstrip("/")
        if group:
            sender = (message.get("reply_to_message") or {}).get("from") or {}
            to_bot = telegram_bot_id is not None and sender.get("is_bot") is True and sender.get("id") == telegram_bot_id
            if not command.startswith("/") and not to_bot:
                return                        # people talking to each other
            if command.startswith("/") and command not in {"/status", "/whoami", "/handover", "/ask", "/ack", "/steps", "/fixed", "/rounds", "/work"}:
                telegram("/status - everything now\n/ask <question> - or just reply to one of my messages\n/steps fan - what to do\n"
                         "/fixed <note> - what solved the last alert\n/work rack 1 30 <reason> - planned work, no small alerts\n/rounds - checklist for a walk\n/handover - for the next shift\n"
                         "Use the app or an authorized private chat for equipment controls.", chat=chat)
                return
        if command == "/status":
            telegram(status_text(), chat=chat)
            return
        if command == "/whoami":
            telegram("This chat: " + ", ".join(routing.ROLES[r] for r in sorted(roles)), chat=chat)
            return
        if command == "/handover":
            telegram(handover_text(), chat=chat)
            return
        if command == "/steps":
            telegram(procedures.as_text(argument.lower()), chat=chat)
            return
        if command == "/work":
            if not roles & {"NOC", "NOC_LEAD", "TECH"}:
                telegram("Planned work is available to rack technicians and Operations.", chat=chat)
                return
            telegram(plan_work((message.get("text") or "").partition(" ")[2], by), chat=chat)
            return
        if command == "/rounds":
            telegram(rounds_text(), chat=chat)
            return
        if command == "/fixed":
            telegram(save_fix((message.get("text") or "").partition(" ")[2], by, chat, message.get("date")), chat=chat)
            return
        text = (message.get("text") or "").strip()
        if command == "/ask" or (text and not text.startswith("/")):
            question = text.partition(" ")[2] if command == "/ask" else text
            if not question:
                telegram("Ask a question after /ask, e.g. /ask which rack needs attention?", chat=chat)
                return
            args = (question, chat, roles, by, False) if group else (question, chat, roles, by)
            threading.Thread(target=answer_question, args=args, daemon=True).start()
            return
        body = {"/ack": {"ack": argument}, "/retest": {"ac_retest": 1}, "/keep": {"idle_keep": argument},
                "/report": {"report": 1}, "/mode": {"ac_mode": argument}, "/summary": {"summary": 1},
                "/kpi": {"kpi": "last" if argument == "last" else "month"}}.get(command)
        if body is None:
            telegram(HELP, chat=chat)
            return
    if action == "mode" and argument == "smart":                 # less cooling: facilities or the shift lead decide
        action = "mode_smart"
    if action in COMMAND_ROLES and not roles & COMMAND_ROLES[action]:
        telegram(f"Not allowed from this chat ({', '.join(routing.ROLES[r] for r in sorted(roles))}).", chat=chat)
        return
    done = central(body, by)
    telegram(f"Done (by {by}): " + ", ".join(done) if done else ("No action taken. Check the active alert name." if ROOM_ONLY else "Nothing to do. Check the alert name or rack ID."), chat=chat)


def answer_callback(callback_id):
    try:
        response = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/answerCallbackQuery",
                                 data={"callback_query_id": callback_id}, timeout=5)
        response.raise_for_status()
    except requests.RequestException:
        log.warning("Telegram could not acknowledge an alert button")


def telegram_loop():
    offset = 0
    while True:
        try:
            response = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates",
                                    params={"timeout": 25, "offset": offset}, timeout=35)
            response.raise_for_status()
            result = response.json()
            if not result.get("ok"):
                raise ValueError("Telegram rejected the polling request")
            if telegram_bot_id is None:
                load_telegram_identity()
            for update in result.get("result", []):
                offset = update["update_id"] + 1
                handle_telegram_update(update)
        except (requests.RequestException, TypeError, ValueError, KeyError):
            log.warning("Telegram polling failed")
            time.sleep(5)


def make_client():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="rules")
    client.username_pw_set(MQTT_USER, MQTT_PASS)
    if MQTT_TLS_CA:
        client.tls_set(ca_certs=MQTT_TLS_CA)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    return client


client = make_client()


def main():
    restore_daily_totals()
    client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=30)
    client.loop_start()
    threading.Thread(target=send_notifications, daemon=True).start()
    threading.Thread(target=ai_worker, daemon=True).start()
    if not SIMULATION and TG_TOKEN and TG_CHAT:
        threading.Thread(target=telegram_loop, daemon=True).start()
    while True:
        try:
            evaluate()
            check_work(time.time())
            beat(time.time())
        except Exception:
            log.exception("rule evaluation failed")
        time.sleep(2)


if __name__ == "__main__":
    main()
