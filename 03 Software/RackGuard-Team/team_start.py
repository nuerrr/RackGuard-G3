"""Start the bundled Windows RackGuard demonstration with fresh local settings."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "rackguard/tests"))
from simulation_stack import prepare, settings
from room_dashboard import room_dashboard
from state_paths import state_directory


def board_logins(path):
    """Select device passwords only. Never transfer admin, cloud or notification credentials."""
    raw = dict(line.split("=", 1) for line in path.read_text(encoding="utf-8-sig").splitlines()
               if "=" in line and not line.startswith("#"))
    if raw.get("RACKGUARD_MODE") != "live":
        raise ValueError("Expected an existing live RackGuard .env, not a simulation or room file.")
    required = ("LIVE_RACK01_PASS", "LIVE_RACK02_PASS", "LIVE_POWER01_PASS", "LIVE_ROOM01_PASS")
    if not all(raw.get(k) for k in required):
        raise ValueError("Missing one or more live board logins.")
    port = int(raw["MQTT_HOST_PORT"])
    if not 1024 <= port <= 65535:
        raise ValueError("The source MQTT port is outside the supported range.")
    return {**{k: raw[k] for k in required}, "ROOM_MQTT_PASS": raw["LIVE_ROOM01_PASS"],
            "MQTT_HOST_PORT": str(port)}


def refresh_code(stack, mode):
    """A setup keeps its own copy of the services. Bring that copy up to date, so an update to the project really runs.

    Logins (.env, mosquitto), readings and what the AI learned (native-state) are never touched."""
    source = ROOT / "rackguard/backend"
    skip = shutil.ignore_patterns("__pycache__", ".env", "passwd")
    for folder in ("rules", "predict", "bridge"):
        shutil.copytree(source / folder, stack / folder, dirs_exist_ok=True, ignore=skip)
    for file in source.glob("*.py"):
        shutil.copy2(file, stack / file.name)
    if mode == "live":                       # the simulator marks its own dashboards, so those stay as they are
        shutil.copytree(source / "grafana/dashboards", stack / "grafana/dashboards", dirs_exist_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("simulation", "room", "live"), default="simulation")
    parser.add_argument("--legacy-room", action="store_true")
    parser.add_argument("--device-settings", type=Path,
                        help="First live startup only. Reuse the four provisioned device logins and MQTT port.")
    parser.add_argument("--mqtt-bind", type=ipaddress.IPv4Address)
    parser.add_argument("--api-python", type=Path, help="Python executable with firebase-admin and paho-mqtt")
    parser.add_argument("--usb-role", choices=("NOC", "NOC_LEAD", "HVAC", "ELEC", "IT", "SECURITY", "MANAGER"),
                        help="Live-only USB phone session, loopback, separate from Firebase")
    parser.add_argument("--test-push", action="store_true")
    parser.add_argument("--telegram-env", type=Path, help="Reuse a private Telegram settings file")
    parser.add_argument("--telegram-off", action="store_true", help="Disable Telegram for this session")
    parser.add_argument("--telegram-test", action="store_true", help="Route simulator notifications to the saved chat")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--stack", type=Path, help="Use a separate stack directory")
    parser.add_argument("--simulate", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--scenario-file", type=Path, help="Simulator scenario selector file")
    args = parser.parse_args()
    if args.usb_role and (args.mode != "live" or args.api_python or args.simulate):
        parser.error("Select a live USB session or Firebase, never both.")
    if args.test_push and (args.mode != "simulation" or not args.api_python):
        parser.error("--test-push requires simulation mode and --api-python")
    if args.telegram_test and (args.mode != "simulation" or not args.telegram_env):
        parser.error("--telegram-test requires simulation mode and --telegram-env")
    if args.telegram_off and args.telegram_env:
        parser.error("Choose a Telegram settings file or disable Telegram for this session")
    if args.telegram_off:
        os.environ["RG_TELEGRAM_DISABLED"] = "1"
    if args.telegram_env:
        if args.mode == "simulation" and not args.telegram_test:
            parser.error("To send labeled simulator messages, explicitly select --telegram-test")
        if not args.telegram_env.is_file():
            parser.error("The Telegram settings file could not be found")
        required = {"TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"}
        allowed = required | {"ALERT_LANG", "AI_PROVIDER", "AI_API_KEY", "AI_MODEL"}
        telegram = dict(
            (key, value.strip()) for key, _, value in
            (line.partition("=") for line in args.telegram_env.read_text(encoding="utf-8-sig").splitlines())
            if key in allowed or key.startswith(("TG_CHAT_", "TG_LANG_"))
        )
        if not all(telegram.get(key) for key in required):
            parser.error("The Telegram settings file needs TELEGRAM_TOKEN and TELEGRAM_CHAT_ID")
        if telegram.get("AI_PROVIDER") and (telegram["AI_PROVIDER"] not in {"gemini", "anthropic"}
                                            or not telegram.get("AI_API_KEY")):
            parser.error("An optional AI provider needs a supported AI_PROVIDER and a private AI_API_KEY")
        if args.telegram_test:
            os.environ["RG_TELEGRAM_TEST_CHAT"] = telegram["TELEGRAM_CHAT_ID"]
        for key in ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL"):
            telegram.setdefault(key, "")
        os.environ.update(telegram)
    if args.simulate:
        import fake_racks
        fake_racks.PORT = int(settings(args.simulate)["MQTT_HOST_PORT"])
        sys.argv = ["fake_racks.py", "--stack", str(args.simulate)]
        if args.scenario_file:
            sys.argv += ["--scenario-file", str(args.scenario_file.resolve())]
        fake_racks.main()
        return

    stack = args.stack.resolve() if args.stack else state_directory() / args.mode
    fresh = not (stack / ".env").exists()
    board_values = {}
    if args.device_settings:
        if args.mode != "live" or not fresh:
            parser.error("--device-settings requires a new, isolated live directory.")
        try:
            board_values = board_logins(args.device_settings)
        except (KeyError, OSError, ValueError):
            parser.error("Could not read a complete LIVE board configuration. No changes were made.")
        with socket.socket() as check:
            try:
                check.bind(("127.0.0.1", int(board_values["MQTT_HOST_PORT"])))
            except OSError:
                parser.error("The original broker port is busy. Stop the previous stack before using these boards.")
    if fresh:
        prepare(stack, args.mode)
        env = settings(stack)
        env.update(board_values)
        # Choose unused ports without disturbing another local project.
        for shift in range(20):
            ports = [int(env[key]) + shift * 100 for key in
                     ("MQTT_HOST_PORT", "INFLUX_HOST_PORT", "GRAFANA_HOST_PORT")]
            if board_values:
                ports[0] = int(board_values["MQTT_HOST_PORT"])
            probes = []
            try:
                for port in ports:
                    probe = socket.socket()
                    probes.append(probe)
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    probe.bind(("127.0.0.1", port))
                break
            except OSError:
                continue
            finally:
                for probe in probes:
                    probe.close()
        else:
            raise RuntimeError("No free local service ports. Close a previous RackGuard instance.")
        env.update(zip(("MQTT_HOST_PORT", "INFLUX_HOST_PORT", "GRAFANA_HOST_PORT"), map(str, ports)))
        (stack / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8")
        if args.mode == "room":
            dashboard = room_dashboard("room_live", legacy=True)
            (stack / "grafana/dashboards/data-center-monitor.json").write_text(
                json.dumps(dashboard, ensure_ascii=False, indent=2), encoding="utf-8")

    env = settings(stack)
    if env["RACKGUARD_MODE"] != args.mode:
        parser.error("Selected stack has a different telemetry mode")
    if not fresh and args.mode in ("simulation", "live"):
        refresh_code(stack, args.mode)
    if args.mqtt_bind:
        if args.mode != "live" or not any(args.mqtt_bind in ipaddress.IPv4Network(net)
                                         for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            parser.error("--mqtt-bind requires live mode and a private laptop IPv4 address")
        with socket.socket() as probe:
            probe.bind((str(args.mqtt_bind), 0))
        env["MQTT_BIND"] = str(args.mqtt_bind)
        (stack / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8")
    legacy_enabled = args.mode == "room" or (args.mode == "live" and args.legacy_room)
    native = Path(os.getenv("RG_WINDOWS_RUNTIME", str(ROOT))) / "native"
    broker = native / "mosquitto/mosquitto.exe"
    children = []
    failures = []
    closing = threading.Event()
    legacy = state_directory() / ("legacy-live" if args.mode == "live" else "legacy")
    if legacy_enabled:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.168.4.1", 80))
            address = probe.getsockname()[0]
        if ipaddress.ip_address(address) not in ipaddress.ip_network("192.168.4.0/24"):
            raise RuntimeError("Connect laptop Wi-Fi to ServerRoom-Node, then start the physical Room Sensor again.")
        legacy.mkdir(parents=True, exist_ok=True)
        acl = legacy / "legacy.acl"
        acl.write_text("topic readwrite serverroom/sr-node-01/telemetry\n"
                       "topic readwrite serverroom/sr-node-01/status\n", encoding="utf-8")
        (legacy / "mosquitto.conf").write_text(
            f"listener 1883 {address}\nallow_anonymous true\nacl_file {acl.as_posix()}\n"
            "persistence false\nlog_type all\n", encoding="utf-8")
        print("Keep the original Room Sensor firewall rule for its private 192.168.4.x adapter.", flush=True)

    def start_worker():
        try:
            mobile_api = None
            port = int(env["MQTT_HOST_PORT"])
            for _ in range(240):
                if closing.wait(1):
                    return
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    continue
            else:
                raise RuntimeError("Backend MQTT did not become ready.")
            if args.mode == "simulation":
                command = [sys.executable, __file__, "--simulate", str(stack)]
                if args.scenario_file:
                    command += ["--scenario-file", str(args.scenario_file.resolve())]
                children.append(subprocess.Popen(command))
            elif legacy_enabled:
                with (legacy / "broker.log").open("a", encoding="utf-8") as log:
                    children.append(subprocess.Popen([str(broker), "-c", str(legacy / "mosquitto.conf")],
                                                     stdout=log, stderr=subprocess.STDOUT))
                children.append(subprocess.Popen([
                    sys.executable, "-u", str(ROOT / "rackguard/tests/legacy_room_link.py"),
                    "--stack", str(stack), "--state", str(legacy), "--mosquitto", str(broker),
                    "--bind", address, "--external-broker"]))
            if args.api_python or args.usb_role:
                api_env = dict(os.environ)
                if args.api_python:
                    api_env.pop("PYTHONPATH", None)
                    api_env.pop("PYTHONHOME", None)
                # The API may display delivery configuration but cannot send Telegram messages.
                if api_env.get("TELEGRAM_TOKEN") and api_env.get("TELEGRAM_CHAT_ID"):
                    api_env["RG_TELEGRAM_CONFIGURED"] = "1"
                api_env = {k: v for k,v in api_env.items() if not k.startswith(("TELEGRAM_", "TG_CHAT_", "AI_", "SMTP_"))}
                command = [
                    str(args.api_python.resolve()) if args.api_python else sys.executable,
                    "-u", str(ROOT / "rackguard/backend/mobile_api.py"),
                    "--stack", str(stack)]
                if args.usb_role:
                    command.extend(["--usb-role", args.usb_role])
                if args.test_push:
                    command.append("--test-push")
                try:
                    mobile_api = subprocess.Popen(command, env=api_env)
                    children.append(mobile_api)
                except OSError as error:
                    print(f"Mobile API could not start: {error}. Grafana is still available.", flush=True)
            uid = {"simulation": "rackguard-g3-simulation", "room": "rackguard-room",
                   "live": "datacenter-monitor"}[args.mode]
            url = f"http://127.0.0.1:{env['GRAFANA_HOST_PORT']}/d/{uid}"
            if args.mode == "live":
                print(f"Hardware MQTT: {args.mqtt_bind or '127.0.0.1'}:{port}", flush=True)
            print("\nDashboard:", url, "\nKeep this window open. Press Ctrl+C to stop.\n", flush=True)
            if not args.usb_role:
                print("The laptop login is in the private stack .env. Keep that file off camera.", flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            api_failure_reported = False
            while not closing.wait(1):
                if mobile_api and mobile_api.poll() is not None and not api_failure_reported:
                    print("Mobile API stopped. Grafana is still available.", flush=True)
                    api_failure_reported = True
                if any(child.poll() is not None for child in children if child is not mobile_api):
                    raise RuntimeError("A RackGuard companion service stopped. Read the terminal error above.")
        except Exception as error:
            failures.append(str(error))
            print("STARTUP ERROR:", error, flush=True)
            import _thread
            _thread.interrupt_main()

    worker = threading.Thread(target=start_worker, daemon=True)
    worker.start()
    sys.argv = ["native_stack.py", "--stack", str(stack), "--influxd", str(native / "influx/influxd.exe"),
                "--grafana-home", str(native / "grafana"), "--mosquitto", str(broker)]
    if not args.mqtt_bind:
        sys.argv.append("--loopback-only")
    try:
        runpy.run_path(str(ROOT / "rackguard/tests/native_stack.py"), run_name="__main__")
    except KeyboardInterrupt:
        pass
    finally:
        closing.set()
        worker.join(timeout=3)
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
