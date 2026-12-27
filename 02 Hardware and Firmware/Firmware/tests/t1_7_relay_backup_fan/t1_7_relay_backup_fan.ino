const int RELAY = 26, TACH = 35;
volatile uint32_t pulses = 0;
void IRAM_ATTR onTach() { pulses++; }
void setup() {
  Serial.begin(115200);
  pinMode(RELAY, OUTPUT);
  pinMode(TACH, INPUT);
  attachInterrupt(digitalPinToInterrupt(TACH), onTach, FALLING);
}
void loop() {
  digitalWrite(RELAY, LOW);  pulses = 0; delay(3000); Serial.printf("IN=LOW  -> %lu RPM\n", pulses * 10);
  digitalWrite(RELAY, HIGH); pulses = 0; delay(3000); Serial.printf("IN=HIGH -> %lu RPM\n", pulses * 10);
}
