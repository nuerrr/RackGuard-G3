#include <OneWire.h>
#include <DallasTemperature.h>

const int HEATER = 23, TACH = 34, TEMPERATURE = 4;
const int PLATE_INDEX = 1;  // Confirm the plate probe index using t1_4 first.
const uint32_t PULSE_TEST_MS = 5000;
OneWire wire(TEMPERATURE);
DallasTemperature probes(&wire);
DeviceAddress plate;
portMUX_TYPE tachLock = portMUX_INITIALIZER_UNLOCKED;
volatile uint32_t pulses = 0;
bool ready = false;
uint32_t lastSample = 0, heatStarted = 0;
String line;

void IRAM_ATTR countPulse() {
  portENTER_CRITICAL_ISR(&tachLock);
  ++pulses;
  portEXIT_CRITICAL_ISR(&tachLock);
}

void setup() {
  Serial.begin(115200);
  pinMode(HEATER, OUTPUT);
  digitalWrite(HEATER, LOW);
  bool pwmOk = ledcAttach(HEATER, 1000, 8);
  if (pwmOk) ledcWrite(HEATER, 0);
  pinMode(TACH, INPUT);
  attachInterrupt(digitalPinToInterrupt(TACH), countPulse, FALLING);
  probes.begin();
  ready = pwmOk && probes.getAddress(plate, PLATE_INDEX);
  probes.setResolution(9);
  probes.setWaitForConversion(false);
  probes.requestTemperatures();
  Serial.println(ready ? "Heater off. With a supervisor and all protections verified, type test for 25% / 5 s."
                       : "Heater disabled: PWM or plate sensor unavailable.");
}

void loop() {
  const uint32_t now = millis();
  if (now - lastSample < 500) return;
  const uint32_t elapsed = now - lastSample;
  lastSample = now;
  portENTER_CRITICAL(&tachLock);
  uint32_t count = pulses;
  pulses = 0;
  portEXIT_CRITICAL(&tachLock);
  const float temp = ready ? probes.getTempC(plate) : NAN;
  probes.requestTemperatures();
  const bool safe = ready && temp > 0 && temp < 55 && count * 30000UL / elapsed >= 300;
  bool test = false;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      line.trim();
      test = line == "test";
      if (line == "off") heatStarted = 0;
      line = "";
    } else if (line.length() < 32) {
      line += c;
    }
  }
  if (!safe || (heatStarted && now - heatStarted >= PULSE_TEST_MS)) heatStarted = 0;
  else if (test && !heatStarted) heatStarted = now;
  if (ready) ledcWrite(HEATER, heatStarted ? 64 : 0);
}
