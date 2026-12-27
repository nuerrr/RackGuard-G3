"""Validate MQTT telemetry and write it to InfluxDB."""
import logging
import os
import time

import paho.mqtt.client as mqtt
from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS

from telemetry import FLAGS, FIELDS, permitted_node, telemetry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("bridge")
INFLUX_ORG = os.getenv("INFLUX_ORG", "zewail")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "serverroom")
influx = InfluxDBClient(
    url=os.getenv("INFLUX_URL", "http://influxdb:8086"),
    token=os.getenv("INFLUX_TOKEN", ""), org=INFLUX_ORG, timeout=3000,
)
write_api = influx.write_api(write_options=SYNCHRONOUS)
last_seq = {}
node_online = {}


def write(points):
    write_api.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=points)


def on_connect(client, userdata, flags, reason_code, properties):
    log.info("MQTT connected: %s", reason_code)
    if not reason_code.is_failure:
        client.subscribe([("datacenter/+/telemetry", 1), ("datacenter/+/status", 1)])


def store(msg):
    root, node, kind = msg.topic.split("/")
    if root != "datacenter" or not permitted_node(node):
        return
    if kind == "status":
        if msg.payload not in (b"online", b"offline"):
            return
        node_online[node] = msg.payload == b"online"
        write(Point("status").tag("node", node).field("online", int(msg.payload == b"online")))
        log.info("%s is %s", node, msg.payload.decode())
        return
    if kind != "telemetry":
        return

    arrival_ns = time.time_ns()
    data = telemetry(msg.payload, arrival_ns / 1_000_000_000)
    seq, boot = data.get("seq"), data.get("boot")
    previous = last_seq.get(node)
    point = Point("telemetry").tag("node", node)
    if seq is not None and boot is not None and previous and previous[0] == boot:
        if seq <= previous[1]:
            write(Point("link").tag("node", node).field("duplicate", 1))
            log.info("%s: duplicate sequence %d ignored", node, seq)
            return
        if seq > previous[1] + 1:
            point.field("lost", seq - previous[1] - 1)
            log.info("%s: %d sequence records missing", node, seq - previous[1] - 1)

    for name, value in data.items():
        if name in FLAGS or name == "seq":
            point.field(name, int(value))
        elif name in FIELDS:
            point.field(name, float(value))

    timestamp = data.get("ts")
    if data.get("buffered"):
        if timestamp is None:
            # With no synchronized clock, the original time of a buffered sample is unknown.
            write(Point("link").tag("node", node).field("untimed_backfill", 1))
            return
        nanos = (boot % 1_000_000) * 1000 + (seq % 1000) if boot is not None and seq is not None else arrival_ns % 1_000_000_000
        point.tag("history", "backfill")
        point.time(timestamp * 1_000_000_000 + nanos, WritePrecision.NS)
    else:
        point.time(arrival_ns, WritePrecision.NS)
    if not data.get("buffered") and not msg.retain and node_online.get(node) is not False:
        write([point, Point("status").tag("node", node).field("online", 1)])
    else:
        write(point)
    if seq is not None and boot is not None:
        last_seq[node] = (boot, seq)
    log.info("stored %s", node)


def on_message(client, userdata, msg):
    try:
        store(msg)
    except ValueError as exc:
        log.warning("Ignored %s: %s", msg.topic, exc)
    except Exception:
        log.exception("Could not store MQTT message on %s", msg.topic)


def main():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="bridge")
    client.username_pw_set(os.getenv("MQTT_USER", "backend"), os.getenv("MQTT_PASS", ""))
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(os.getenv("MQTT_HOST", "mosquitto"), int(os.getenv("MQTT_PORT", "1883")), keepalive=30)
    client.loop_forever(retry_first_connection=True)


if __name__ == "__main__":
    main()
