# RackGuard for Android 1.5.2

Read START HERE.txt and 01 Project Documents / LIVE AND CONNECTIONS.md first.
Use the supplied local demonstration APK for a rehearsal. No Firebase keys are in it.

## Build the paired Android demo from source

With the Flutter SDK, JDK 17 and Android SDK installed, open PowerShell in this mobile directory.

```powershell
flutter pub get
flutter analyze
flutter test --dart-define=LOCAL_SIMULATOR=true
flutter build apk --debug --dart-define=LOCAL_SIMULATOR=true
```

Output is build/app/outputs/flutter-apk/app-debug.apk. For Wi-Fi simulation, enter the private laptop IPv4 address shown by the Windows launcher. The paired demo APK uses HTTP for this private simulator and the fixed USB endpoints. The production build uses an HTTPS API. Sign classroom updates with the original RackGuard signing key, kept privately by the team.

## Connection

- The paired build uses a fresh server-assigned code. The simulator uses port 28765. Live USB uses only 127.0.0.1 port 8765. A separate USB route maps port 18765 to Grafana. Paired builds use an authenticated POST to /v1/dashboard-ticket. The WebView posts the single-use ticket to /grafana/session within 30 seconds. The laptop uses its local Viewer account and redirects to the assigned dashboard. No password or app bearer is passed to the WebView. Only use the Wi-Fi simulator on a trusted network with simulated data. Production HTTPS keeps its own Grafana login.
- GET /v1/me gives the account, role, capabilities, Grafana URL and mode. GET /v1/overview, /v1/nodes/{node}, /v1/incidents/{id}, /v1/energy and /v1/cooling provide the views. Authorization is checked on every request.
- POST /v1/incidents/{id} submits an acknowledgement. POST /v1/cooling accepts only the mode full or smart. The rules service returns an observation-based result. Neither HTTP acceptance nor MQTT delivery confirms fan movement.
- POST /v1/device registers or removes a private Firebase token in the separately configured Firebase build. The API uses the same InfluxDB as Grafana. All setup values and live data stay on the team’s own system.

## Optional production notification build

1. Set up a Firebase Android app for org.rackguard.rackguard, Firebase Authentication email/password accounts and Cloud Messaging. Use an Android device with supported Google Play services. Create a local copy of firebase-defines.example.json and configure the trusted HTTPS origin. Place the matching Android resource values from the XML template in a private android/app/src/main/res/values/firebase.xml. Keep these files out of the ZIP.
2. Set a server-side GOOGLE_APPLICATION_CREDENTIALS file, RG_ROLE_MAP as a JSON map of Firebase UIDs to NOC, NOC_LEAD, HVAC, ELEC, IT, SECURITY or MANAGER, and RG_GRAFANA_BASE_URL for the HTTPS Grafana host. RG_GRAFANA_URLS can override individual links. Never put Admin credentials in the client.
3. Run the native live launcher with --api-python pointing to a separate Python environment containing firebase-admin, paho-mqtt 2.x and tzdata. Supply the commissioned MQTT address and optional legacy-room and private Telegram parameters. Use a trusted HTTPS reverse proxy for the localhost API. Never publish the plain HTTP port. Use Grafana access controls separately.
4. Build without LOCAL_SIMULATOR using --dart-define-from-file with the private local defines. Use a proper team signing configuration before distribution. Authenticate, allow notifications and register a device. Trigger one approved test alert while the app is backgrounded and check that tapping opens the correct incident. Repeat with the app dismissed, not force-stopped. Test routing, token refresh and sign-out. Android delivery requires this real device test.
5. For an unconfigured phone, use Telegram. Simulator login and USB sessions do not register Firebase tokens.

Official references

- [Android USB forwarding](https://developer.android.com/develop/ui/views/layout/webapps/access-local-server)
- [Flutter FCM setup](https://firebase.google.com/docs/cloud-messaging/flutter/client)
- [Flutter FCM reception](https://firebase.google.com/docs/cloud-messaging/flutter/receive)
