// Power/AC node - ESP32 (Arduino-ESP32 core 3.x) or ESP8266 NodeMCU (ESP8266 core 3.x) - low voltage only
// Two "AC units" (12 V supply fans): the central node picks which run (lead/lag, N+1) and how fast (smart cooling).
//
// The same sketch builds for both boards; pick the board in Tools > Board:
//   ESP32 Dev Module            -> the original ESP32 wiring below.
//   NodeMCU 1.0 (ESP-12E Module) -> the ESP8266 wiring below. The ESP8266 has too few pins, so the two AC
//                                  alarm switches, the mains switch, the LED and the buzzer move to a PCF8574
//                                  I2C expander on the same I2C bus as the INA219s and the LCD.
//
// Fan speed (both boards): 3-wire fans are driven in DC mode. PWM pin -> 1k -> 2N2222 base (emitter to GND);
// collector -> 4.7k -> point J and -> 10k -> point A; point A -> 10 uF to GND and -> TIP122 base; +12 V -> INA219
// VIN+ ; INA219 VIN- -> point J -> relay COM ; relay NC -> TIP122 collector ; TIP122 emitter -> fan red.
// Tach -> pin with 10k to 3.3 V. Bench test while building: firmware/power_node_test/power_node_test.ino.
// The 2N2222 inverts, so PWM_INVERTED stays true. 4-pin fans still work: PWM pin -> 1k -> 2N2222 -> fan's PWM wire.
#if defined(ESP8266)
#include <ESP8266WiFi.h>
#else
#include <WiFi.h>
#endif
#include <time.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <Adafruit_INA219.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#if !defined(ESP8266)
#include <esp_task_wdt.h>
#endif
#include "config.h"

// Fans whose yellow wire gives no speed pulses (our SANLY SF5010SM): "turning" is judged from the current that the
// INA219 measures in that fan's own supply, and no RPM is reported, because none is measured.
// A fan that is unplugged, unpowered or cut off by its relay is detected. A jammed fan can still draw current:
// hold the blade once, watch ac1_ma, and set FAN_RUN_MA from that test.
#ifndef FAN_HAS_TACH
#define FAN_HAS_TACH 0           // 1 = fans with a real tachometer wire (RPM is then measured and used)
#endif
#ifndef FAN_RUN_MA
#define FAN_RUN_MA 6.0f          // above this = turning. Measured: about 3 mA stopped, 12 mA or more at 50 % speed
#endif
#if !FAN_HAS_TACH && SUPPLY_MIN_PWM < 50
#undef SUPPLY_MIN_PWM
#define SUPPLY_MIN_PWM 50        // these fans were seen turning at 50 %; lower speeds are not proven
#endif
#ifndef PCF8574_ADDR
#define PCF8574_ADDR 0x20        // PCF8574 expander (ESP8266 only); 0x38 on PCF8574A boards (tried automatically)
#endif
#ifndef PWM_FREQ_HZ
#define PWM_FREQ_HZ 25000        // 25 kHz for 4-pin fans; DC mode with the RC filter works at any value
#endif

// ---- local display at the cooling units (Scope doc 6.1/6.2): 16x2 LCD with an I2C backpack (PCF8574, HW-61) ----
// Needs the library "LiquidCrystal I2C" by Frank de Brabander (Library Manager). With LCD_ENABLED 0 in
// config.h the node builds without that library and runs exactly as before, just without the display.
// With the LCD enabled but not connected, the node finds no display at start-up and carries on without it.
#ifndef LCD_ENABLED
#define LCD_ENABLED 1
#endif
#ifndef LCD_ADDR
#define LCD_ADDR 0x27            // most HW-61 backpacks; 0x3F on PCF8574A boards (tried automatically)
#endif
#if LCD_ENABLED
#include <LiquidCrystal_I2C.h>   // "No such file": install "LiquidCrystal I2C" (Frank de Brabander), or set LCD_ENABLED 0
#define HAVE_LCD 1
#else
#define HAVE_LCD 0
#endif

