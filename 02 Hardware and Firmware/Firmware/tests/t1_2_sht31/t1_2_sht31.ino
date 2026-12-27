#include <Wire.h>
#include <Adafruit_SHT31.h>
Adafruit_SHT31 sht;
void setup() {
  Serial.begin(115200);
  Wire.begin(21, 22);
  if (!sht.begin(0x44)) Serial.println("SHT31 not found - check wiring");
}
void loop() {
  Serial.printf("T = %.2f C   RH = %.1f %%\n", sht.readTemperature(), sht.readHumidity());
  delay(1000);
}
