"""Run an isolated RackGuard simulation or Node 4 stack with Windows binaries."""
import argparse
import json
import shutil
import os
import socket
from pathlib import Path
import subprocess
import sys
import time

import requests

from simulation_stack import passwords, settings

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--stack", required=True, type=Path)
parser.add_argument("--influxd", required=True, type=Path)
parser.add_argument("--grafana-home", required=True, type=Path)
parser.add_argument("--mosquitto", required=True, type=Path)
parser.add_argument("--loopback-only", action="store_true", help="Keep the room broker local when using the legacy relay")
args = parser.parse_args()
stack = args.stack.resolve()
service_env = settings(stack)
mode = service_env.get("RACKGUARD_MODE")
if args.loopback_only:
    service_env["MQTT_BIND"] = "127.0.0.1"
if mode not in ("simulation", "room", "room-test", "live"):
    parser.error("Prepare an isolated simulation or room stack first.")
influx_port = service_env["INFLUX_HOST_PORT"]
grafana_port = service_env["GRAFANA_HOST_PORT"]
mqtt_port = service_env["MQTT_HOST_PORT"]
service_env.setdefault("INFLUX_BUCKET", "serverroom")
service_env.update(INFLUX_URL=f"http://127.0.0.1:{influx_port}", INFLUX_ORG="zewail",
                   MQTT_HOST="127.0.0.1", MQTT_PORT=mqtt_port,
                   MQTT_USER="backend", MQTT_PASS=service_env["BACKEND_MQTT_PASS"])
logs = stack / "native-logs"
logs.mkdir(exist_ok=True)
state = stack / "native-state"
state.mkdir(exist_ok=True)
for path in (state / "engine", state / "grafana", state / "grafana/logs", state / "grafana/plugins"):
    path.mkdir(exist_ok=True)
processes = []

# Detect a prior instance before launching a service or replacing its log.
for service_port in (influx_port, grafana_port, mqtt_port):
    with socket.socket() as port_check:
        port_check.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            port_check.bind(("127.0.0.1", int(service_port)))
        except OSError:
            raise SystemExit(f"Port {service_port} is already occupied. Stop the previous project service before restarting.")

def add(name, args, **options):
    env = dict(os.environ, **service_env)
    # Only the API needs phone authentication. No service ever needs a phone pairing code.
    for key in ("RG_SIMULATOR_CODE", "RG_ROLE_MAP", "RG_GRAFANA_URLS", "GOOGLE_APPLICATION_CREDENTIALS"):
        env.pop(key, None)
    if name != "rules":
        env = {k: v for k, v in env.items() if not k.startswith(("RG_ACK_MQTT_", "RG_COOLING_MQTT_"))}
    if name == "rules":
        for key in ("RG_ACK_MQTT_PASSWORD", "RG_COOLING_MQTT_PASSWORD"):
            env.pop(key, None)
    if name != "rules":
        env = {key: val for key, val in env.items()
               if key != "HEARTBEAT_URL" and not key.startswith(("TELEGRAM_", "TG_CHAT_", "RG_TELEGRAM_", "AI_"))}
    elif mode == "simulation":
        env = {key: val for key, val in env.items() if not key.startswith("AI_")}
    env.update(options.pop("env", {}))
    if name == "rules" and os.getenv("RG_TELEGRAM_DISABLED"):
        env.update(TELEGRAM_TOKEN="", TELEGRAM_CHAT_ID="", AI_PROVIDER="", AI_API_KEY="")
    elif name == "rules" and mode == "simulation" and os.getenv("RG_TELEGRAM_TEST_CHAT"):
        env["TELEGRAM_TOKEN"] = os.getenv("TELEGRAM_TOKEN") or service_env["TELEGRAM_TOKEN"]
    elif name == "rules" and mode in ("live", "room"):
        for key in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"):
            env[key] = os.getenv(key) or service_env[key]
        for key in ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL"):
            if key in os.environ:
                env[key] = os.environ[key]
    if name == "predict":
        env = {k: v for k, v in env.items() if not k.startswith(("MQTT_", "SIM_", "ROOM_", "BACKEND_MQTT_"))}
        env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    with (logs / (name + ".log")).open("w", encoding="utf-8") as out:
        proc = subprocess.Popen([str(a) for a in args], stdout=out, stderr=subprocess.STDOUT,
                                env=env, creationflags=subprocess.CREATE_NO_WINDOW, **options)
    processes.append((name, proc))
    print(name, "PID", proc.pid, flush=True)
    return proc

def wait_for(proc, url):
    for i in range(180):
        if proc.poll() is not None:
            raise RuntimeError(f"PID {proc.pid} exited {proc.returncode}")
        try:
            response = requests.get(url, timeout=1)
            if response.ok:
                return response.json()
        except requests.RequestException:
            pass
        time.sleep(1)
    raise RuntimeError(f"No reply on {url}")

