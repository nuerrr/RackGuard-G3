// RackGuard cooling node - BENCH TEST sketch (ESP8266 NodeMCU), low voltage only.
// Use it while building the node, before uploading power_node.ino. Same pins as power_node.ino.
// Serial Monitor: 115200 baud, line ending "Newline". Type a command and press Enter:
//   0..100  set the speed of both AC fans in % (100 = pin LOW = full speed, through the inverting 2N2222)
//   a       toggle relay 1 coil (D0). Coil ON = NC contact opens = AC 1 fan stops
//   b       toggle relay 2 coil (RX pin). After this, the Serial Monitor can no longer send commands: press RESET
//   h / l   relay modules trigger on HIGH / on LOW (default l, like most modules)
//   i       scan the I2C bus (LCD 0x27/0x3F, PCF8574 0x20/0x38, INA219 0x40/0x41), then D3 (AC 2 INA219 without solder on A0)
//   p       panel test: two beeps and two LED blinks, then text on the LCD (this also runs by itself after RESET)
//   t       read the DS18B20 probes by index (index 0 and 1 are what DS_SUPPLY_IDX / DS_RETURN_IDX refer to)
// Every second it prints the speed command, both fans' RPM (2 tach pulses per turn) and the three switches.
// It also prints the supply voltage and the current of each fan (INA219).
// The LED stays on while an AC fault switch is closed.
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
uint8_t pcfAddr = 0, pcfOut = 0xFF, lcdAddr = 0;    // PCF8574: P0/P1 AC fault, P2 mains (to GND), P3 LED, P4 buzzer (pin LOW = on)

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
  Wire.begin(PIN_SDA, 0 /*D3*/);                   // second INA219: shared SDA, its own SCL on D3
  Wire.beginTransmission(0x40);
  Serial.println(Wire.endTransmission() == 0 ? "INA219 on D3: OK" : "INA219 on D3: not found");
  Wire.begin(PIN_SDA, PIN_SCL);
}

bool present(uint8_t a) { Wire.beginTransmission(a); return Wire.endTransmission() == 0; }

void pcfSet(uint8_t mask, bool on) {               // LED or buzzer: LOW = on; the switch pins always stay HIGH (inputs)
  if (!pcfAddr) return;
  pcfOut = on ? (pcfOut & ~mask) : (pcfOut | mask);
  Wire.beginTransmission(pcfAddr); Wire.write(pcfOut); Wire.endTransmission();
}

void lcdNibble(uint8_t v) {                         // backpack: P0 RS, P2 EN, P3 backlight, P4-P7 data
  for (uint8_t en : {0x04, 0x00}) { Wire.beginTransmission(lcdAddr); Wire.write(v | 0x08 | en); Wire.endTransmission(); delayMicroseconds(50); }
}
void lcdByte(uint8_t b, uint8_t rs) { lcdNibble((b & 0xF0) | rs); lcdNibble((uint8_t)(b << 4) | rs); if (!rs) delay(2); }
void lcdText(uint8_t row, const char *t) { lcdByte(row ? 0xC0 : 0x80, 0); for (int i = 0; i < 16; i++) lcdByte(*t ? *t++ : ' ', 1); }

void panelTest() {
  pcfAddr = present(0x20) ? 0x20 : (present(0x38) ? 0x38 : 0);
  lcdAddr = present(0x27) ? 0x27 : (present(0x3F) ? 0x3F : 0);
  Serial.printf("PCF8574: %s | LCD: %s\n", pcfAddr ? "OK" : "NOT FOUND", lcdAddr ? "OK" : "NOT FOUND");
  if (lcdAddr) {
    delay(50);
    for (uint8_t n : {0x30, 0x30, 0x30, 0x20}) { lcdNibble(n); delay(5); }
    for (uint8_t c : {0x28, 0x0C, 0x06, 0x01}) lcdByte(c, 0);
    lcdText(0, "RackGuard"); lcdText(1, "LCD works");
  }
  for (int i = 0; i < 2; i++) { pcfSet(0x18, true); delay(200); pcfSet(0x18, false); delay(200); }
}

int16_t inaReg(uint8_t reg, bool &ok) {
  Wire.beginTransmission(0x40); Wire.write(reg);
  ok = Wire.endTransmission() == 0 && Wire.requestFrom((uint8_t)0x40, (uint8_t)2) == 2;
  if (!ok) return 0;
  uint8_t hi = Wire.read();
  return (int16_t)((hi << 8) | Wire.read());
}

void readFanPower() {                              // supply volts and fan current from the two INA219 (0.1 ohm shunt)
  for (int i = 0; i < 2; i++) {
    if (i == 1) Wire.begin(PIN_SDA, 0 /*D3*/);     // AC 2: its own SCL on D3
    bool ok1, ok2;
    int16_t shunt = inaReg(0x01, ok1), bus = inaReg(0x02, ok2);
    if (ok1 && ok2) Serial.printf("AC%d: %.2f V  %.1f mA%s", i + 1, ((uint16_t)bus >> 3) * 0.004, shunt * 0.1, i ? "\n" : " | ");
    else Serial.printf("AC%d: no INA219%s", i + 1, i ? "\n" : " | ");
  }
  Wire.begin(PIN_SDA, PIN_SCL);
}

void readSwitches() {
  if (!pcfAddr || Wire.requestFrom(pcfAddr, (uint8_t)1) != 1) return;
  uint8_t v = Wire.read();
  Serial.printf("switches: AC1 fault %s | AC2 fault %s | mains %s\n", v & 1 ? "open" : "CLOSED", v & 2 ? "open" : "CLOSED", v & 4 ? "open" : "CLOSED");
  pcfSet(0x08, (v & 3) != 3);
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
  else if (c == "p") panelTest();
  else Serial.println("commands: 0..100, a, b, h, l, i, p, t");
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
  Serial.println("\nRackGuard cooling node bench test. Commands: 0..100, a, b, h, l, i, p, t");
  scanI2c();
  readProbes();
  panelTest();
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
    readFanPower();
    readSwitches();
  }
}
