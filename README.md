# RackGuard G3

Two ESP32 racks, an ESP8266 cooling controller and the STM32/ESP8266 Room Sensor feed one Windows backend. Android and Grafana show the same readings. This repository is the team's source of truth.

## Final project documents

- [Technical report](01%20Project%20Documents/RackGuard%20Report.docx)
- [Presentation](01%20Project%20Documents/RackGuard%20Presentation.pptx)

## Run the demo on Windows

Use the [setup and verification guide](01%20Project%20Documents/SETUP%20AND%20VERIFICATION.md) to choose the phone simulator, the hardware-free Telegram and Gemini demo, or the live hardware session.

Read the [Update 5 handoff](01%20Project%20Documents/UPDATE%205%20HANDOFF.md) for team Telegram setup.
Read the [Update 6 handoff](01%20Project%20Documents/UPDATE%206%20HANDOFF.md) for the new Telegram commands and live test. It uses the same Android 1.5.2 APK.

1. Open [Release 1.5.2](https://github.com/nuerrr/RackGuard-G3/releases/tag/v1.5.2). Under **Assets**, download **RackGuard-Team-1.5.2-Update-6.zip**. The previous [1.5.1 release](https://github.com/nuerrr/RackGuard-G3/releases/tag/v1.5.1) is still available.
2. Extract the full ZIP to a short path such as D:\RG. Open **START HERE.txt**. Install **04 Demo / RackGuard-1.5.2.apk** on Android.
3. For rehearsal, open **04 Demo / Start USB Simulator.cmd** with one authorized phone. Choose **Simulation** on the phone, turn Wi-Fi simulator off and use the current laptop code. USB needs Android Platform Tools. For Wi-Fi rehearsal, use **Start RackGuard Wi-Fi Demo.cmd** instead.
4. Open **RackGuard Simulator Controls.cmd**. Press **2** for a Rack 2 fan fault, acknowledge in the app, press **1** for recovery and check **Alerts → Alert history**. Use **Reports → Open Grafana** to check the dashboard.

Simulation is tested. The combined physical setup still needs a supervised bench run. Keep Demo Heat and Cost Test closed until the team has checked the hardware protections.

See the [phone and USB troubleshooting guide](01%20Project%20Documents/PHONE%20AND%20USB%20TROUBLESHOOTING.md) for sign-in, missing hardware readings, the Rack 1 USB reader and the Gemini demo.

## Connect real boards

Read [Live and connections](01%20Project%20Documents/LIVE%20AND%20CONNECTIONS.md) first. Choose one host laptop and keep its project path fixed. After commissioning, use **04 Demo / Start Live USB.cmd** and **Live via USB** on Android. USB connects the phone. The boards reach the laptop through the network.

- Give each board owner only her own settings privately. Copy config.h.example to config.h locally. Use the actual **Hardware MQTT** address and port printed by the live launcher, even if the template suggests a different port.
- The racks share one sketch. Each needs a distinct NODE_ID, TOPIC_BASE and MQTT login. Confirm sensor addresses and probe assignments on each board.
- If using the original Room Sensor's ServerRoom-Node network, the laptop needs a separate adapter for it alongside the rack network.
- Compare fresh RPM, temperatures and timestamps in the app and Grafana. Test Telegram delivery separately. This demo APK has no background cloud push.

## Edit with GitHub Desktop

1. **Clone repository** once. Pick a short folder such as D:\RG-dev. If this folder is already a Git checkout, use **Add local repository** instead.
2. To run from a new clone, extract the release ZIP elsewhere. Copy just **deps**, **native** and **runtime** from **03 Software / RackGuard-Team** into the matching folder in your clone. Copy the APK into **04 Demo** if needed. These files stay local. Keep your existing live laptop checkout in place.
3. Switch to **main**, click **Fetch origin**, then **Pull origin** if offered. Create a branch for your change, for example **rack2-fan**.
4. Edit, test and review **Changes**. Commit to your branch, publish it and open a pull request to **main**. Include what you tested and whether you used a simulator or real hardware.
5. After review and merge, everyone switches to **main** and pulls. App source changes require a rebuilt APK. Firmware changes require a new build and upload to the relevant board. A pull alone does neither.

Keep passwords, local device settings, keys, databases and recordings private. Check the file list before committing. Only the team release maintainer needs **Make Team ZIP.cmd** to make a new Windows bundle.

## Find the code

| Folder | Contents |
| --- | --- |
| 01 Project Documents | Scope, team notes and live setup |
| 02 Hardware and Firmware / Firmware | rack_node, power_node, room_node and bench sketches |
| 03 Software / mobile | [Flutter source, test and build steps](03%20Software/mobile/README.md) |
| 03 Software / RackGuard-Team / rackguard | Backend, prediction, rules, MQTT, Grafana and tests |
| 04 Demo | Windows launchers and simulator controls |

For the paired Android demo, run **flutter test --dart-define=LOCAL_SIMULATOR=true** from the mobile folder after installing dependencies. Use the desktop release for the Windows runtime. The optional Telegram assistant needs separate private settings.
