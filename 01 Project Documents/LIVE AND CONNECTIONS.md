# RackGuard 1.5.2 • Live connection

## Pick the right path

| What you want | Windows launcher inside 04 Demo | Android selection |
| --- | --- | --- |
| Rehearse on the same private network | Start RackGuard Wi-Fi Demo.cmd | Simulation with Wi-Fi on and the laptop IPv4 address |
| Rehearse on any trusted laptop by USB | Start USB Simulator.cmd | Simulation with Wi-Fi off |
| Show commissioned hardware | Start Live USB.cmd | Live via USB |

This folder includes the Windows runtime. Open the launchers in 04 Demo and install the APK from the same folder. Find board source and build instructions in 02 Hardware and Firmware.

## What connects to what

1. The two ESP32 rack nodes and the ESP8266 cooling controller publish readings to the laptop’s authenticated Mosquitto broker. The original Room Sensor remains STM32 plus ESP8266. Its legacy relay is optional.
2. The bridge writes the active stack’s data to its own InfluxDB. Rules and prediction services evaluate that feed. Data tagged as backfill cannot replace the latest live value on the phone.
3. The app calls the Python HTTP API. It never opens MQTT or InfluxDB directly. It sends a bearer code for a paired session or a Firebase ID token in a configured production build.
4. Grafana reads the same stack. Open Reports > Open Grafana to load your role’s dashboard. For paired USB and Wi-Fi simulations and live USB, the laptop exchanges a single-use ticket for a Viewer session. The app clears dashboard cookies on sign-out and startup. Production HTTPS continues to use a separate Grafana sign-in. The paired demo Viewer has read access to all demo dashboards. Selecting a role landing page does not isolate dashboard data. For individual staff deployment configure Grafana users, teams, folder and data-source permissions separately.
5. A phone’s USB cable connects its app to the laptop. The boards still need their own network connection to MQTT.

## Before a physical demonstration

- Commission the boards first with the project team. Check power, guards, safe loads, verified tachometers, node IDs, clock synchronization, MQTT accounts and the hardware emergency stop. Never stall a moving blade or disconnect energized wiring to create a test. Use a supervised, approved test fixture or the simulator.
- Keep the working Node 4 folder and evidence. The old Room Sensor can be demonstrated alone with the original launcher. For a combined demo the laptop needs a network interface on the rack LAN plus an adapter on ServerRoom-Node for the legacy bridge. Its broker and relay must not already be running. Use the original private network configuration and firewall rules only.
- Know the laptop’s private IPv4 address on the rack LAN. It must match the broker address configured on the boards. Do not expose any ports to the internet. Close competing project launchers. No flashing is part of these steps.
- Use an Android USB data cable and the official Android SDK Platform Tools. Allow USB debugging on one trusted phone only. The launcher uses adb -d and will stop if it cannot choose one USB phone. Do not run an unrelated ADB session on these ports.

## Start the live session

1. Open 04 Demo / Start Live USB.cmd. Type LIVE only when the hardware team is ready for normal automatic control. The operator of this trusted laptop chooses a single authorized phone role. The phone cannot change it in Settings.
2. Enter the laptop’s private rack address. Choose the legacy Room Sensor option only if its adapter is already connected. No real room readings are generated when it is absent.
3. On first startup only, a previously commissioned team may provide the path to the **four-node live** stack’s private .env on this laptop. The launcher reads the four device logins and MQTT port and generates separate service credentials. A room-only .env cannot provision the racks. Leaving the prompt empty generates new logins. Controllers that already use different logins will not connect. The launcher stores the live profile in your Windows Local AppData (under RackGuard G3). Keep that profile private. Verify the broker IP, port and device logins before expecting data.
4. If Telegram is needed, run **04 Demo / Configure Telegram Group.cmd** on this laptop before starting live. The launcher reuses the local private settings file when you press Enter at the Telegram prompt. You can also provide a private file path or type **OFF** to skip a saved setup. The settings include the bot token and chat ID, with optional role destinations and AI credentials. Keep them on the host. See **UPDATE 5 HANDOFF.md** for the group test.
5. Wait for the live session and its short-lived pairing code. Select Live via USB on Android. Enter the code. Tap Reports > Open Grafana. Keep all login screens off the recording. The USB pairing code expires in four hours and changes at each fresh API start.
6. Compare the same rack inlet, fan RPM and timestamps on the phone and dashboard. Also check one real door transition and a moment of offline status. Verify each new reading by sequence or timestamp. A network status can remain Online while a sensor or fan has failed.
7. End the session with Ctrl+C. Wait for the terminal to finish before unplugging. The launcher removes its USB routes. Disable USB debugging when finished.

