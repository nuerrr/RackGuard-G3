const int PWM = 32, TACH = 34;
volatile uint32_t pulses = 0;
void IRAM_ATTR onTach() { pulses++; }
void setFan(int pct) { ledcWrite(PWM, (100 - pct) * 255 / 100); }   // the NPN stage inverts
void setup() {
  Serial.begin(115200);
  ledcAttach(PWM, 25000, 8);              // 25 kHz, 8-bit (0-255)
  pinMode(TACH, INPUT);
  attachInterrupt(digitalPinToInterrupt(TACH), onTach, FALLING);
}
void loop() {
  for (int duty : {30, 60, 100}) {
    setFan(duty);
    pulses = 0;
    delay(3000);
    Serial.printf("duty %d %% -> %lu RPM\n", duty, pulses * 10);  // 2 pulses/turn over 3 s
  }
}
