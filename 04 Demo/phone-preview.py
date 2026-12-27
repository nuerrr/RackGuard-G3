import ipaddress
import os, socket, subprocess as sp, sys, time, urllib.request, secrets
from pathlib import Path
team = Path(__file__).resolve().parents[1] / "03 Software/RackGuard-Team"
sys.path.insert(0, str(team))
from state_paths import scenario_path, state_directory
os.chdir(team)
native = Path(os.getenv("RG_WINDOWS_RUNTIME", str(team))) / "native"
for name in list(os.environ):
    if name.startswith(("TELEGRAM_", "TG_", "RG_TELEGRAM", "SMTP_", "AI_", "FIREBASE_",
                        "GEMINI_", "ANTHROPIC_", "GOOGLE_APPLICATION_", "GF_")):
        os.environ.pop(name)
root=state_directory() / ("phone-preview-" + secrets.token_hex(4))

PRIVATE_NETWORKS = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def private_ipv4(text):
    try:
        address = ipaddress.IPv4Address(text.strip())
    except ValueError:
        return None
    return str(address) if any(address in network for network in PRIVATE_NETWORKS) else None


def wifi_address():
    try:
        adapters = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        adapters = []
    options = sorted({host for adapter in adapters if (host := private_ipv4(adapter[4][0]))})
    if len(options) == 1:
        return options[0]
    for number, host in enumerate(options, start=1):
        print(f"{number}. {host}", flush=True)
    entry = input("Enter the number or this laptop's private IPv4 address: ").strip()
    if entry in {str(index) for index in range(1, len(options) + 1)}:
        return options[int(entry) - 1]
    return private_ipv4(entry)


selection = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
wifi_host = wifi_address() if selection == "--wifi" else (
    "127.0.0.1" if selection == "127.0.0.1" else private_ipv4(selection)
)
if not wifi_host:
    raise SystemExit("Use a private laptop IPv4 address, or open Start USB Simulator.cmd.")
origin = f"http://{wifi_host}:28765"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with socket.socket() as probe:
    try:
        probe.bind((wifi_host, 28765))
    except OSError:
        raise SystemExit("This address is unavailable. Close any previous demo or use the USB simulator.")
sys.path.insert(0,"rackguard/tests")
from simulation_stack import prepare
prepare(root)
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]
ports = set()
while len(ports) < 3:
    candidate = free_port()
    if candidate != 28765:
        ports.add(candidate)
mqtt, influx, grafana = sorted(ports)
with (root/".env").open("a") as f:
    f.write(f"MQTT_HOST_PORT={mqtt}\nINFLUX_HOST_PORT={influx}\nGRAFANA_HOST_PORT={grafana}\n")
os.environ["RG_SIMULATOR_CODE"]=secrets.token_hex(12)
children=[]
def start(*args, **kwargs):
    children.append(sp.Popen([sys.executable,"-u",*map(str,args)], **kwargs))
try:
    stack_env = dict(os.environ, GF_SERVER_ROOT_URL=origin + "/grafana/",
                     GF_SERVER_SERVE_FROM_SUB_PATH="false")
    start("rackguard/tests/native_stack.py","--stack",root,"--influxd",native/"influx/influxd.exe",
          "--grafana-home",native/"grafana","--mosquitto",native/"mosquitto/mosquitto.exe",
          "--loopback-only",env=stack_env)
    for attempt in range(240):
        if children[0].poll() is not None: raise RuntimeError("Simulator services exited")
        try:
            with opener.open(f"http://127.0.0.1:{grafana}/api/health",timeout=2):
                if all("MQTT connected: Success" in (root / "native-logs" / (name + ".log")).read_text(
                        encoding="utf-8", errors="ignore") for name in ("bridge", "rules")):
                    break
        except OSError:
            pass
        time.sleep(1)
    else: raise RuntimeError("Simulator startup timed out")
    scenario_file = scenario_path()
    scenario_file.write_text("normal\n", encoding="ascii")
    start("team_start.py", "--simulate", root, "--scenario-file", scenario_file)
    network = [] if wifi_host == "127.0.0.1" else ["--simulator-wifi", wifi_host]
    start("rackguard/backend/mobile_api.py","--stack",root,"--local-simulator","--port","28765",
          "--preview-dashboards",*network)
    for attempt in range(60):
        try:
            request = urllib.request.Request(f"http://{wifi_host}:28765/v1/me",
                headers={"Authorization":"Bearer "+os.environ["RG_SIMULATOR_CODE"]})
            with opener.open(request,timeout=6): break
        except urllib.error.HTTPError as error:
            if error.code == 401:
                raise RuntimeError("Another RackGuard API answered with a different access code. Use the original session.") from None
            time.sleep(1)
        except OSError: time.sleep(1)
        if children[-1].poll() is not None: raise RuntimeError("Mobile API stopped.")
    else:
        raise RuntimeError("The phone API did not pass its startup check.")
    print(f"API address: http://{wifi_host}:28765",flush=True)
    if wifi_host != "127.0.0.1":
        print(f"Laptop IPv4 address for the Wi-Fi simulator: {wifi_host}", flush=True)
    print("Grafana (same simulated feed): " + origin + "/grafana/d/rackguard-noc-simulation?refresh=5s", flush=True)
    print("Keep the codes off camera. Stop this demo with Ctrl+C.", flush=True)
    while all(p.poll() is None for p in children): time.sleep(2)
    raise RuntimeError("A demo component stopped")
except KeyboardInterrupt:
    pass
finally:
    for child in reversed(children):
        if child.poll() is None: sp.run(["taskkill","/PID",str(child.pid),"/T","/F"],capture_output=True)

