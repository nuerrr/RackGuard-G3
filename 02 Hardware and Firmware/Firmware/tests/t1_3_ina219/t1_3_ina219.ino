#include <Wire.h>
#include <Adafruit_INA219.h>
Adafruit_INA219 inaHeater(0x40), inaFan(0x41);
void setup() {
  Serial.begin(115200);
  Wire.begin(21, 22);
  if (!inaHeater.begin()) Serial.println("INA219 A (0x40) not found");
  if (!inaFan.begin()) Serial.println("INA219 B (0x41) not found - is A0 bridged?");
}
void loop() {
  Serial.printf("heater %.2f V %.0f mA %.2f W | fans %.2f V %.0f mA %.2f W\n",
                inaHeater.getBusVoltage_V(), inaHeater.getCurrent_mA(), inaHeater.getPower_mW() / 1000.0,
                inaFan.getBusVoltage_V(), inaFan.getCurrent_mA(), inaFan.getPower_mW() / 1000.0);
  delay(1000);
}