#if defined(ESP8266)
// NodeMCU labels in brackets. Boot-strap pins: GPIO2 (D4) and GPIO15 (D8) are safe here because the DS18B20
// pull-up keeps D4 high and the 2N2222 base keeps D8 low at boot. GPIO3 (RX) is used as a relay output, so the
// serial port is transmit-only (uploading still works over USB). GPIO0 (D3) is the SCL of the AC 2 INA219
// when its A0 pad is not soldered (see PIN_SCL2). GPIO1 (TX) stays free.
const int PIN_SDA = 4 /*D2*/, PIN_SCL = 5 /*D1*/, PIN_DS18B20 = 2 /*D4*/;
const int PIN_TACH[2] = {14 /*D5*/, 12 /*D6*/}, PIN_PWM[2] = {13 /*D7*/, 15 /*D8*/}, PIN_RELAY[2] = {16 /*D0*/, 3 /*RX*/};
// PCF8574 pins: P0 AC 1 alarm, P1 AC 2 alarm, P2 mains (switches to GND), P3 LED, P4 buzzer (both switched to GND)
const uint8_t PCF_ALARM[2] = {0x01, 0x02}, PCF_MAINS = 0x04, PCF_LED = 0x08, PCF_BUZZER = 0x10;
#else
const int PIN_SDA = 21, PIN_SCL = 22, PIN_DS18B20 = 4;
const int PIN_TACH[2] = {34, 35}, PIN_PWM[2] = {32, 33}, PIN_RELAY[2] = {26, 27};
const int PIN_ALARM[2] = {16, 17};          // each AC unit's alarm contact (compressor/refrigerant fault)
const int PIN_MAINS = 18, PIN_BUZZER = 19, PIN_LED = 25;
#endif

Adafruit_INA219 ina1(0x40), ina2(0x41);    // in series with AC 1 and AC 2
#if defined(ESP8266)
// No soldering needed: if the AC 2 INA219 has no solder on A0 it has the same address (0x40) as the AC 1 one.
// Then its SCL wire goes to D3 instead of the shared SCL row (VCC, GND and SDA stay shared). Found automatically.
const int PIN_SCL2 = 0;                    // D3 (GPIO0): the board's own pull-up keeps it high at start-up
Adafruit_INA219 ina2onD3(0x40);
bool ina2UsesD3 = false;
void i2cPort2(bool on) { Wire.begin(PIN_SDA, on ? PIN_SCL2 : PIN_SCL); }
#endif
OneWire oneWire(PIN_DS18B20);
DallasTemperature ds18(&oneWire);
WiFiClient net;
PubSubClient mqtt(net);

volatile uint32_t pulses[2] = {0, 0};
#if defined(ESP8266)
void IRAM_ATTR onTach1() { pulses[0]++; }      // single core: the loop reads them with interrupts off
void IRAM_ATTR onTach2() { pulses[1]++; }
uint32_t nodeRandom() { return ESP.random(); }
#else
portMUX_TYPE tachLock = portMUX_INITIALIZER_UNLOCKED;
void IRAM_ATTR onTach1() {
  portENTER_CRITICAL_ISR(&tachLock);
  pulses[0]++;
  portEXIT_CRITICAL_ISR(&tachLock);
}
void IRAM_ATTR onTach2() {
  portENTER_CRITICAL_ISR(&tachLock);
  pulses[1]++;
  portEXIT_CRITICAL_ISR(&tachLock);
}
uint32_t nodeRandom() { return esp_random(); }
#endif

// Reads both tach counters and clears them.
void takePulses(uint32_t &p0, uint32_t &p1) {
#if defined(ESP8266)
  noInterrupts();
  p0 = pulses[0]; p1 = pulses[1];
  pulses[0] = 0; pulses[1] = 0;
  interrupts();
#else
  portENTER_CRITICAL(&tachLock);
  p0 = pulses[0]; p1 = pulses[1];
  pulses[0] = 0; pulses[1] = 0;
  portEXIT_CRITICAL(&tachLock);
#endif
}

