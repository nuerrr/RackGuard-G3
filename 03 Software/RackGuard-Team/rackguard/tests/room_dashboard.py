"""Provision a dashboard for the isolated room dataset."""


def room_dashboard(bucket, fixture=False, legacy=False):
    source = {"type": "influxdb", "uid": "influxdb"}
    base = f'from(bucket: "{bucket}")'
    status = f'''{base}
  |> range(start: -150s)
  |> filter(fn: (r) => r._measurement == "status" and r.node == "room" and r._field == "online")
  |> last()'''

    def reading(field):
        health = ""
        check = ""
        if field in ("temperature_c", "humidity_pct"):
            health = f'''health = ({base} |> range(start: -150s)
  |> filter(fn: (r) => r.node == "room" and r._measurement == "telemetry"
    and r._field == "sensor_ok" and not exists r.history)
  |> last() |> findRecord(fn: (key) => true, idx: 0))\n'''
            check = "exists health._value and health._value == 1 and "
        return health + f'''online = ({status} |> findRecord(fn: (key) => true, idx: 0))
{base}
  |> range(start: -150s)
  |> filter(fn: (r) => {check}exists online._value and online._value == 1 and r.node == "room"
    and r._measurement == "telemetry" and r._field == "{field}" and not exists r.history)
  |> last()'''

    def panel(number, title, kind, q, x, y, w, h, unit="none", mapping=None):
        defaults = {"unit": unit, "noValue": "Awaiting a fresh sample"}
        if mapping:
            defaults["mappings"] = [{"type": "value", "options": {
                str(i): {"text": name, "color": color} for i, (name, color) in enumerate(mapping)
            }}]
        return {
            "id": number, "title": title, "type": kind, "datasource": source,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"colorMode": "value"},
            "targets": [{"refId": "A", "datasource": source, "query": q}],
        }

    history = f'''{base} |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "telemetry" and r.node == "room" and
    (r._field == "temperature_c" or r._field == "humidity_pct" or r._field == "sensor_ok"))
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> filter(fn: (r) => exists r.sensor_ok and r.sensor_ok == 1)
  |> keep(columns: ["_time", "temperature_c", "humidity_pct"])
  |> group() |> sort(columns: ["_time"])'''
    events = f'''{base} |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "events" and r.node == "room" and r._field == "message")
  |> group() |> sort(columns: ["_time"], desc: true) |> keep(columns: ["_time", "rule", "_value"])'''
    detail = ("SOFTWARE TEST FIXTURE · Synthetic UART-equivalent messages" if fixture
              else "PHYSICAL NODE 4 · STM32 Blue Pill → ESP8266 → MQTT")
    dashboard = {
        "title": "Node 4 · Software fixture" if fixture else "Node 4 · Live room",
        "uid": "rackguard-room-fixture" if fixture else "rackguard-room",
        "schemaVersion": 39, "version": 1, "refresh": "5s", "time": {"from": "now-30m", "to": "now"},
        "panels": [
            {"id": 1, "title": "Room communication", "type": "text",
             "gridPos": {"x": 0, "y": 0, "w": 24, "h": 3},
             "options": {"mode": "markdown", "content": detail}},
            panel(2, "MQTT bridge", "stat", status, 0, 3, 6, 4,
                  mapping=[("Offline", "red"), ("Online", "green")]),
            panel(3, "DHT22 temperature", "stat", reading("temperature_c"), 6, 3, 6, 4, "celsius"),
            panel(4, "Relative humidity", "stat", reading("humidity_pct"), 12, 3, 6, 4, "percent"),
            panel(5, "Door", "stat", reading("door_open"), 18, 3, 6, 4,
                  mapping=[("Closed", "green"), ("Open", "orange")]),
            panel(6, "DHT22 health", "stat", reading("sensor_ok"), 0, 7, 6, 4,
                  mapping=[("Sensor fault", "red"), ("Healthy", "green")]),
            panel(7, "Last record sequence", "stat", reading("seq"), 6, 7, 6, 4),
            panel(8, "UART queue (current included)", "stat", reading("queue_len"), 12, 7, 6, 4),
            panel(9, "Wi-Fi signal", "stat", reading("rssi_dbm"), 18, 7, 6, 4, "dBm"),
            panel(10, "Temperature and humidity history", "timeseries", history, 0, 11, 24, 8),
            panel(11, "Room events", "table", events, 0, 19, 24, 8),
        ],
    }
    dashboard["panels"][7]["description"] = "Count sampled before acknowledgment. A value of 1 includes the record being sent. A sustained rise or increasing dropped counter needs investigation."
    history_panel = dashboard["panels"][9]
    history_panel["fieldConfig"]["overrides"] = [
        {"matcher": {"id": "byRegexp", "options": ".*temperature_c.*"}, "properties": [
            {"id": "unit", "value": "celsius"}, {"id": "custom.axisPlacement", "value": "left"},
            {"id": "custom.axisLabel", "value": "Temperature (°C)"}]},
        {"matcher": {"id": "byRegexp", "options": ".*humidity_pct.*"}, "properties": [
            {"id": "unit", "value": "percent"}, {"id": "custom.axisPlacement", "value": "right"},
            {"id": "custom.axisLabel", "value": "Relative humidity (%)"}]},
    ]
    dashboard["panels"][2]["description"] = "Normal periodic records contain the mean of six DHT22 samples over approximately 60 seconds. Event records can contain individual samples."
    if legacy:
        dashboard["panels"][0]["options"]["content"] += "\n\nInstalled G2 firmware · AP-mode compatibility relay · timestamps show reception time"
        dashboard["panels"][8] = {
            "id": 9, "title": "Wi-Fi signal", "type": "text",
            "gridPos": {"x": 18, "y": 7, "w": 6, "h": 4},
            "options": {"mode": "markdown", "content": "**Unavailable in legacy AP mode**\n\nReported RSSI (+31 dBm) is invalid."},
        }
    return dashboard
