/*
 * Bridge sketch for the Room node (G3; was the G2 Server Room Node)
 * Board: Generic ESP8266 / NodeMCU
 * Libraries: PubSubClient 2.8
 *
 * Serial  (GPIO1 TX, GPIO3 RX) = STM32 link, 115200
 * Serial1 (GPIO2 TX only)      = debug prints
 * Web page shows the last record (phone browser): http://192.168.4.1 in AP mode,
 *   or the IP printed on the debug port in STA mode
 * G3 changes: joins the router (NET_MODE_STA), datacenter/room/* topics, room01 user,
 *   clean MQTT session (no commands queued while offline)
 */
#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <PubSubClient.h>
#include <time.h>
#include "config.h"

// /* ---------- MQTT ---------- */
// WiFiClient   net;
// PubSubClient mqtt(net);

/* ---------- web page ---------- */
ESP8266WebServer web(80);
String   g_lastJson  = "(nothing yet)";
uint32_t g_rxCount   = 0;
uint32_t g_okCount   = 0;
uint32_t g_failCount = 0;

void handleRoot()
{
  String h = F("<!DOCTYPE html><html><head><meta charset='utf-8'>"
               "<meta http-equiv='refresh' content='2'>"
               "<meta name='viewport' content='width=device-width,initial-scale=1'>"
               "<title>SR-NODE</title></head>"
               "<body style='font-family:sans-serif;margin:16px'>"
               "<h3>Server Room Node</h3>");
  h += "<p>MQTT: <b>" + String(mqtt.connected() ? "connected" : "not connected") + "</b></p>";
  h += "<p>Records received: <b>" + String(g_rxCount) + "</b> "
       "| published: <b>" + String(g_okCount) + "</b> "
       "| failed: <b>" + String(g_failCount) + "</b></p>";
  h += "<p>Last record:<br><code style='word-break:break-all;font-size:0.85em'>"
       + g_lastJson + "</code></p>";
  h += "<p><small>Refreshes every 2 s</small></p></body></html>";
  web.send(200, "text/html", h);
}

void handleData()
{
  web.send(200, "application/json", g_lastJson);
}

// /* ---------- MQTT ---------- */
// WiFiClient   net;
// PubSubClient mqtt(net);

unsigned long lastMqttTry = 0;
int brokerTry = 0;

void onMqttMessage(char *topic, byte *payload, unsigned int len)
{
  String cmd;
  for (unsigned int i = 0; i < len && i < 64; i++) {
    char c = (char)payload[i];
    if (c != '\n' && c != '\r') cmd += c;
  }
  Serial.print("CMD ");
  Serial.print(cmd);
  Serial.print('\n');
  Serial1.printf("[cmd] %s\n", cmd.c_str());
}

static IPAddress pickBroker()
{
  IPAddress fixed;
  bool haveFixed = strlen(MQTT_HOST) > 0 && fixed.fromString(MQTT_HOST);
#if NET_MODE == NET_MODE_AP
  IPAddress list[8]; int n = 0;
  if (haveFixed) list[n++] = fixed;
  /* also try every device connected to the AP */
  struct ip4_addr *iplist;
  uint8 count = wifi_softap_get_station_num();
  struct station_info *st = wifi_softap_get_station_info();
  while (st && n < 8) {
    list[n++] = IPAddress(st->ip.addr);
    st = STAILQ_NEXT(st, next);
  }
  wifi_softap_free_station_info();
  if (n == 0) return IPAddress();
  return list[(brokerTry++) % n];
#else
  return haveFixed ? fixed : IPAddress();
#endif
}

bool mqttConnect()
{
  IPAddress broker = pickBroker();
  if (!broker.isSet()) {
    Serial1.println("[mqtt] no broker IP yet");
    return false;
  }
  mqtt.setServer(broker, MQTT_PORT);
  Serial1.printf("[mqtt] trying %s\n", broker.toString().c_str());
  bool ok = mqtt.connect(DEVICE_ID, MQTT_USER, MQTT_PASS,
                         TOPIC_STATUS, 1, true, "offline", true);   // last true = clean session
  if (ok) {
    mqtt.publish(TOPIC_STATUS, "online", true);
    mqtt.subscribe(TOPIC_CMD, 1);
    brokerTry = 0;
    Serial1.printf("[mqtt] connected\n");
  } else {
    Serial1.printf("[mqtt] failed state=%d\n", mqtt.state());
  }
  return ok;
}

