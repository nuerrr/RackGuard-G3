# RackGuard setup and verification

| Goal | Windows launcher in 04 Demo | What you need |
| --- | --- | --- |
| Try Telegram and Gemini | Start Telegram Gemini Demo.cmd | Telegram and internet on the host |
| Rehearse the Android app or Grafana | Start USB Simulator.cmd or Start RackGuard Wi-Fi Demo.cmd | Android for the app, no boards |
| Show live hardware | Start Live USB.cmd | Commissioned boards and one Android phone over USB |

## First setup

1. Download **RackGuard-Team-1.5.2-Update-6.zip** from the Assets section of [Release 1.5.2](https://github.com/nuerrr/RackGuard-G3/releases/tag/v1.5.2). The bundle includes the Windows runtime and Android 1.5.2.
2. Extract the ZIP fully and open **START HERE.txt**. If you use a Git clone, follow the README to copy the bundled runtime and APK into it. Run launchers from the same project folder so they share a private Windows profile.
3. For phone pairing, install Android Platform Tools and use one authorized Android phone over USB or the documented Wi-Fi simulator. Follow [Phone and USB troubleshooting](PHONE%20AND%20USB%20TROUBLESHOOTING.md).

## Record Telegram and Gemini without boards

1. In Telegram, create a bot with **@BotFather** or use your existing team bot. Add it to a private team group. Run **04 Demo → Configure Telegram Group.cmd**. Paste the bot token in the hidden prompt, send the exact challenge in the group, and type **SAVE** when the launcher finds the group. Press Enter at the optional Gemini key prompt to use the next step.
2. Run **04 Demo → Configure Gemini Key.cmd**. Copy your key, click **Paste**, then **Verify and save**. Keep the token, API key and private settings outside Git and the recording. Existing hosts can reuse their saved group and key. [Google AI Studio](https://aistudio.google.com/apikey)
3. Close any other session using this bot. Run **04 Demo → Start Telegram Gemini Demo.cmd**, leave that window open and keep the host online. It prints the username of the bot you configured. Run only one listener for each bot.
4. Send the printed **/status@YourBot** command in your private group. Check for **RackGuard demo | No live hardware**. Try **/steps@YourBot fan** to see the written checklist.
5. Replace **YourBot** with your actual bot username in these questions. Check the language and compare the advice with the written checklist. Keep the demo label visible in the recording.

~~~text
/ask@YourBot Imagine a rack fan stops. What should the operator check first, and why?
/ask@YourBot اشرحي بالمصري في جملتين إزاي RackGuard بيساعد فريق التشغيل لو حرارة الراك بدأت تعلى.
~~~

The demo sends addressed questions and applicable written procedures to Gemini. It has no live telemetry, automatic alerts or equipment controls. It ends after 15 minutes, 10 replies or Ctrl+C. RackGuard retries one temporary Gemini server error. If errors persist, check internet access, credentials or provider quota.

## Verify live hardware

1. Stop the Telegram-only demo. Start the normal Live host and accept the saved Telegram settings if you want the live bot. Follow [Live and connections](LIVE%20AND%20CONNECTIONS.md) for board credentials, MQTT address and phone pairing.
2. Verify each board in Grafana and the app. Check fresh timestamps, a door transition and a known-good fan reading. For USB-only Rack 1 readings, use **Read Rack 1 over USB.cmd**. Room and Cooling have their own connections.
3. Verify **/status** and a live question in the group. Verify one supervised alert and acknowledgement with the actual equipment. The Telegram-only demo verifies the chat and Gemini paths.
4. For a new host, transfer only the needed board settings privately and verify its broker address. Configure the private Telegram and Gemini settings on the host. Use the current USB pairing code from the new Live window.
