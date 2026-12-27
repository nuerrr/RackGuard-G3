#include <ESP_I2S.h>
I2SClass i2s;
void setup() {
  Serial.begin(115200);
  i2s.setPins(27, 13, -1, 14);   // BCLK, WS, DOUT (unused), DIN
  if (!i2s.begin(I2S_MODE_STD, 16000, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT))
    Serial.println("I2S init failed");
}
void loop() {
  static int32_t buf[512];
  size_t n = i2s.readBytes((char *)buf, sizeof(buf)) / 4;
  if (n == 0) return;
  double mean = 0, sq = 0;
  for (size_t i = 0; i < n; i++) mean += buf[i] >> 8;
  mean /= n;
  for (size_t i = 0; i < n; i++) { double x = (buf[i] >> 8) - mean; sq += x * x; }
  Serial.printf("sound level %.1f dB\n", 20 * log10(sqrt(sq / n) + 1));
  delay(200);
}
