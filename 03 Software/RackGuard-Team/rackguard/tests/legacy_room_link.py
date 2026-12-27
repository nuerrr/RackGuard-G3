"""Receive original G2 room firmware through an AP-only MQTT listener."""
import argparse
import ipaddress
import json
import logging
from pathlib import Path
import socket
import subprocess
import threading
import time

import paho.mqtt.client as mqtt

from simulation_stack import settings

log = logging.getLogger("legacy-room")
LEGACY = "serverroom/sr-node-01"
ROOM = "datacenter/room"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack", type=Path, required=True)
    parser.add_argument("--mosquitto", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--external-broker", action="store_true",
                        help="Use the same listener launched in a separate Windows terminal")
    parser.add_argument("--bind", required=True, type=ipaddress.IPv4Address,
                        help="Laptop IPv4 assigned by the ESP8266 AP, usually 192.168.4.2")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.bind not in ipaddress.IPv4Network("192.168.4.0/24") or args.bind in (
            ipaddress.IPv4Address("192.168.4.0"), ipaddress.IPv4Address("192.168.4.1"),
            ipaddress.IPv4Address("192.168.4.255")):
        parser.error("Bind to the laptop address on the ESP8266 AP subnet")
    with socket.socket() as check:
        check.bind((str(args.bind), 0))
    env = settings(args.stack)
    if env.get("RACKGUARD_MODE") not in ("room", "live"):
        parser.error("Use a physical room or live stack")
    state = args.state.resolve()
    state.mkdir(parents=True, exist_ok=True)
    acl = state / "legacy.acl"
    acl.write_text(f"topic readwrite {LEGACY}/telemetry\ntopic readwrite {LEGACY}/status\n",
                   encoding="utf-8")
    config = state / "mosquitto.conf"
    config.write_text(f"listener 1883 {args.bind}\nallow_anonymous true\n"
                      f"acl_file {acl.as_posix()}\npersistence false\nlog_type all\n",
                      encoding="utf-8")
    destination = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="legacy-room-forward")
    destination.username_pw_set("room01", env["ROOM_MQTT_PASS"])
    destination.will_set(ROOM + "/status", "offline", qos=1, retain=True)
    ready = threading.Event()
    online = False
    legacy_connected = False

    def destination_connected(client, userdata, flags, reason, properties):
        if reason.is_failure:
            log.error("Room backend refused the relay")
            return
        ready.set()
        client.publish(ROOM + "/status", "online" if online and legacy_connected else "offline",
                       qos=1, retain=True)

    destination.on_connect = destination_connected
    source = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="legacy-room-reader")

    def connected(client, userdata, flags, reason, properties):
        nonlocal legacy_connected
        if not reason.is_failure:
            legacy_connected = True
            client.subscribe([(LEGACY + "/status", 1), (LEGACY + "/telemetry", 1)])

    def disconnected(client, userdata, flags, reason, properties):
        nonlocal online, legacy_connected
        online = legacy_connected = False
        destination.publish(ROOM + "/status", "offline", qos=1, retain=True)

    def message(client, userdata, msg):
        nonlocal online
        if msg.topic == LEGACY + "/status":
            if msg.payload in (b"online", b"offline"):
                online = msg.payload == b"online"
                destination.publish(ROOM + "/status", msg.payload, qos=1, retain=True)
                log.info("Original ESP8266 status %s", msg.payload.decode())
            return
        try:
            body = json.loads(msg.payload)
            if not isinstance(body, dict) or body.get("simulated", False) is not False:
                raise ValueError("Invalid physical telemetry")
            with (state / "received.jsonl").open("a", encoding="utf-8") as raw:
                raw.write(json.dumps({"received_epoch": time.time(), "retained": msg.retain,
                                      "payload": body}, allow_nan=False) + "\n")
            if msg.retain or not ready.is_set() or not online:
                return
            # Preserve buffered and original timestamps so stored history stays out of live tiles.
            destination.publish(ROOM + "/telemetry", json.dumps(body, allow_nan=False), qos=1)
            log.info("Received physical seq=%s buffered=%s temperature=%s humidity=%s door=%s sensor_ok=%s",
                     body.get("seq"), body.get("buffered"), body.get("temperature_c"),
                     body.get("humidity_pct"), body.get("door_open"), body.get("sensor_ok"))
        except (ValueError, TypeError, OSError):
            log.exception("Could not forward a legacy room record")

    source.on_connect = connected
    source.on_disconnect = disconnected
    source.on_message = message
    process = None
    try:
        destination.connect("127.0.0.1", int(env["MQTT_HOST_PORT"]), keepalive=15)
        destination.loop_start()
        if not ready.wait(5):
            raise RuntimeError("Room MQTT authentication did not complete")
        if not args.external_broker:
            with (state / "broker.log").open("a", encoding="utf-8") as output:
                process = subprocess.Popen([str(args.mosquitto.resolve()), "-c", str(config)],
                                           stdout=output, stderr=subprocess.STDOUT,
                                           creationflags=subprocess.CREATE_NO_WINDOW)
        source.connect_async(str(args.bind), 1883, keepalive=15)
        source.loop_start()
        log.info("Compatibility relay ready for listener on %s:1883", args.bind)
        while process is None or process.poll() is None:
            time.sleep(1)
        raise RuntimeError("Legacy broker exited; inspect broker.log")
    except KeyboardInterrupt:
        pass
    finally:
        source.disconnect()
        source.loop_stop()
        if ready.is_set():
            sent = destination.publish(ROOM + "/status", "offline", qos=1, retain=True)
            try:
                sent.wait_for_publish(timeout=2)
            except RuntimeError:
                pass
        destination.disconnect()
        destination.loop_stop()
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    main()
