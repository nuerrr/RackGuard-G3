"""Start the selected, isolated local session and route only the demo ports via USB."""
import ipaddress
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

DEMO = Path(__file__).resolve().parent
ROOT = DEMO.parent / "03 Software" / "RackGuard-Team"
sys.path[:0] = [str(ROOT), str(ROOT / "rackguard" / "tests")]
from simulation_stack import settings
from state_paths import state_directory, telegram_settings_path


def locate_adb():
    choices = [shutil.which("adb")]
    for variable in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        if os.getenv(variable):
            choices.append(Path(os.environ[variable]) / "platform-tools/adb.exe")
    choices.extend([Path(os.getenv("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe",
                    Path("D:/phone-tools/android-sdk/platform-tools/adb.exe")])
    tool = next((Path(p).resolve() for p in choices if p and Path(p).is_file()), None)
    if not tool:
        raise SystemExit("Android Platform Tools not found. Install the official tools and add adb to PATH.")
    return tool


def answer(prompt):
    return input(prompt + " ").strip().strip('"')


def live_options():
    print("LIVE hardware. This starts real automation, including normal cooling rules.")
    print("Do this only after commissioning the hardware. Keep this screen private.")
    if answer("Enter LIVE to continue or press Enter to cancel.").upper() != "LIVE":
        raise SystemExit("No hardware session started.")
    permitted = ("NOC", "NOC_LEAD", "HVAC", "IT", "ELEC", "SECURITY", "MANAGER")
    print("Authorized laptop operator only. Choose a role for this phone session.")
    role = answer("NOC / NOC_LEAD / HVAC / IT / ELEC / SECURITY / MANAGER").upper()
    if role not in permitted:
        raise SystemExit("Role not recognized.")
    address = answer("Laptop IPv4 on the private rack network, e.g. 192.168.1.20")
    try:
        addr = ipaddress.IPv4Address(address)
    except ValueError:
        raise SystemExit("Use the laptop address assigned by the rack router.") from None
    if not any(addr in ipaddress.IPv4Network(c) for c in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise SystemExit("A private rack network is required.")
    opts = ["--mode","live","--usb-role",role,"--mqtt-bind",str(addr),"--no-browser"]
    if answer("Also connected to ServerRoom-Node on a separate adapter? Type Y to use it.").upper() == "Y":
        opts.append("--legacy-room")
    if not (state_directory() / "live" / ".env").is_file():
        file = answer("Existing LIVE stack .env path for matching board logins, or Enter for new board logins.")
        if file:
            opts.extend(["--device-settings",file])
    saved = telegram_settings_path()
    if saved.is_file():
        file = answer("Telegram group configured. Enter to use it, OFF to skip, or type a different private file path.")
        if not file:
            file = str(saved)
    else:
        file = answer("Optional private Telegram settings file path. Press Enter to run without Telegram.")
    if file and file.upper() != "OFF":
        opts.extend(["--telegram-env",file])
    else:
        opts.append("--telegram-off")
    return [sys.executable,"-B","-u",str(ROOT / "team_start.py"),*opts]


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("simulation","live"):
        raise SystemExit("Use the USB simulator or live launcher.")
    os.chdir(ROOT)
    adb = locate_adb()
    # -d requires precisely one physical USB device. It never chooses a network phone or an emulator.
    def usb(*args, check=True):
        result = subprocess.run([str(adb),"-d",*args],capture_output=True,text=True,timeout=20)
        if check and result.returncode:
            raise SystemExit("Connect one trusted USB phone. Authorize this laptop and check USB debugging.")
        return result
    if usb("get-state").stdout.strip() != "device":
        raise SystemExit("Unlock the phone and accept USB debugging on this trusted laptop.")
    live = sys.argv[1] == "live"
    args = live_options() if live else [sys.executable,"-B","-u",str(DEMO/"phone-preview.py"),"127.0.0.1"]
    added = []
    def forward(device,host):
        result = usb("reverse","--no-rebind",f"tcp:{device}",f"tcp:{host}",check=False)
        if result.returncode:
            raise SystemExit(f"Could not reserve USB port {device}. Close the old session and reconnect the cable.")
        added.append(device)
    proc = None
    try:
        forward(8765,8765) if live else forward(28765,28765)
        env = {k:v for k,v in os.environ.items() if not k.startswith(
            ("TELEGRAM_", "TG_", "AI_", "SMTP_", "RG_TELEGRAM", "FIREBASE_", "GF_", "GOOGLE_APPLICATION_"))}
        proc = subprocess.Popen(args,env=env)
        if live:
            profile = state_directory() / "live"
            for _ in range(180):
                if proc.poll() is not None:
                    break
                if (profile/".env").is_file():
                    current=settings(profile)
                    if current.get("RACKGUARD_MODE")=="live" and current.get("GRAFANA_HOST_PORT"):
                        forward(18765,int(current["GRAFANA_HOST_PORT"]))
                        break
                time.sleep(0.5)
            else:
                raise SystemExit("Could not determine the live Grafana port.")
        while proc.poll() is None:
            time.sleep(1)
        if proc.returncode:
            raise SystemExit("Session did not start or a service failed. See the messages above.")
    except KeyboardInterrupt:
        print("Stopping this session.")
    finally:
        if proc and proc.poll() is None:
            try:
                proc.wait(timeout=18)
            except subprocess.TimeoutExpired:
                # Only this launcher’s child process tree.
                subprocess.run(["taskkill","/PID",str(proc.pid),"/T","/F"],capture_output=True)
        for port in added:
            try:
                usb("reverse","--remove",f"tcp:{port}",check=False)
            except (OSError,subprocess.TimeoutExpired):
                pass

if __name__ == "__main__":
    main()
