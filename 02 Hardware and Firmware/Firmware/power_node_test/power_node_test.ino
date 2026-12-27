// RackGuard cooling node - BENCH TEST sketch (ESP8266 NodeMCU), low voltage only.
// Use it while building the node, before uploading power_node.ino. Same pins as power_node.ino.
// Serial Monitor: 115200 baud, line ending "Newline". Type a command and press Enter:
//   0..100  set the speed of both AC fans in % (100 = pin LOW = full speed, through the inverting 2N2222)
//   a       toggle relay 1 coil (D0). Coil ON = NC contact opens = AC 1 fan stops
//   b       toggle relay 2 coil (RX pin). After this, the Serial Monitor can no longer send commands: press RESET
//   h / l   relay modules trigger on HIGH / on LOW (default l, like most modules)
//   i       scan the I2C bus (LCD 0x27/0x3F, PCF8574 0x20/0x38, INA219 0x40/0x41)
//   t       read the DS18B20 probes by index (index 0 and 1 are what DS_SUPPLY_IDX / DS_RETURN_IDX refer to)
// Every second it prints the speed command and both fans' RPM (2 tach pulses per turn).
#include <Wire.h>
#include <OneWire.h>
#include <DallasTemperature.h>

const int PIN_SDA = 4 /*D2*/, PIN_SCL = 5 /*D1*/, PIN_DS18B20 = 2 /*D4*/;
const int PIN_TACH[2] = {14 /*D5*/, 12 /*D6*/}, PIN_PWM[2] = {13 /*D7*/, 15 /*D8*/}, PIN_RELAY[2] = {16 /*D0*/, 3 /*RX*/};

volatile uint32_t pulses[2] = {0, 0};
void IRAM_ATTR onTach1() { pulses[0]++; }
void IRAM_ATTR onTach2() { pulses[1]++; }

OneWire oneWire(PIN_DS18B20);
DallasTemperature ds18(&oneWire);
int speedPct = 100;
bool coil[2] = {false, false}, activeLow = true, relay2Used = false;
String line;

void applySpeed() {
  for (int i = 0; i < 2; i++) analogWrite(PIN_PWM[i], map(100 - speedPct, 0, 100, 0, 255));
}

void applyRelay(int i) {
  if (i == 1 && !relay2Used) return;
  digitalWrite(PIN_RELAY[i], (coil[i] != activeLow) ? HIGH : LOW);
}

void scanI2c() {
  Serial.print("I2C devices:");
  int n = 0;
  for (uint8_t a = 1; a < 127; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) { Serial.printf(" 0x%02X", a); n++; }
  }
  Serial.println(n ? "" : " none");
}

void readProbes() {
  ds18.requestTemperatures();
  int n = ds18.getDeviceCount();
  Serial.printf("DS18B20 found: %d\n", n);
  for (int i = 0; i < n; i++) Serial.printf("  index %d: %.2f C\n", i, ds18.getTempCByIndex(i));
}

void command(String c) {
  c.trim();
  if (!c.length()) return;
  if (isDigit(c[0])) { speedPct = constrain(c.toInt(), 0, 100); applySpeed(); Serial.printf("speed -> %d %%\n", speedPct); }
  else if (c == "a") { coil[0] = !coil[0]; applyRelay(0); Serial.printf("relay 1 coil %s\n", coil[0] ? "ON (NC open, AC 1 off)" : "OFF (NC closed, AC 1 on)"); }
  else if (c == "b") {
    Serial.println("relay 2 on RX: serial input stops now. Watch relay 2 click every 3 s; press RESET to finish.");
    Serial.flush();
    Serial.end();
    Serial.begin(115200, SERIAL_8N1, SERIAL_TX_ONLY);
    pinMode(PIN_RELAY[1], OUTPUT);
    relay2Used = true;
  }
  else if (c == "h") { activeLow = false; applyRelay(0); applyRelay(1); Serial.println("relays: trigger on HIGH"); }
  else if (c == "l") { activeLow = true; applyRelay(0); applyRelay(1); Serial.println("relays: trigger on LOW"); }
  else if (c == "i") scanI2c();
  else if (c == "t") readProbes();
  else Serial.println("commands: 0..100, a, b, h, l, i, t");
}

void setup() {
  Serial.begin(115200);
  analogWriteRange(255);
  analogWriteFreq(25000);
  for (int i = 0; i < 2; i++) {
    pinMode(PIN_PWM[i], OUTPUT);
    pinMode(PIN_TACH[i], INPUT);                   // external 10 kOhm pull-ups to 3.3 V
  }
  pinMode(PIN_RELAY[0], OUTPUT);
  applyRelay(0);
  applySpeed();
  attachInterrupt(digitalPinToInterrupt(PIN_TACH[0]), onTach1, FALLING);
  attachInterrupt(digitalPinToInterrupt(PIN_TACH[1]), onTach2, FALLING);
  Wire.begin(PIN_SDA, PIN_SCL);
  ds18.begin();
  delay(300);
  Serial.println("\nRackGuard cooling node bench test. Commands: 0..100, a, b, h, l, i, t");
  scanI2c();
  readProbes();
}

void loop() {
  static uint32_t last = 0, lastToggle = 0;
  while (!relay2Used && Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n' || ch == '\r') { command(line); line = ""; }
    else line += ch;
  }
  if (relay2Used && millis() - lastToggle >= 3000) {   // relay 2 test: click every 3 s
    lastToggle = millis();
    coil[1] = !coil[1];
    applyRelay(1);
    Serial.printf("relay 2 coil %s\n", coil[1] ? "ON" : "OFF");
  }
  if (millis() - last >= 1000) {
    last = millis();
    noInterrupts();
    uint32_t p0 = pulses[0], p1 = pulses[1];
    pulses[0] = 0; pulses[1] = 0;
    interrupts();
    Serial.printf("speed %3d %% | AC1 %5lu rpm | AC2 %5lu rpm\n", speedPct, (unsigned long)(p0 * 30), (unsigned long)(p1 * 30));
  }
}