bool i2cPresent(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}

void pwmWrite(int pin, int pct) {                   // pct 0..100 on the pin
#if defined(ESP8266)
  analogWrite(pin, pct * 255 / 100);
#else
  ledcWrite(pin, pct * 255 / 100);
#endif
}

// ---- alarm, mains, LED and buzzer: own pins on the ESP32, the PCF8574 on the ESP8266 ----
#if defined(ESP8266)
uint8_t pcfAddr = 0, pcfOut = 0xFF;                 // 1 = input or output off (PCF8574 pins only pull down)
bool pcfWrite() {
  Wire.beginTransmission(pcfAddr);
  Wire.write(pcfOut);
  return Wire.endTransmission() == 0;
}
void ioBegin() {
  pcfAddr = i2cPresent(PCF8574_ADDR) ? PCF8574_ADDR : (i2cPresent(0x38) ? 0x38 : (i2cPresent(0x20) ? 0x20 : 0));
  if (pcfAddr && pcfWrite()) Serial.printf("PCF8574 found at 0x%02X\n", pcfAddr);
  else { pcfAddr = 0; Serial.println("PCF8574 missing: mains reads as lost, alarms and LED/buzzer unavailable"); }
}
// A missing or unreadable expander reads as "mains lost", like a broken wire on the ESP32: it fails safe.
void readInputs(bool &mains, bool alarm[2]) {
  int v = -1;
  if (pcfAddr && Wire.requestFrom(pcfAddr, (uint8_t)1) == 1) v = Wire.read();
  mains = v >= 0 && !(v & PCF_MAINS);               // switch closed to GND = mains present
  for (int i = 0; i < 2; i++)
    alarm[i] = v >= 0 && i < AC_UNITS && ((v & PCF_ALARM[i]) == 0) == AC_ALARM_ACTIVE_LOW;
}
void setOutputs(bool buzzer, bool led) {
  uint8_t out = 0xFF & ~((buzzer ? PCF_BUZZER : 0) | (led ? PCF_LED : 0));
  if (pcfAddr && out != pcfOut) { pcfOut = out; pcfWrite(); }
}
#else
void ioBegin() {
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_LED, OUTPUT);
  pinMode(PIN_MAINS, INPUT_PULLUP);                  // switch closed to GND = mains present
  for (int i = 0; i < 2; i++) pinMode(PIN_ALARM[i], INPUT_PULLUP);   // 16 and 17: alarm contact to GND
}
void readInputs(bool &mains, bool alarm[2]) {
  mains = digitalRead(PIN_MAINS) == LOW;             // a broken wire reads as "mains lost": fails safe
  for (int i = 0; i < 2; i++)                        // fault contact closed to GND = that unit reports a fault
    alarm[i] = i < AC_UNITS && (digitalRead(PIN_ALARM[i]) == LOW) == AC_ALARM_ACTIVE_LOW;
}
void setOutputs(bool buzzer, bool led) {
  digitalWrite(PIN_BUZZER, buzzer);
  digitalWrite(PIN_LED, led);
}
#endif

uint32_t seq = 0, bootId = 0;
int rpm[2] = {0, 0}, acState = 0, badSupply = 0, badReturn = 0;
bool turning[2] = {false, false};
float watts[2] = {0, 0}, milliamps[2] = {NAN, NAN}, supplyV = 0, supplyC = NAN, returnC = NAN;
bool inaOk[2] = {false, false};
DeviceAddress supplyRom, returnRom;
bool supplyFound = false, returnFound = false;
bool acOn[2] = {true, AC_UNITS == 2};               // which units the central node wants running
int supplyPwm = 100;                       // % speed of the running units (smart cooling)
bool mainsOk = true, sensorFault = false, buzzerCmd = false;
bool acAlarm[2] = {false, false};          // the unit itself reports a fault (it may still be blowing air)
uint32_t lastCmdMs = 0, staleCmds = 0;     // staleCmds: commands refused as old (> 30 s, or sent to an earlier connection)
uint32_t sessId = 0;                       // id of the current MQTT connection (clean session: the broker never queues for us)
// The racks as the central node sees them, for the LCD: a person standing here sees them without a phone or a laptop.
struct RackView { float inletC; char fault[17]; };
RackView rackView[2] = {{NAN, ""}, {NAN, ""}};
int rackCount = 0;                         // 0 until the central node has sent them
int stopped[2] = {0, 0};                   // seconds a unit has been commanded on but is not turning

