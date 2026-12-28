# RackGuard G3 Update 5 and Android 1.5.2

## What to use

Open `START HERE.txt` and use `04 Demo / RackGuard-1.5.2.apk` with the launchers in the same Windows bundle. Use a short local extraction path and keep the old bundle as a fallback. Update 5 replaces Update 4. The same app and dashboards can be rehearsed in simulation while the hardware is being built.

## One Telegram group for all available nodes

The existing `@RackGuardG3TeamBot` can handle Room Sensor, Rack 1 and Cooling notifications from the combined live backend. Rack 2 can be added when ready. The ESP boards publish MQTT readings to the host laptop. They do not use separate Telegram bots, Telegram tokens or AI keys.

1. The bot owner should replace any token that appeared in a screenshot using `/revoke` in `@BotFather`. Keep the new token private on the host. The bot username remains the same.
2. In Telegram create a **private group** called **RackGuard Alerts**, add the four team members, and add `@RackGuardG3TeamBot` as a regular member. Keep bot privacy enabled. Team members can receive the group's alerts without a copy of the token.
3. Stop other RackGuard live sessions and the old standalone Room Sensor stack if either is polling the bot. Keep only one polling session on one laptop.
4. On the chosen demo laptop, double-click `04 Demo / Configure Telegram Group.cmd`. Paste the fresh token into the hidden prompt. The tool checks the bot identity and prints a short `/status@...` line with a temporary marker. Send that exact line inside the group, then press Enter on the laptop. Confirm the detected group title with `SAVE`. You can skip the optional Gemini key and still receive alerts. If you decide to enable Gemini, provision your own restricted API key privately and review your provider's quota, billing and data terms before testing. Group questions should contain only approved project information.
5. Leave the generated Telegram settings outside the shared project. Start `04 Demo / Start Live USB.cmd`, follow `LIVE AND CONNECTIONS.md`, and press Enter at the Telegram prompt to use the saved group. Type `OFF` if this session should skip Telegram. `TEAM NOTES.txt` documents the previous release's checks.
6. In the group send `/status@RackGuardG3TeamBot`. When the physical Room Sensor is connected, check that the reply shows fresh readings. Open and close the door reed switch normally and check that one alert and its resolution reach the group. When enabled and provisioned, use `/ask@RackGuardG3TeamBot Is the main entrance open?` and compare the answer with the app and Grafana. Telegram and the optional AI provider require internet access on the host.
7. As Rack 1 and Cooling arrive, view their status with the same group command. Acknowledge an appropriate alert to verify the group's workflow. The group can receive alerts, check status, ask questions and acknowledge incidents. Equipment commands remain with authorized app users or appropriately configured private role chats. Ordinary group conversation does not trigger the assistant.

Group setup uses a local helper so the token stays out of browser history and the group chat. If setup reports a poll conflict, stop the old bot poller and retry. A Telegram group is separate from Android 1.5.2 cloud push. Have teammates test whether Telegram itself notifies their phones with the app closed.

## Bench and presentation notes

- Use the big fan as the main rack fan where its tach output was verified. A small backup without a usable tach can be monitored via fan-branch current when that branch and the thresholds have been verified. Current detection is evidence of electrical load. It cannot confirm rotation or airflow and can miss a jammed fan. Keep those claims separate in the app test and presentation. A physical Full cooling confirmation that requires RPM still needs measured RPM from the affected cooling channels.
- For Menna's Rack 1, keep her own board configuration, relay polarity and local backup. When she chooses to flash after commissioning, check `FAN_HAS_TACH`, `BACKUP_HAS_TACH`, `HAS_LOAD_PROBE`, `HAS_HEATER_METER` and `INA_FAN_ADDR` against the actual build. Her one-INA219 fan configuration is at 0x40. The update locks out the heater when a required probe or heater meter is absent. Confirm the fuse, independent cutoff, emergency stop and safe power before any separate heater test.
- Leave rack supplies and loose power wires off during rework. For a fan fault, use the simulator or a supervised rated switch in a commissioned test fixture. Never pull or reconnect a live fan lead. Separate automatic fan learning during healthy operation from the five-minute temperature forecast. Only report measurements you actually captured.
- Start the real demo with the Room Sensor. Add Rack 1 and Cooling when their owners can verify power and network settings. Treat Rack 2 as absent if it has not been built. Do not claim that any physical board or real external AI provider has passed based on software tests alone.

## Software verification for this bundle

- 22 Flutter tests and 137 backend tests passed. The backend checks include group status, acknowledgement, the group control restriction and the private setup file.
- 14 Grafana pages and 266 queries passed with staged readings. Historical and energy panels can show missing data until an actual measurement interval exists.
- The release still needs a real Android installation on the intended phone, a combined physical Room Sensor, Rack 1 and Cooling test, and a real Telegram group message. The Gemini test is optional after alerts work.
