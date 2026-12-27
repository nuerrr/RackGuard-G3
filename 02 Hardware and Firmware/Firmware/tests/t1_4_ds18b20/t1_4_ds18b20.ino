#include <OneWire.h>
#include <DallasTemperature.h>
OneWire bus(4);
DallasTemperature ds(&bus);
void setup() {
  Serial.begin(115200);
  ds.begin();
  Serial.printf("%d sensors found (expected 2)\n", ds.getDeviceCount());
}
void loop() {
  ds.requestTemperatures();
  Serial.printf("index 0 = %.2f C   index 1 = %.2f C\n", ds.getTempCByIndex(0), ds.getTempCByIndex(1));
  delay(1000);
}