// Each fan's +12 V goes through the relay's NC contact: relay off = fan ON.
// So a crashed or unpowered board leaves both ACs running (fail-safe).
// INA219 averaging: the library's default is ONE 532 us sample, but the heater runs on 1 kHz PWM, so a single sample
// catches a random part of one cycle. 128 samples (about 69 ms, ~69 PWM cycles) on both ADCs give the true average.
// Same 32 V range and /8 gain as the library's setCalibration_32V_2A(); only the averaging changes.
void inaAverage(uint8_t addr) {
  const uint16_t cfg = (uint16_t)INA219_CONFIG_BVOLTAGERANGE_32V | (uint16_t)INA219_CONFIG_GAIN_8_320MV |
                       (uint16_t)INA219_CONFIG_BADCRES_12BIT_128S_69MS | (uint16_t)INA219_CONFIG_SADCRES_12BIT_128S_69MS |
                       (uint16_t)INA219_CONFIG_MODE_SANDBVOLT_CONTINUOUS;   // = 0x3FFF
  Wire.beginTransmission(addr);
  Wire.write(INA219_REG_CONFIG);
  Wire.write(cfg >> 8);
  Wire.write(cfg & 0xFF);
  Wire.endTransmission();
}

// Start kick: a unit that switches on (standby joining, handover) starts from standstill, and a 3-wire fan in DC mode
// may not start at a low speed. So every unit that switches on runs at 100 % for KICK_MS, then at supplyPwm.
const uint32_t KICK_MS = 2000;
bool unitWasOn[2] = {false, false};
uint32_t kickUntil[2] = {0, 0};
void setUnit(int i, bool on) {
  if (on && !unitWasOn[i]) kickUntil[i] = millis() + KICK_MS;
  unitWasOn[i] = on;
  bool energise = !on;
  digitalWrite(PIN_RELAY[i], (energise != RELAY_ACTIVE_LOW) ? HIGH : LOW);
  int pct = (on && (int32_t)(kickUntil[i] - millis()) > 0) ? 100 : supplyPwm;
  pwmWrite(PIN_PWM[i], PWM_INVERTED ? 100 - pct : pct);
}

bool validDs(float t) { return t > -55 && t < 125 && t != 85.0f; }
void putNum(JsonDocument &d, const char *key, float v) { if (!isnan(v)) d[key] = v; }

