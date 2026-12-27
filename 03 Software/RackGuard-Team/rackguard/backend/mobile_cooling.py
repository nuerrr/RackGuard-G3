"""Authenticated mobile cooling requests and correlated, persisted rules receipts."""
import json
import secrets
import threading
import time
from contextlib import closing
from datetime import datetime

if __package__:
    from .rules import routing
else:
    try:
        import routing  # mobile_api adds its local rules directory to the search path
    except ModuleNotFoundError:
        from rules import routing


class CoolingError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


_LOCK = threading.Lock()  # one cooling plant shared by all request threads
_READERS = {"NOC", "NOC_LEAD", "HVAC", "ELEC", "MANAGER"}
_MESSAGES = {
    "idle": "No pending cooling request.",
    "waiting": "Waiting for confirmation from the power node.",
    "unconfirmed": "Full cooling not confirmed. Check the AC units.",
    "already_full": "The AC fans were already at full duty. No speed increase was verified.",
    "confirmed": "Full cooling confirmed. Every commanded AC fan increased speed.",
    "restored": "Smart cooling restored. Automatic safety controls remain active.",
}


def capabilities(api, role):
    enabled = (api.mode in ("simulation", "live")
               and api.env.get("RG_COOLING_MQTT_USER") == "mobile_cooling"
               and bool(api.env.get("RG_COOLING_MQTT_PASSWORD"))
               and bool(api.env.get("MQTT_HOST_PORT")))
    return {mode + "_cooling": enabled and role in allowed
            for mode, allowed in routing.COOLING_ROLES.items()}


def _publish(api, body):
    """Bound delivery time and disable retries after the HTTP request finishes."""
    import paho.mqtt.client as mqtt
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
    client.username_pw_set(api.env["RG_COOLING_MQTT_USER"], api.env["RG_COOLING_MQTT_PASSWORD"])
    ready = threading.Event()
    client.on_connect = lambda *args: ready.set()
    client.connect_timeout = 3
    client.connect("127.0.0.1", int(api.env["MQTT_HOST_PORT"]), keepalive=10)
    client.loop_start()
    try:
        if not ready.wait(3) or not client.is_connected():
            raise ConnectionError("Cooling broker unavailable")
        info = client.publish(routing.COOLING_TOPIC, json.dumps(body), qos=1, retain=False)
        info.wait_for_publish(3)
        if not info.is_published():
            raise TimeoutError("Cooling broker timed out")
    finally:
        client.disconnect()
        client.loop_stop()