## Commands and evidence

| Action | Who can request it | Actual check |
| --- | --- | --- |
| Acknowledge | Routed responding roles | Acknowledged name and event arrive from the backend |
| Full cooling | NOC, shift lead or HVAC | Two distinct valid increases in commanded AC fan RPM after the request |
| Return to Smart | HVAC or shift lead | The controller resumes automatic mode |
| Manager | Read-only | No control buttons and no command authorization |

The phone sends only a mode to POST /v1/cooling. The API checks the authenticated role. It publishes through a dedicated account to datacenter/central/mobile-cooling. The rules service applies the same role policy as Telegram and tracks the actual power-node telemetry. The API shows waiting until it receives a matching result. A command receipt, a fan relay or an old RPM cannot prove recovery. The app distinguishes already-full, timeout, failed or stale readings, and the simulator’s response. An RPM rise proves rotation. It does not prove a drop in inlet temperature.

The 60-second verification window and the RPM increase limits are initial engineering choices. Check them against real fan variability. A backup must have fresh tachometer feedback at or above the configured healthy threshold along with the expected relay and failure flags. The rack controller still owns its autonomous backup protection. The app cannot directly touch the heater, a relay or a PWM pin.

## Phone delivery

The included APK is a local demonstration build. Telegram is the fallback for alerts when it is closed. The mobile app can continue showing LAN data without the internet. Telegram and Firebase delivery both need internet. No phone notification can be promised until one reaches the actual target device.

Production uses a separate Flutter build, a trusted HTTPS API reverse proxy, Firebase Authentication, a private server-side Firebase Admin credential and a verified role map. Staff devices need notification permission and working Google Play services for FCM. On Huawei phones without those services, keep Telegram available. Force-stopping an Android app may block delivery until it is opened again. See 03 Software / mobile / README.md from the project root.

## Common issues

| Symptom | Check |
| --- | --- |
| App cannot sign in | Use the matching 1.5.2 launcher, correct mode and current code. Enter only the displayed laptop IPv4 address in Wi-Fi simulator mode. Check that both devices can reach each other on the private network. |
| USB connection fails | Use a data cable. Authorize just this laptop. Reconnect after closing the previous session. The USB launcher will not replace another application’s routes. |
| Grafana asks for a login | Check Settings for 1.5.2. Restart the updated laptop launcher and sign in with the new pairing code. Retry from Reports. The current laptop Viewer login is the manual fallback. |
| Grafana works but phone does not | The phone API is a separate service. Check the terminal. The local dashboard can continue without the API. |
| Missing live data | Recheck the board logins, broker address, port and trusted LAN firewall. Never substitute simulation while presenting a live result. |
| Cooling stays unconfirmed | Check power-node time, connectivity, real RPM and status flags. Do not keep pressing the button. Check the physical equipment. |
| No savings figure | Supply a genuine full-speed baseline and a matched live smart-mode measurement interval. Add an agreed tariff only for cost reporting. |

The simulator creates a separate new session each run. Its records are disposable. Live data persists in the new private profile. Never include a generated data folder in a handoff ZIP.