void publish() {
  JsonDocument d;
  d["node"] = NODE_ID;
  d["boot"] = bootId;
  d["sess"] = sessId;
  d["seq"] = ++seq;
  time_t now = time(nullptr);
  if (now > 1700000000) d["ts"] = now;
  d["ac1_on"] = acOn[0] ? 1 : 0;  d["ac1_run"] = turning[0] ? 1 : 0;  putNum(d, "ac1_w", watts[0]);
  d["ac2_on"] = acOn[1] ? 1 : 0;  d["ac2_run"] = turning[1] ? 1 : 0;  putNum(d, "ac2_w", watts[1]);
  putNum(d, "ac1_ma", milliamps[0]);  putNum(d, "ac2_ma", milliamps[1]);
#if FAN_HAS_TACH
  d["ac1_rpm"] = rpm[0];  d["ac2_rpm"] = rpm[1];
  d["ac1_alarm"] = acAlarm[0] ? 1 : 0;  d["ac2_alarm"] = acAlarm[1] ? 1 : 0;
  d["supply_rpm"] = max(rpm[0], rpm[1]);       // the faster running unit
#endif
  putNum(d, "supply_w", watts[0] + watts[1]);          // total cooling power of the "AC" plant
  putNum(d, "supply_v", supplyV);
  d["supply_pwm"] = supplyPwm;
  putNum(d, "supply_c", supplyC);
  putNum(d, "return_c", returnC);
  if (!isnan(supplyC) && !isnan(returnC)) d["delta_c"] = returnC - supplyC;
  d["ac_state"] = acState;                      // 0 off, 1 running but not cooling, 2 cooling
  d["mains_ok"] = mainsOk ? 1 : 0;
  d["sensor_fault"] = sensorFault ? 1 : 0;
  d["rssi_dbm"] = WiFi.RSSI();
  d["stale_cmds"] = staleCmds;
  char msg[896];
  serializeJson(d, msg, sizeof(msg));
  Serial.println(msg);
  if (mqtt.connected()) mqtt.publish(TOPIC("telemetry"), msg);
}

void onMessage(char *topic, byte *payload, unsigned int len) {
  JsonDocument c;
  if (deserializeJson(c, payload, len)) return;
  time_t now = time(nullptr);                       // a stale command (> 30 s old) is ignored; the 60 s timeout still applies
  if (!c["sess"].is<uint32_t>() || c["sess"].as<uint32_t>() != sessId
      || (c["ts"].is<int64_t>() && now > 1700000000 && llabs((long long)now - c["ts"].as<int64_t>()) > 30)) {
    staleCmds++;
    return;
  }
  if (c["buzzer"].is<int>()) buzzerCmd = c["buzzer"].as<int>() == 1;
  if (!c["ac_on"].is<JsonArray>() || c["ac_on"].size() != 2 || !c["supply_pwm"].is<int>()) return;
  int a = c["ac_on"][0] | -1, b = c["ac_on"][1] | -1;
  if (a < 0 || a > 1 || b < 0 || b > 1 || (!a && (!b || AC_UNITS == 1))) return;
  acOn[0] = a == 1;
  acOn[1] = AC_UNITS == 2 && b == 1;
  supplyPwm = constrain(c["supply_pwm"].as<int>(), SUPPLY_MIN_PWM, 100);
  lastCmdMs = millis();
  if (c["racks"].is<JsonArray>()) {                 // [[inlet or null, fault text], ...]
    rackCount = 0;
    for (JsonArray rack : c["racks"].as<JsonArray>()) {
      if (rackCount == 2) break;
      rackView[rackCount].inletC = rack[0].is<float>() ? rack[0].as<float>() : NAN;
      snprintf(rackView[rackCount].fault, sizeof(rackView[0].fault), "%s", rack[1] | "");
      rackCount++;
    }
  }
}

void ensureConnected() {
  static uint32_t lastWifi = 0, lastMqtt = 0;
  if (WiFi.status() != WL_CONNECTED) {
    if (millis() - lastWifi > 10000) { lastWifi = millis(); WiFi.disconnect(); WiFi.begin(WIFI_SSID, WIFI_PASSWORD); }
    return;
  }
  if (mqtt.connected() || millis() - lastMqtt < 5000) return;
  lastMqtt = millis();
  if (mqtt.connect(NODE_ID, MQTT_USER, MQTT_PASS, TOPIC("status"), 1, true, "offline", true)) {   // last true = clean session
    mqtt.publish(TOPIC("status"), "online", true);
    sessId = nodeRandom();   // new id for every connection: commands addressed to an earlier one are refused
    mqtt.subscribe(TOPIC("cmd"), 1);
  }
}

#if HAVE_LCD
LiquidCrystal_I2C *lcd = nullptr;