def _record(api, entry=None):
    # The rules action log holds the actor. Keep each completed outcome even
    # after a later request, a change of mode or a loss of current telemetry.
    with closing(api.db()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS cooling_requests (
            stack TEXT, id TEXT PRIMARY KEY, mode TEXT, issued REAL, status TEXT, finished REAL)""")
        if entry is not None:
            if entry["status"] == "waiting":
                db.execute("""UPDATE cooling_requests SET status='unconfirmed', finished=:issued
                           WHERE stack=:stack AND status='waiting'""", entry)
                db.execute("""INSERT INTO cooling_requests VALUES
                           (:stack, :id, :mode, :issued, :status, :finished)""", entry)
            else:
                db.execute("""UPDATE cooling_requests SET status=:status, finished=:finished
                           WHERE id=:id AND status='waiting'""", entry)
            return
        result = db.execute("SELECT * FROM cooling_requests WHERE stack=? ORDER BY rowid DESC LIMIT 1",
                            (api.mode,))
        row = result.fetchone()
        return dict(zip((col[0] for col in result.description), row)) if row else None


def _result(api, mode, entry, now, message=None):
    state = entry["status"] if entry else "idle"
    simulated = api.mode == "simulation"
    if simulated and state == "confirmed":
        message = "Simulated fan speeds increased."
    elif state == "unconfirmed" and entry["mode"] == "smart" and not message:
        message = "Smart cooling not confirmed. Check the controller and AC units."
    return {"mode": mode, "status": state, "requested_mode": entry["mode"] if entry else None,
            "elapsed_s": max(0, int((entry["finished"] or now) - entry["issued"])) if entry else None,
            "message": ("Simulation only. " if simulated else "") + (message or _MESSAGES[state]),
            "simulated": simulated}


def _fresh(field, now):
    try:
        at = datetime.fromisoformat(field["at"].replace("Z", "+00:00"))
        return at.tzinfo is not None and 0 <= now - at.timestamp() < routing.COOLING_FRESH_S
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return False


def _snapshot(api, role):
    fields = api.latest("cooling_mode", role)
    online = api.latest("status", role, "power").get("online", {})
    now = time.time()
    control = fields.get("control_mode", {})
    if not (_fresh(control, now) and _fresh(online, now) and online.get("value") == 1
            and control.get("value") in ("full", "smart", "low")):
        return None, {}, now
    # Influx last() is per field. Never splice a prior request's receipt into
    # the new control mode, even if both observations are still recent.
    receipt = {k: field["value"] for k, field in fields.items() if field.get("at") == control["at"]}
    return control["value"], receipt, now


def _outcome(entry, mode, receipt, now):
    previous, wanted = entry["status"], entry["mode"]
    if previous == "unconfirmed" or mode is None or now < entry["issued"]:
        return "unconfirmed"
    if previous == "waiting" and now - entry["issued"] >= routing.COOLING_TIMEOUT_S:
        return "unconfirmed"
    if receipt.get("mobile_request_id") != entry["id"]:
        return "waiting" if previous == "waiting" else "unconfirmed"
    state = receipt.get("mobile_status")
    if (state == "unconfirmed" or mode != wanted
            or receipt.get("mobile_simulated") != int(entry["stack"] == "simulation")):
        return "unconfirmed"
    if state == previous == "waiting":
        return "waiting"
    allowed = ("confirmed", "already_full") if wanted == "full" else ("restored",)
    if state not in allowed or (previous != "waiting" and previous != state):
        return "unconfirmed"
    accepted, sample, finished = (receipt.get(k) for k in
                                  ("mobile_accepted_at", "mobile_sample_at", "mobile_finished_at"))
    if (not all(type(v) in (float, int) for v in (accepted, sample, finished))
            or not entry["issued"] <= accepted < finished <= now
            or not finished - entry["issued"] < routing.COOLING_TIMEOUT_S
            or not (accepted < sample and 0 <= now - sample < routing.COOLING_FRESH_S)
            or (wanted == "full" and receipt.get("commanded_speed_pct") != 100)):
        return "unconfirmed"
    return state


def _refresh(api, mode, receipt, now):
    """Settle prior work before a new POST, even when nobody polled the result."""
    entry = _record(api)
    if not entry:
        return None, "Waiting for fresh power-node data." if mode is None else None
    outcome = _outcome(entry, mode, receipt, now)
    if entry["status"] == "waiting" and outcome != "waiting":
        finished = now if outcome == "unconfirmed" else receipt["mobile_finished_at"]
        entry.update(status=outcome, finished=finished)
        _record(api, entry)
    elif outcome != entry["status"]:
        if mode and mode != entry["mode"]:
            return None, None
        return dict(entry, status="unconfirmed"), "Current fan operation is unverified. Check the AC units."
    return entry, None


def status(api, role):
    if role not in _READERS or api.mode not in ("simulation", "live"):
        raise CoolingError(403, "Cooling status is unavailable to this account or installation.")
    with _LOCK:
        mode, receipt, now = _snapshot(api, role)
        entry, message = _refresh(api, mode, receipt, now)
        return _result(api, mode, entry, now, message)


def request(api, role, uid, mode):
    """role and uid must come from Gateway.identity, never the request body."""
    if mode not in ("full", "smart"):
        raise CoolingError(400, "Choose Full or Smart cooling.")
    if (role not in routing.COOLING_ROLES[mode] or not isinstance(uid, str)
            or not 1 <= len(uid) <= 128 or not uid.isprintable()):
        raise CoolingError(403, "Your account cannot select this cooling mode.")
    if not capabilities(api, role)[mode + "_cooling"]:
        raise CoolingError(503, "Mobile cooling control is unavailable on this installation.")
    with _LOCK:
        current, receipt, now = _snapshot(api, role)
        if current is None or receipt.get("mobile_simulated") != int(api.mode == "simulation"):
            raise CoolingError(503, "Waiting for fresh power-node and controller data.")
        prior, _ = _refresh(api, current, receipt, now)
        if prior and prior["mode"] == mode and prior["status"] == "waiting":
            return _result(api, current, prior, now)
        entry = dict(stack=api.mode, id=secrets.token_hex(16), mode=mode, issued=now,
                     status="waiting", finished=None)
        _record(api, entry)
        try:
            _publish(api, dict(id=entry["id"], mode=mode, role=role, by="mobile:" + uid,
                               issued=now, simulated=api.mode == "simulation"))
        except (OSError, RuntimeError, ValueError):
            entry.update(status="unconfirmed", finished=time.time())
            _record(api, entry)
            return _result(api, current, entry, time.time())
        # A broker acknowledgement does not prove that the request was accepted
        # or that any fan moved. Only a later, matching rules receipt can do that.
        return _result(api, current, entry, time.time())