/* ---------- STM32 line handler ---------- */
String rxLine;

static long extractSeq(const String &json)
{
  int i = json.indexOf("\"seq\":");
  if (i < 0) return -1;
  return json.substring(i + 6).toInt();
}

void handleLine(const String &line)
{
  Serial1.printf("[rx] %s\n", line.c_str());

  if (line.startsWith("PUB ")) {
    String json = line.substring(4);
    long seq = extractSeq(json);
    g_lastJson = json;
    g_rxCount++;

    int end = json.lastIndexOf('}');
    if (mqtt.connected() && end >= 0) {
      /* add RSSI before closing brace */
      json = json.substring(0, end)
             + ",\"rssi_dbm\":" + String(WiFi.RSSI()) + "}";
      bool ok = mqtt.publish(TOPIC_TELEMETRY, json.c_str());
      Serial.printf(ok ? "OK %ld\n" : "FAIL %ld\n", seq);
      if (ok) g_okCount++; else { g_failCount++; }
      Serial1.printf("[pub] seq=%ld ok=%d\n", seq, ok);
    } else {
      Serial.printf("FAIL %ld\n", seq);
      g_failCount++;
    }
  }
  else if (line == "PING") {
    Serial.printf("PONG %d\n", mqtt.connected() ? 1 : 0);
    Serial1.printf("[ping] pong %d\n", mqtt.connected());
  }
  else if (line == "TIME?") {
    time_t now = time(nullptr);
    if (now > 1700000000) Serial.printf("TIME %lu\n", (unsigned long)now);
  }
}

/* ---------- setup / loop ---------- */
void setup()
{
  Serial.setRxBufferSize(1024);
  Serial.begin(115200);
  Serial1.begin(115200);
  Serial1.println("\n=== Bridge booting ===");

  WiFi.persistent(false);
#if NET_MODE == NET_MODE_AP
  WiFi.mode(WIFI_AP);
  WiFi.softAP(AP_SSID, AP_PASSWORD);
  Serial1.printf("[wifi] AP %s at %s\n",
                 AP_SSID, WiFi.softAPIP().toString().c_str());
#else
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);           // connection finishes in the background
  configTime(0, 0, "pool.ntp.org");
  Serial1.printf("[wifi] joining %s\n", WIFI_SSID);
#endif

  mqtt.setSocketTimeout(2);
  mqtt.setBufferSize(512);
  mqtt.setKeepAlive(15);
  mqtt.setCallback(onMqttMessage);

  web.on("/", handleRoot);
  web.on("/data", handleData);
  web.begin();
  Serial1.println("[web] started (port 80)");
}

void loop()
{
  web.handleClient();

  /* keep MQTT connected, retry every 5 s */
#if NET_MODE == NET_MODE_AP
  bool netUp = WiFi.softAPgetStationNum() > 0;
#else
  bool netUp = WiFi.status() == WL_CONNECTED;
  static bool shownIp = false;
  if (netUp && !shownIp) { Serial1.printf("[wifi] connected, IP %s\n", WiFi.localIP().toString().c_str()); shownIp = true; }
  if (!netUp) shownIp = false;
#endif
  if (netUp && !mqtt.connected() && millis() - lastMqttTry > 5000) {
    lastMqttTry = millis();
    mqttConnect();
  }
  mqtt.loop();

  // NTP can synchronize after the STM32's first probe.
  static unsigned long announcedAt = 0;
  time_t now = time(nullptr);
  if (now > 1700000000 && (announcedAt == 0 || millis() - announcedAt >= 60000)) {
    Serial.printf("TIME %lu\n", (unsigned long)now);
    announcedAt = millis();
  }

  /* read lines from STM32 */
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n') {
      rxLine.trim();
      if (rxLine.length()) handleLine(rxLine);
      rxLine = "";
    } else if (c != '\r') {
      if (rxLine.length() < 600) rxLine += c;
      else rxLine = "";
    }
  }
}