void lcdBegin() {
  uint8_t addr = i2cPresent(LCD_ADDR) ? LCD_ADDR : (i2cPresent(0x3F) ? 0x3F : (i2cPresent(0x27) ? 0x27 : 0));
  if (!addr) { Serial.println("LCD not found on I2C (0x27/0x3F): running without display"); return; }
  static LiquidCrystal_I2C display(addr, 16, 2);
  lcd = &display;
  lcd->init();
  lcd->backlight();
  lcd->setCursor(0, 0); lcd->print("RackGuard COOL  ");
  lcd->setCursor(0, 1); lcd->print("Starting...     ");
  Serial.printf("LCD found at 0x%02X\n", addr);
}

void lcdLine(int row, const char *text) {          // always 16 characters, so no clear() and no flicker
  char buf[17];
  snprintf(buf, sizeof(buf), "%-16.16s", text);
  lcd->setCursor(0, row);
  lcd->print(buf);
}

const char *unitText(int i) {
  if (i >= AC_UNITS) return "---";
  if (acAlarm[i]) return "ALM";                     // the unit's own fault contact
  if (acOn[i] && stopped[i] >= 5) return "STP";     // commanded on, not turning
  if (!acOn[i]) return "STB";                       // standby (lead/lag)
  return turning[i] ? "RUN" : "...";      // spinning up
}

void rackLine(int row, int i) {                    // "Rack 1    24.6 C", or "Rack 1    --.- C" when unknown
  char t[8], line[24];
  if (isnan(rackView[i].inletC)) strcpy(t, "--.-"); else snprintf(t, sizeof(t), "%4.1f", rackView[i].inletC);
  snprintf(line, sizeof(line), "Rack %d    %s C", i + 1, t);
  lcdLine(row, line);
}

// Called once a second. Page 0 = cooling units, page 1 = both racks; each active fault gets its own page; pages change every 3 s.
void lcdUpdate() {
  if (!lcd) return;
  const char *faults[9][2];
  int n = 0;
  if (!mainsOk) { faults[n][0] = "MAINS FAILURE"; faults[n++][1] = "Heat load to 30%"; }
  for (int i = 0; i < AC_UNITS; i++) {
    if (acAlarm[i]) { faults[n][0] = i ? "AC2 FAULT ALARM" : "AC1 FAULT ALARM"; faults[n++][1] = "Service the unit"; }
    else if (acOn[i] && stopped[i] >= 5) { faults[n][0] = i ? "AC2 NOT TURNING" : "AC1 NOT TURNING"; faults[n++][1] = "Check fan, relay"; }
  }
  if (acState == 1) { faults[n][0] = "NOT COOLING"; faults[n++][1] = "Return-supply<3C"; }
  if (sensorFault) { faults[n][0] = "AIR SENSOR FAULT"; faults[n++][1] = "Check DS18B20"; }
  const bool racksKnown = rackCount > 0 && millis() - lastCmdMs <= CMD_TIMEOUT_MS;    // never show old rack readings
  if (racksKnown)
    for (int i = 0; i < rackCount; i++)
      if (rackView[i].fault[0]) { faults[n][0] = i ? "RACK 2" : "RACK 1"; faults[n++][1] = rackView[i].fault; }
  if (millis() - lastCmdMs > CMD_TIMEOUT_MS) { faults[n][0] = "NO CENTRAL CMD"; faults[n++][1] = "Failsafe: 100%"; }
  else if (!mqtt.connected()) { faults[n][0] = "MQTT OFFLINE"; faults[n++][1] = "Local control on"; }
  const int first = racksKnown ? 2 : 1;             // pages before the faults
  int page = (millis() / 3000) % (n + first);
  char a[24], b[24], s[8], r[8];
  if (page == 0) {
    if (AC_UNITS == 2) snprintf(a, sizeof(a), "AC1 %s  AC2 %s", unitText(0), unitText(1));
    else snprintf(a, sizeof(a), "AC1 %s  %s", unitText(0), mainsOk ? "MAINS OK" : "NO MAINS");
    if (isnan(supplyC)) strcpy(s, "--.-"); else snprintf(s, sizeof(s), "%4.1f", supplyC);
    if (isnan(returnC)) strcpy(r, "--.-"); else snprintf(r, sizeof(r), "%4.1f", returnC);
    snprintf(b, sizeof(b), "S%s R%s %3d%%", s, r, supplyPwm);
    lcdLine(0, a);
    lcdLine(1, b);
  } else if (page < first) {
    rackLine(0, 0);
    if (rackCount > 1) rackLine(1, 1); else lcdLine(1, "");
  } else {
    snprintf(a, sizeof(a), "!%s", faults[page - first][0]);
    lcdLine(0, a);
    lcdLine(1, faults[page - first][1]);
  }
}
#else
void lcdBegin() {}
void lcdUpdate() {}
#endif

