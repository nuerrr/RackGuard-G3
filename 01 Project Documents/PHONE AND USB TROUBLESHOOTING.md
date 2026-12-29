# Phone connection and Rack 1 USB reader

## Test the app without hardware

1. On the Windows laptop, extract the complete RackGuard Windows release. Install the Android APK from **04 Demo** on the phone. The Windows host needs the bundled runtime and [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) on PATH or in the Android SDK.
2. On Android, enable **Developer options** and **USB debugging**. Use a USB data cable to connect the phone to the host laptop. Unlock the phone and tap **Allow** on the USB debugging prompt.
3. On Windows, run **04 Demo / Start USB Simulator.cmd**. Keep the window open. If it fails, check that only one Android phone is connected and run **adb devices**. A phone listed as **unauthorized** still needs approval on its screen. A phone missing from the list needs a data cable, a working port, or its Windows USB driver.
4. On the phone, sign out of any old session. Select **Simulation**, switch **Wi-Fi simulator** off and enter the latest **NOC_LEAD** access code from the Windows window. Simulated data should load.
5. To test over Wi-Fi instead, use **Start RackGuard Wi-Fi Demo.cmd**, connect the phone and laptop to the same private network, then select **Simulation** with **Wi-Fi simulator** on. Enter the laptop IPv4 and the launcher code in the app. The Wi-Fi password is entered in Android's Wi-Fi settings.

## Show a commissioned rack

1. Follow [Live and connections](LIVE%20AND%20CONNECTIONS.md) and start **Start Live USB.cmd** on the Windows host. Keep the phone connected to that laptop. Choose **Live via USB** on Android and use the live pairing code from the current window.
2. If the app opens but shows **Awaiting data**, **Stale** or **Offline**, check the corresponding node in Grafana on the host. If both show missing or stale readings, check board power, then the board's Wi-Fi and MQTT connection. The boards' network name and password go in their firmware or local board configuration. The MQTT address, port and board login must match the live host's private settings.
3. For a **Rack 1 USB bench test**, connect its ESP32 by USB data cable to the same laptop. In Device Manager under **Ports (COM & LPT)**, find its USB serial port. Close Arduino Serial Monitor and any old USB reader using that port.
4. Double-click **04 Demo / Read Rack 1 over USB.cmd**, enter the port shown in Device Manager and leave the reader open. When **Rack 1 USB reading saved** appears, check that the app or Grafana shows a fresh timestamp. Reopening the phone app alone cannot restore missing board telemetry.
5. If the reader sees no samples after about 30 seconds, check the port and cable. The reader expects a board set up as **RACK-01** running the project firmware at 115200 baud. A board that stops emitting telemetry needs board-side diagnosis. The reader does not flash the board or send commands over serial.

The USB reader reports actual Rack 1 serial samples. MQTT is still used for equipment controls, rules and the other nodes. You can plug the phone and the ESP32 into separate USB ports at the same time. Other boards use the documented Wi-Fi and MQTT setup.

## Gemini on the host

Run **04 Demo / Configure Gemini Key.cmd** after the team's Telegram group has been configured. Copy the key from Google AI Studio and paste it in the masked field. The helper keeps the existing group and stores the key in the private local profile after Google accepts it. Start a new Live session with the saved Telegram settings to load the key. Telegram needs a working internet connection from the laptop to its bot API.

To try Gemini in the private Telegram group without hardware, open **04 Demo / Start Telegram Gemini Demo.cmd**. See [Setup and verification](SETUP%20AND%20VERIFICATION.md).

For the local Rack 1 demo, open **04 Demo / Ask Gemini.cmd** while Live USB and the Rack 1 reader are running. This window uses Gemini Flash-Lite by default, with the same locally saved key. When you click **Ask Gemini**, it sends the question and a fresh Rack 1 USB sample when available to Google. This window has no equipment controls and works separately from Telegram.
