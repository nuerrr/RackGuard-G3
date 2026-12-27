const int FRONT = 18, REAR = 33, BUZZ = 19, LED = 25;
void setup() {
  Serial.begin(115200);
  pinMode(FRONT, INPUT_PULLUP); pinMode(REAR, INPUT_PULLUP);
  pinMode(BUZZ, OUTPUT); pinMode(LED, OUTPUT);
}
void loop() {
  bool f = digitalRead(FRONT) == HIGH, r = digitalRead(REAR) == HIGH;   // magnet away = open
  digitalWrite(BUZZ, f || r); digitalWrite(LED, f || r);
  Serial.printf("front %s, rear %s\n", f ? "OPEN" : "closed", r ? "OPEN" : "closed");
  delay(500);
}