void setup() {
#if defined(ESP8266)
  Serial.begin(115200, SERIAL_8N1, SERIAL_TX_ONLY);  // RX (GPIO3) drives relay 2
  analogWriteRange(255);
  analogWriteFreq(PWM_FREQ_HZ);
#else
  Serial.begin(115200);
#endif
  bootId = nodeRandom();
  for (int i = 0; i < 2; i++) {
    pinMode(PIN_RELAY[i], OUTPUT);
    pinMode(PIN_TACH[i], INPUT);                     // external 10 kOhm pull-ups to 3V3
#if !defined(ESP8266)
    ledcAttach(PIN_PWM[i], PWM_FREQ_HZ, 8);
#else
    pinMode(PIN_PWM[i], OUTPUT);
#endif
    setUnit(i, true);                                // both units on at full speed until told otherwise
  }
#if FAN_HAS_TACH
  attachInterrupt(digitalPinToInterrupt(PIN_TACH[0]), onTach1, FALLING);
  attachInterrupt(digitalPinToInterrupt(PIN_TACH[1]), onTach2, FALLING);
#endif
  Wire.begin(PIN_SDA, PIN_SCL);
  ioBegin();
  inaOk[0] = ina1.begin();
  inaOk[1] = AC_UNITS == 2 && ina2.begin();
  if (inaOk[0]) inaAverage(0x40);
  if (inaOk[1]) inaAverage(0x41);
#if defined(ESP8266)
  if (AC_UNITS == 2 && !inaOk[1]) {                  // not at 0x41: look for it on D3
    i2cPort2(true);
    inaOk[1] = ina2UsesD3 = ina2onD3.begin();
    if (ina2UsesD3) { inaAverage(0x40); Serial.println("INA219 AC 2 found on D3"); }
    i2cPort2(false);
  }
#endif
  if (!inaOk[0]) Serial.println("INA219 AC 1 missing");
  if (AC_UNITS == 2 && !inaOk[1]) Serial.println("INA219 AC 2 missing");
  lcdBegin();
  ds18.begin();
  supplyFound = ds18.getAddress(supplyRom, DS_SUPPLY_IDX);
  returnFound = ds18.getAddress(returnRom, DS_RETURN_IDX);
  Serial.printf("DS18B20 sensors found: %d (expected 2)\n", ds18.getDeviceCount());
  ds18.setWaitForConversion(false);
  ds18.requestTemperatures();
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTime(0, 0, "pool.ntp.org");
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(1024);
  mqtt.setKeepAlive(15);
  mqtt.setSocketTimeout(3);
  mqtt.setCallback(onMessage);
#if defined(ESP8266)
  ESP.wdtEnable(8000);                               // a hung loop restarts the board; the relays stay off = both ACs on
#else
  esp_task_wdt_config_t wdt = {.timeout_ms = 10000, .idle_core_mask = 0, .trigger_panic = true};
  if (esp_task_wdt_reconfigure(&wdt) == ESP_ERR_INVALID_STATE) esp_task_wdt_init(&wdt);                    // a hung loop restarts the board; the relays stay off = both ACs on
  esp_task_wdt_add(NULL);
#endif
}