try:
    influx_start = add("influxdb", [args.influxd.resolve(), "--http-bind-address", f"127.0.0.1:{influx_port}",
                                    "--bolt-path", state / "influxd.bolt", "--engine-path", state / "engine",
                                    "--reporting-disabled"])
    url = service_env["INFLUX_URL"]
    wait_for(influx_start,url + "/health")
    if requests.get(url + "/api/v2/setup", timeout=5).json()["allowed"]:
        r = requests.post(url + "/api/v2/setup", json={
            "username": service_env["INFLUX_ADMIN_USER"], "password": service_env["INFLUX_ADMIN_PASSWORD"],
            "org": "zewail", "bucket": service_env["INFLUX_BUCKET"], "token": service_env["INFLUX_TOKEN"],
            "retentionPeriodSeconds": 2592000}, timeout=12)
        r.raise_for_status()
    grafana = args.grafana_home.resolve()
    conf = state / "provisioning"
    shutil.copytree(stack / "grafana/provisioning", conf, dirs_exist_ok=True)
    for section in ("alerting", "plugins"):
        (conf / section).mkdir(exist_ok=True)
    source = stack / "grafana/provisioning/dashboards/dashboards.yml"
    provider = conf / "dashboards/dashboards.yml"
    provisioning = source.read_text(encoding="utf-8")
    provider.write_text(provisioning.replace("/etc/grafana/dashboards", json.dumps((stack / "grafana/dashboards").as_posix())),
                        encoding="utf-8")
    grafana_start = add("grafana", [grafana / "bin/grafana.exe", "server", "--homepath", grafana], env={
        "GF_SERVER_HTTP_ADDR": "127.0.0.1", "GF_SERVER_HTTP_PORT": grafana_port,
        "GF_USERS_AUTO_ASSIGN_ORG_ROLE": "Viewer",
        "GF_USERS_ALLOW_SIGN_UP": "false",
        "GF_AUTH_ANONYMOUS_ENABLED": "false",
        "GF_AUTH_BASIC_ENABLED": "true",
        "GF_PATHS_PROVISIONING": str(conf), "GF_PATHS_DATA": str(state / "grafana"),
        "GF_PATHS_LOGS": str(state / "grafana/logs"), "GF_PATHS_PLUGINS": str(state / "grafana/plugins"),
        "GF_SECURITY_ADMIN_USER": service_env["GRAFANA_ADMIN_USER"],
        "GF_SECURITY_ADMIN_PASSWORD": service_env["GRAFANA_ADMIN_PASSWORD"],
        "GF_ANALYTICS_REPORTING_ENABLED": "false", "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
        "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false", "GF_NEWS_NEWS_FEED_ENABLED": "false",
        "GF_PLUGINS_PREINSTALL_DISABLED": "true",
    })
    wait_for(grafana_start, f"http://127.0.0.1:{grafana_port}/api/health")
    print("InfluxDB and Grafana ready",flush=True)
    broker = args.mosquitto.resolve()
    if not broker.is_file() or not (broker.parent / "mosquitto_passwd.exe").is_file():
        raise RuntimeError("Mosquitto and mosquitto_passwd must be installed together")
    passwords(stack, broker.parent / "mosquitto_passwd.exe")
    cfg = state / "mosquitto.conf"
    listeners = f"listener {mqtt_port} 127.0.0.1\n"
    if mode in ("room", "live") and service_env["MQTT_BIND"] != "127.0.0.1":
        listeners += f"listener {mqtt_port} {service_env['MQTT_BIND']}\n"
    cfg.write_text(f"{listeners}allow_anonymous false\n"
                   f"acl_file {(stack/'mosquitto/acl').as_posix()}\n"
                   f"password_file {(stack/'mosquitto/passwd').as_posix()}\n"
                   "persistence false\nlog_type all\n", encoding="utf-8")
    add("mosquitto", [broker, "-c", cfg])
    python = sys.executable
    services = ("bridge", "rules", "predict") if mode in ("simulation", "live") else ("bridge", "rules")
    for service in services:
        add(service, [python, "-u", stack / f"{service}/{service}.py"], env={
            "PYTHONPATH": str(stack) + os.pathsep + os.environ.get("PYTHONPATH", ""),
            "MODEL_DIR": str(state / "predict-models"),
        })
    # Do not invite a one-shot telemetry test until both subscribers have attached.
    for _ in range(120):
        if any(proc.poll() is not None for _, proc in processes):
            raise RuntimeError("A RackGuard process stopped during startup. Inspect native-logs.")
        if all("MQTT connected: Success" in (logs / (name + ".log")).read_text(encoding="utf8", errors="ignore")
               for name in ("rules", "bridge")):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("The bridge or rules could not subscribe to MQTT. Inspect native-logs.")
    print("Native isolated RackGuard stack ready",flush=True)
    while True:
        for name, proc in processes:
            if proc.poll() is not None:
                raise RuntimeError(f"{name} exited {proc.returncode}; inspect {logs / (name + '.log')}")
        time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    for name, proc in reversed(processes):
        if proc.poll() is None:
            proc.terminate()
    for name, proc in processes:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

