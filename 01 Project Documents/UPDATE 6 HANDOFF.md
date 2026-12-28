# Update 6 · Telegram

Update 6 changes the Windows backend. Keep the RackGuard 1.5.2 APK. On the demo
laptop, pull `main` in the existing Git checkout so it keeps the same private
Telegram settings. A laptop using the extracted 1.5.2 release can update the
same folder from the current team ZIP. Restart **04 Demo / Start Live USB.cmd** when the live
hardware is ready and press **Enter** to use the saved Telegram group.

## Test in RackGuard Alerts

1. Send `/status@RackGuardG3TeamBot`. Check that it lists the connected devices,
   their readings, and any open alerts. Unconnected devices show no live readings.
2. Send `/steps@RackGuardG3TeamBot fan` for the written fan procedure and
   `/rounds@RackGuardG3TeamBot` for the room walk-through checklist.
3. With the Room Sensor sending live data, open and close the door switch.
   Check the group for the alert, acknowledge it, and confirm it clears.
4. Test planned work with `/work@RackGuardG3TeamBot rack 1 5 test`. Send
   `/handover@RackGuardG3TeamBot` to see the window, then end it with
   `/work@RackGuardG3TeamBot rack 1 done`. The command works without Gemini.
5. After a resolved incident, use the alert key shown in the recovery message,
   for example `/fixed@RackGuardG3TeamBot rack_02:fan reseated the connector`.
   Send the note within 30 minutes. The bot can surface it if the same fault recurs.
6. With Gemini configured privately, reply directly to a bot message or send
   `/ask@RackGuardG3TeamBot Is the main door open?`. Compare its answer to the
   live dashboard. Follow-up questions can use recent conversation in the same
   chat. Group commands can acknowledge alerts. Equipment control uses the
   authorized app or private operator chat.

Keep one live bot session running on the host with internet access. For a new
host, follow [Update 5 Telegram setup](UPDATE%205%20HANDOFF.md) and enter the
credentials in its private setup window. Keep bot tokens, API keys, and
`.env` out of the shared project.

## What's included

- The original alert is sent immediately. Important faults also get a follow-up
  with readings, a fresh time-to-27 °C estimate when available, confirmed
  actions or requested settings, and the first checks to make.
- `/steps`, `/rounds`, and `/fixed` work without a Gemini key.
- `/handover` lists who has each open alert, work in progress and recent fixes.
- `/work rack 1 30 changing the fan` marks that rack as under planned work.
  The bot records and defers eligible maintenance alerts, such as a prolonged
  in-hours rack door or a main-fan fault with verified backup RPM. Safety,
  sensor, offline, and security warnings still go out. Deferred faults that
  are still open are sent when the window ends. A deferred fan fault is sent
  immediately if the backup RPM can no longer be confirmed.
  Windows last 1 to 120 minutes and end on restart. Use `/work rack 1 done`
  to finish early.
- Room humidity at or above 65% for five minutes of valid readings raises a
  warning. It clears below 60%.

## Optional outside heartbeat

1. Create a [Healthchecks.io simple check](https://healthchecks.io/docs/configuring_checks/)
   with a one-minute period and two-minute grace. Connect email or Telegram
   notifications in Healthchecks.io.
2. On the chosen laptop, open PowerShell in **03 Software / RackGuard-Team**
   and run `.\runtime\python\python.exe -B .\state_paths.py --live-dir`. Open the
   `.env` in the displayed folder with a text editor and add
   `HEARTBEAT_URL=<private HTTPS ping URL>`. Save it outside the project.
3. Restart Live and check that Healthchecks.io receives a ping. When safe to
   stop the demo, close Live and verify that the service alerts roughly three
   minutes after the last successful ping. The check monitors the live rules
   loop reaching the service. Board status still uses the normal alerts.