void loop() {
  static uint32_t lastRead = 0, lastPub = 0;
  static int lastFlags = -1;
#if defined(ESP8266)
  ESP.wdtFeed();
#else
  esp_task_wdt_reset();
#endif
  ensureConnected();
  mqtt.loop();
  if (millis() - lastRead >= 1000) {
    uint32_t now = millis(), elapsed = now - lastRead;
    lastRead = now;
    uint32_t p0, p1;
    takePulses(p0, p1);
    rpm[0] = p0 * 30000UL / elapsed;
    rpm[1] = AC_UNITS == 2 ? p1 * 30000UL / elapsed : 0;
    watts[0] = inaOk[0] ? ina1.getPower_mW() / 1000.0f : NAN;
    milliamps[0] = inaOk[0] ? ina1.getCurrent_mA() : NAN;
#if defined(ESP8266)
    if (ina2UsesD3) {
      i2cPort2(true);
      watts[1] = ina2onD3.getPower_mW() / 1000.0f;
      milliamps[1] = ina2onD3.getCurrent_mA();
      i2cPort2(false);
    } else
#endif
    {
      watts[1] = AC_UNITS == 1 ? 0.0f : (inaOk[1] ? ina2.getPower_mW() / 1000.0f : NAN);
      milliamps[1] = AC_UNITS == 2 && inaOk[1] ? ina2.getCurrent_mA() : NAN;
    }
    for (int i = 0; i < 2; i++)                        // no INA219 reading = not proven to turn
      turning[i] = i < AC_UNITS && (FAN_HAS_TACH ? rpm[i] >= AC_ON_RPM : milliamps[i] >= FAN_RUN_MA);
    supplyV = inaOk[0] ? ina1.getBusVoltage_V() : NAN;
    float s = supplyFound ? ds18.getTempC(supplyRom) : NAN;
    float r = returnFound ? ds18.getTempC(returnRom) : NAN;
    supplyC = validDs(s) ? s : NAN;
    returnC = validDs(r) ? r : NAN;
    badSupply = validDs(s) ? 0 : badSupply + 1;
    badReturn = validDs(r) ? 0 : badReturn + 1;
    ds18.requestTemperatures();
    sensorFault = badSupply >= 3 || badReturn >= 3;
    readInputs(mainsOk, acAlarm);                      // a broken wire or missing expander reads as "mains lost"

    if (sensorFault || millis() - lastCmdMs > CMD_TIMEOUT_MS) {        // no word from the central node: everything on, full speed
      acOn[0] = true;
      acOn[1] = AC_UNITS == 2;
      supplyPwm = 100;
    }
    for (int i = 0; i < AC_UNITS; i++) {
      setUnit(i, acOn[i]);
      stopped[i] = (acOn[i] && !turning[i]) ? stopped[i] + 1 : 0;
    }

    bool running = turning[0] || turning[1];
    bool cooling = !isnan(supplyC) && !isnan(returnC) && returnC - supplyC >= AC_DELTA_C;
    acState = !running ? 0 : (cooling ? 2 : 1);       // the rules service confirms "not cooling" over 120 s

    bool alarm = !mainsOk || buzzerCmd || acAlarm[0] || acAlarm[1];
    setOutputs(alarm && (millis() / 500) % 2, alarm || acState != 2 || sensorFault || !mqtt.connected());

    int flags = acState | (mainsOk << 2) | (turning[0] << 3) | (turning[1] << 4)
              | (acOn[0] << 5) | (acOn[1] << 6) | (acAlarm[0] << 7) | (acAlarm[1] << 8) | (sensorFault << 9);
    if (flags != lastFlags) {                            // AC, unit and mains changes go out at once
      lastFlags = flags;
      publish();
      lastPub = millis();
    }
    lcdUpdate();
  }
  if (millis() - lastPub >= PUBLISH_MS) { lastPub = millis(); publish(); }
}
