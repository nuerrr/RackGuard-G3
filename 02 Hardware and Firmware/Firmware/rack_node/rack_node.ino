// Rack node - ESP32, Arduino-ESP32 core 3.x
#include <WiFi.h>
#include <atomic>
#include <time.h>
#include <Preferences.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <Adafruit_SHT31.h>
#include <Adafruit_INA219.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <ESP_I2S.h>
#include <esp_task_wdt.h>
#include "config.h"

// Parts that a rack may not have. Without them the rack still monitors, protects and reports.
// SAFETY: without the heater-plate probe or the heater meter this firmware never switches the heater on.
#ifndef HAS_LOAD_PROBE
#define HAS_LOAD_PROBE 1         // 0 = no DS18B20 on the heater plate
#endif
#ifndef HAS_HEATER_METER
#define HAS_HEATER_METER 1       // 0 = only one INA219, in the fan branch (set INA_FAN_ADDR to its address)
#endif
#define HEATER_ALLOWED (HAS_LOAD_PROBE && HAS_HEATER_METER)

// Fans whose yellow wire gives no speed pulses (our SANLY SF5010SM): "turning" is judged from the current of the
// fan branch (INA219 at INA_FAN_ADDR, which carries the main AND the backup fan), and no RPM is reported.
// An unplugged or unpowered fan is detected. A jammed fan can still draw current: hold the blade once and watch
// fan_ma before trusting it for that case. The heater temperature limits work with or without this.
#ifndef FAN_HAS_TACH
#define FAN_HAS_TACH 0           // 1 = the MAIN fan has a real speed wire (RPM is then measured and used)
#endif
#ifndef BACKUP_HAS_TACH
#define BACKUP_HAS_TACH 0        // 1 = the BACKUP fan has a real speed wire
#endif
#if BACKUP_HAS_TACH && !FAN_HAS_TACH
#error "Put the fan with the speed wire in the MAIN position, not the backup position"
#endif
#ifndef FAN_RUN_MA
#define FAN_RUN_MA 6.0f          // fan branch above this = at least one fan turning (about 3 mA with the fan stopped)
#endif
#if FAN_MIN_DUTY < 50
#undef FAN_MIN_DUTY
#define FAN_MIN_DUTY 50          // 3-wire fans on the transistor stage: seen turning at 50 %, lower speeds are not proven
#endif
#ifndef FAN_FULL_MA
#define FAN_FULL_MA 70.0f        // one fan at 100 %: measured again at every start, this is only the fallback
#endif

// Judges the main and the backup fan from the current of the branch they share (used when a fan has no speed wire).
//   no fan current          -> nothing turns
//   current of one fan      -> one fan turns: which one follows from what happened before
//   current of two fans     -> both turn (only possible to tell while the main fan is at 100 %)
// Plain C++ so it can be tested on a computer.
struct FanJudge {
  enum Verdict { NO, YES, HOLD };           // HOLD = not possible to say yet, keep the previous result
  float runMa, fullMa;
  Verdict mainLow = HOLD, bkLow = HOLD;
  bool mainRuns = false, backupRuns = false, bothSeen = false, measuring = true;
  int startTicks = 0, n = 0;
  float sum = 0;

  FanJudge(float run, float full) : runMa(run), fullMa(full) {}

  // For a main fan with a speed wire and a backup fan without one. The RPM judges the main fan.
  // Main stopped: any current left in the branch belongs to the backup, so it can be judged.
  // Main turning: the backup counts as running only when its extra current is seen. If it is not seen, it is
  // reported as "not running" but not as failed, because the difference is small beside a big main fan.
  void stepBackup(float ma, bool backupOn, bool backupSettled, bool mainTurns) {
    const bool none = !(ma >= runMa);
    learn(ma, backupOn, none);
    bkLow = HOLD;
    if (!backupOn) { backupRuns = false; return; }
    if (!backupSettled) return;
    if (mainTurns) { backupRuns = ma >= fullMa + 25; if (backupRuns) bkLow = NO; }
    else { backupRuns = !none; bkLow = none ? YES : NO; }
  }

  void learn(float ma, bool backupOn, bool none) {   // first 7 s after a start, main fan at 100 %, seconds 4 to 7 count
    if (!measuring) return;
    startTicks++;
    if (backupOn) measuring = false;
    else if (startTicks > 3 && !none) { sum += ma; n++; }
    if (startTicks >= 7) measuring = false;
    if (!measuring && n >= 3 && sum / n > 3 * runMa) fullMa = sum / n;
  }

  // For two fans without speed wires, of the same type. Called once a second. mainSettled / backupSettled: the fan has had its spin-up time.
  void step(float ma, bool backupOn, bool mainSettled, bool backupSettled, bool fullSpeed, bool mainFailed) {
    const bool none = !(ma >= runMa);       // also true when the INA219 does not answer: not proven to turn
    learn(ma, backupOn, none);
    if (!backupOn) {
      bothSeen = false;
      backupRuns = false;
      bkLow = HOLD;
      mainRuns = !none;
      mainLow = mainSettled ? (none ? YES : NO) : (none ? HOLD : NO);
      return;
    }
    if (!backupSettled) { mainLow = bkLow = HOLD; return; }
    if (none) { mainLow = bkLow = YES; mainRuns = backupRuns = false; return; }
    if (ma >= 1.5f * fullMa) { mainLow = bkLow = NO; mainRuns = backupRuns = bothSeen = true; return; }
    if (mainFailed || bothSeen) {           // the main fan is the one that stopped: the backup carries on
      mainLow = YES; bkLow = NO; mainRuns = false; backupRuns = true;
    } else if (fullSpeed) {                 // the backup was switched on but its current never appeared
      mainLow = NO; bkLow = YES; mainRuns = true; backupRuns = false;
    } else mainLow = bkLow = HOLD;          // backup asked for by hand while the main fan is slow: cannot tell
  }
};

// ---------- pins (one pin map for the Build Guide, the Scope doc diagram and the G3 plan) ----------
const int PIN_SDA = 21, PIN_SCL = 22, PIN_DS18B20 = 4;
const int PIN_FAN_PWM = 32, PIN_FAN_TACH = 34;
const int PIN_BK_RELAY = 26, PIN_BK_TACH = 35;
const int PIN_HEATER = 23;
const int PIN_MIC_SCK = 27, PIN_MIC_WS = 13, PIN_MIC_SD = 14;
const int PIN_DOOR_FRONT = 18, PIN_DOOR_REAR = 33;
const int PIN_BUZZER = 19, PIN_LED = 25;

Adafruit_SHT31 sht31;
Adafruit_INA219 inaHeater(INA_HEATER_ADDR), inaFan(INA_FAN_ADDR);
OneWire oneWire(PIN_DS18B20);
DallasTemperature ds18(&oneWire);
I2SClass i2s;
Preferences prefs;
WiFiClient net;
PubSubClient mqtt(net);

enum State { NORMAL = 0, FAILOVER = 1, DEGRADED = 2, RECOVERY = 3 };
const char *STATE_NAME[] = {"NORMAL", "FAILOVER", "DEGRADED", "RECOVERY"};

// ---------- tachometers ----------
volatile uint32_t fanPulses = 0, bkPulses = 0;
portMUX_TYPE tachLock = portMUX_INITIALIZER_UNLOCKED;
void IRAM_ATTR onFanTach() {
  portENTER_CRITICAL_ISR(&tachLock);
  fanPulses++;
  portEXIT_CRITICAL_ISR(&tachLock);
}
void IRAM_ATTR onBkTach() {
  portENTER_CRITICAL_ISR(&tachLock);
  bkPulses++;
  portEXIT_CRITICAL_ISR(&tachLock);
}

// The MQTT loop and control task share only atomic flags and measurements.
std::atomic<float> inletC{NAN}, hum{NAN}, exhaustC{NAN}, loadC{NAN};
std::atomic<float> busV{NAN}, heaterW{NAN}, fanW{NAN}, fanMa{NAN}, soundDb{NAN}, soundDev{NAN};
std::atomic<float> toneHz{NAN}, toneExpHz{NAN}, hfDb{NAN}, hfDev{NAN};
std::atomic<float> bandDb[8];
std::atomic<int> soundCause{0}, fanRpm{0}, bkRpm{0}, fanDuty{100}, heaterDuty{0}, state{NORMAL};
std::atomic<bool> fanTurning{false}, bkTurning{false};
std::atomic<bool> backupOn{false}, fanFailed{false}, backupFailed{false};
std::atomic<bool> sensorFault{true}, soundAbnormal{false}, learning{false}, heaterArmed{false};
bool micOk = false, shtOk = false, inaHeaterOk = false, inaFanOk = false, heaterOutputOk = false;
DeviceAddress exhaustRom, loadRom;
bool exhaustFound = false, loadFound = false;

bool doorFront = false, doorRear = false, doorChanged = false;
std::atomic<bool> netOk{false};
std::atomic<int> fanRequest{0};       // 0 = automatic, otherwise fixed duty
std::atomic<bool> workload{false}, backupForced{false}, mainsLimited{false};
std::atomic<bool> buzzerCmd{false}, learnReq{false}, armRequest{false}, disarmRequest{false};
struct HeatRequest { int duty; uint32_t at; uint32_t id; };
portMUX_TYPE heatLock = portMUX_INITIALIZER_UNLOCKED;
HeatRequest heatRequest{0, 0, 0};
std::atomic<uint32_t> appliedSeq{0};
uint32_t cmdAt = 0;
uint32_t staleCmds = 0;               // commands refused as old: > 30 s, or sent to an earlier connection (reported)
uint32_t sessId = 0;                  // id of the current MQTT connection (clean session, so the broker never queues for us)

// ---------- sound baseline: learned level and high-frequency energy at four fan duties ----------
const int SND_DUTY[4] = {FAN_MIN_DUTY, FAN_MIN_DUTY + (100 - FAN_MIN_DUTY) / 3, FAN_MIN_DUTY + 2 * (100 - FAN_MIN_DUTY) / 3, 100};
float sndBase[4] = {NAN, NAN, NAN, NAN};
float hfBase[4] = {NAN, NAN, NAN, NAN};

// ---------- FFT: 1024 samples at 16 kHz = 64 ms window, 15.6 Hz per bin ----------
const int NFFT = 1024;
const float FS = 16000.0f;
const float BAND_EDGE[9] = {44, 88, 177, 355, 710, 1420, 2840, 5680, 8000};   // octave bands around 63 Hz ... 8 kHz
const char *BAND_NAME[8] = {"band_63", "band_125", "band_250", "band_500", "band_1k", "band_2k", "band_4k", "band_8k"};
float fre[NFFT], fim[NFFT];
int32_t micBuf[NFFT];

uint32_t seq = 0, bootId = 0;
// Offline buffer: compact records, not JSON text, so one hour fits in RAM.
struct Rec {
  uint32_t ts, seq;                    // NTP time (0 if not synced) and sequence number
  int16_t inlet, outlet, load, hum;    // x100 (temperatures), x10 (humidity)
  uint16_t fanRpm, bkRpm;
  int16_t heaterW, fanW, soundDb, hfDb;  // x100 (W), x10 (dB)
  uint8_t state, fanPwm, heaterPwm, flags; // flags: fan failed, backup on, backup failed, door front, door rear, sensor fault, sound abnormal
};
Rec buffered[BUFFER_SIZE];
int bufHead = 0, bufCount = 0;
uint32_t bufDropped = 0;               // records lost because the outage lasted longer than the buffer

// ---------- outputs ----------
// INA219 averaging: the library's default is ONE 532 us sample, but the heater runs on 1 kHz PWM, so a single sample
// catches a random part of one cycle. 128 samples (about 69 ms, ~69 PWM cycles) on both ADCs give the true average.
// Same 32 V range and /8 gain as the library's setCalibration_32V_2A(); only the averaging changes.
void inaAverage(uint8_t addr) {
  const uint16_t cfg = (uint16_t)INA219_CONFIG_BVOLTAGERANGE_32V | (uint16_t)INA219_CONFIG_GAIN_8_320MV |
                       (uint16_t)INA219_CONFIG_BADCRES_12BIT_128S_69MS | (uint16_t)INA219_CONFIG_SADCRES_12BIT_128S_69MS |
                       (uint16_t)INA219_CONFIG_MODE_SANDBVOLT_CONTINUOUS;   // = 0x3FFF
  Wire.beginTransmission(addr);
  Wire.write(INA219_REG_CONFIG);
  Wire.write(cfg >> 8);
  Wire.write(cfg & 0xFF);
  Wire.endTransmission();
}

void setFan(int pct) {                       // the NPN stage pulls the fan's PWM wire low when the GPIO is high
  int out = PWM_INVERTED ? 100 - pct : pct;
  ledcWrite(PIN_FAN_PWM, out * 255 / 100);
}
void setHeater(int pct) { if (heaterOutputOk) ledcWrite(PIN_HEATER, pct * 255 / 100); }
void setRelay(bool on) {
  digitalWrite(PIN_BK_RELAY, (on != RELAY_ACTIVE_LOW) ? HIGH : LOW);
  backupOn = on;
}

// ---------- sensors ----------
bool validDs(float t) { return t > -55 && t < 125 && t != 85.0f; }   // -127 = not found, 85 = power-on value

bool i2cPresent(uint8_t address) {
  Wire.beginTransmission(address);
  return Wire.endTransmission() == 0;
}

void fft(float *x, float *y, int n) {          // in-place radix-2 FFT
  for (int i = 1, j = 0; i < n; i++) {
    int bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) { float t = x[i]; x[i] = x[j]; x[j] = t; t = y[i]; y[i] = y[j]; y[j] = t; }
  }
  for (int len = 2; len <= n; len <<= 1) {
    float ang = -2 * PI / len, wr = cosf(ang), wi = sinf(ang);
    for (int i = 0; i < n; i += len) {
      float cr = 1, ci = 0;
      for (int k = 0; k < len / 2; k++) {
        int a = i + k, b = a + len / 2;
        float tr = x[b] * cr - y[b] * ci, ti = x[b] * ci + y[b] * cr;
        x[b] = x[a] - tr; y[b] = y[a] - ti; x[a] += tr; y[a] += ti;
        float nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr;
      }
    }
  }
}

// One 64 ms window: relative level (dBFS-style, not calibrated), strongest tone 50-1000 Hz, 8 octave bands,
// high-frequency energy (2-7 kHz: kept below the 8 kHz Nyquist limit of 16 kHz sampling).
// All levels are relative (not calibrated dB SPL): each rack is compared with its own baseline.
bool analyseSound(float &levelDb, float &tone, float *bands, float &hf) {
  size_t n = i2s.readBytes((char *)micBuf, sizeof(micBuf)) / 4;
  if (n < (size_t)NFFT) return false;
  double mean = 0, sq = 0;
  for (int i = 0; i < NFFT; i++) mean += micBuf[i] >> 8;
  mean /= NFFT;
  for (int i = 0; i < NFFT; i++) {
    float x = (micBuf[i] >> 8) - mean;
    sq += x * x;
    fre[i] = x * (0.5f - 0.5f * cosf(2 * PI * i / (NFFT - 1)));   // Hann window
    fim[i] = 0;
  }
  levelDb = 20 * log10(sqrt(sq / NFFT) + 1);
  fft(fre, fim, NFFT);
  double e[8] = {0, 0, 0, 0, 0, 0, 0, 0}, peak = 0, eHf = 0;
  int peakBin = 0;
  for (int k = 1; k < NFFT / 2; k++) {
    double p = (double)fre[k] * fre[k] + (double)fim[k] * fim[k];
    float f = k * FS / NFFT;
    for (int b = 0; b < 8; b++) if (f >= BAND_EDGE[b] && f < BAND_EDGE[b + 1]) e[b] += p;
    if (f >= 2000 && f < 7000) eHf += p;
    if (f >= 50 && f <= 1000 && p > peak) { peak = p; peakBin = k; }
  }
  for (int b = 0; b < 8; b++) bands[b] = 10 * log10(e[b] + 1);
  tone = peakBin * FS / NFFT;
  hf = 10 * log10(eHf + 1);
  return true;
}

// ---------- sound baseline ----------
float expectedAt(const float *base, int duty) {   // straight line between the learned points
  if (isnan(base[0])) return NAN;
  if (duty <= SND_DUTY[0]) return base[0];
  for (int i = 1; i < 4; i++) {
    if (duty <= SND_DUTY[i]) {
      float f = float(duty - SND_DUTY[i - 1]) / (SND_DUTY[i] - SND_DUTY[i - 1]);
      return base[i - 1] + f * (base[i] - base[i - 1]);
    }
  }
  return base[3];
}

void loadBaseline() {
  prefs.begin("sound", true);
  for (int i = 0; i < 4; i++) {
    sndBase[i] = prefs.getFloat(String("b" + String(i)).c_str(), NAN);
    hfBase[i] = prefs.getFloat(String("h" + String(i)).c_str(), NAN);
  }
  prefs.end();
}

void saveBaseline() {
  prefs.begin("sound", false);
  for (int i = 0; i < 4; i++) {
    prefs.putFloat(String("b" + String(i)).c_str(), sndBase[i]);
    prefs.putFloat(String("h" + String(i)).c_str(), hfBase[i]);
  }
  prefs.end();
  Serial.printf("sound baseline saved: level %.1f / %.1f / %.1f / %.1f dB, 2-7 kHz %.1f / %.1f / %.1f / %.1f dB\n",
                sndBase[0], sndBase[1], sndBase[2], sndBase[3], hfBase[0], hfBase[1], hfBase[2], hfBase[3]);
}

// ---------- control task: every second, with or without network ----------
void controlTask(void *) {
  int lowWins = 0, bkLowWins = 0, badInlet = 0, badExhaust = 0, badLoad = 0, okSecs = 0, oddSecs = 0;
  int learnStep = -1, learnTick = 0, learnN = 0;
  float learnSum = 0, learnHf = 0, soundAvg = NAN, hfAvg = NAN;
  float bandAvg[8] = {0, 0, 0, 0, 0, 0, 0, 0};
  uint32_t fanSince = millis(), backupSince = 0, lastTach = millis(), lastDutyChange = 0;
  TickType_t wake = xTaskGetTickCount();
  float newNormal[4], newHf[4];
  bool loadLatch = false;
#if !BACKUP_HAS_TACH
  FanJudge judge(FAN_RUN_MA, FAN_FULL_MA);
#endif
  esp_task_wdt_add(NULL);              // watchdog: if this task ever hangs for 10 s, the ESP32 restarts

  for (;;) {
    // 1. read the sensors
    float t = shtOk ? sht31.readTemperature() : NAN;
    float h = shtOk ? sht31.readHumidity() : NAN;
    bool inletValid = t >= -10 && t <= 80;
    inletC = inletValid ? t : NAN;
    hum = h >= 0 && h <= 100 ? h : NAN;
    float ex = exhaustFound ? ds18.getTempC(exhaustRom) : NAN;
    float ld = loadFound ? ds18.getTempC(loadRom) : NAN;
    bool exhaustValid = validDs(ex), loadValid = validDs(ld);
    exhaustC = exhaustValid ? ex : NAN;
    loadC = loadValid ? ld : NAN;
    badInlet = inletValid ? 0 : badInlet + 1;
    badExhaust = exhaustValid ? 0 : badExhaust + 1;
    badLoad = loadValid ? 0 : badLoad + 1;
    ds18.requestTemperatures();
    sensorFault = badInlet >= 3 || badExhaust >= 3 || (HAS_LOAD_PROBE && badLoad >= 3);

    const bool heaterMeter = HAS_HEATER_METER && inaHeaterOk && i2cPresent(INA_HEATER_ADDR);
    const bool fanMeter = inaFanOk && i2cPresent(INA_FAN_ADDR);
    heaterW = !HEATER_ALLOWED ? 0.0f : (heaterMeter ? inaHeater.getPower_mW() / 1000.0f : NAN);   // locked off = 0 W
    fanW = fanMeter ? inaFan.getPower_mW() / 1000.0f : NAN;
    busV = fanMeter ? inaFan.getBusVoltage_V() : NAN;
    fanMa = fanMeter ? inaFan.getCurrent_mA() : NAN;

    const uint32_t now = millis();
    portENTER_CRITICAL(&tachLock);
    uint32_t fp = fanPulses, bp = bkPulses;
    fanPulses = 0;
    bkPulses = 0;
    portEXIT_CRITICAL(&tachLock);
    const uint32_t elapsed = now - lastTach;
    lastTach = now;
    fanRpm = elapsed ? fp * 30000UL / elapsed : 0;
    bkRpm = elapsed ? bp * 30000UL / elapsed : 0;
    float lv, tn, hf, bands[8];
    const bool soundValid = micOk && analyseSound(lv, tn, bands, hf);
    if (soundValid) {               // smoothed over about 3 s
      bool first = isnan(soundAvg);
      soundAvg = first ? lv : 0.7f * soundAvg + 0.3f * lv;
      hfAvg = first ? hf : 0.7f * hfAvg + 0.3f * hf;
      for (int b = 0; b < 8; b++) { bandAvg[b] = first ? bands[b] : 0.7f * bandAvg[b] + 0.3f * bands[b]; bandDb[b] = bandAvg[b]; }
      soundDb = soundAvg;
      hfDb = hfAvg;
      toneHz = tn;
    }

    // 2. fan health, confirmed over FAIL_WINDOWS windows
#if FAN_HAS_TACH
    lowWins = (millis() - fanSince > SPINUP_MS && fanRpm < FAN_FAIL_RPM) ? lowWins + 1 : 0;
    fanTurning = fanRpm >= FAN_FAIL_RPM;
#if BACKUP_HAS_TACH
    bkLowWins = (backupOn && millis() - backupSince > SPINUP_MS && bkRpm < BACKUP_OK_RPM) ? bkLowWins + 1 : 0;
    bkTurning = backupOn && bkRpm >= BACKUP_OK_RPM;
#else
    judge.stepBackup(fanMa, backupOn, millis() - backupSince > SPINUP_MS, fanTurning);
    if (!backupOn) bkLowWins = 0;
    else if (judge.bkLow != FanJudge::HOLD) bkLowWins = judge.bkLow == FanJudge::YES ? bkLowWins + 1 : 0;
    bkTurning = judge.backupRuns;
#endif
#else
    judge.step(fanMa, backupOn, millis() - fanSince > SPINUP_MS, millis() - backupSince > SPINUP_MS, fanDuty >= 100, fanFailed);
    if (judge.mainLow != FanJudge::HOLD) lowWins = judge.mainLow == FanJudge::YES ? lowWins + 1 : 0;
    if (!backupOn) bkLowWins = 0;
    else if (judge.bkLow != FanJudge::HOLD) bkLowWins = judge.bkLow == FanJudge::YES ? bkLowWins + 1 : 0;
    fanTurning = judge.mainRuns;
    bkTurning = judge.backupRuns;
#endif
    fanFailed = lowWins >= FAIL_WINDOWS;
    backupFailed = bkLowWins >= FAIL_WINDOWS;

    // 3. temperatures
    bool hot = (inletValid && t > T_HIGH_C) || (exhaustValid && ex > T_EXHAUST_MAX_C);
    if (loadValid && ld >= T_LOAD_MAX_C) loadLatch = true;
    if (loadValid && ld < T_LOAD_MAX_C - 10) loadLatch = false;
    bool cool = inletValid && exhaustValid && (loadValid || !HAS_LOAD_PROBE) && t < T_RESET_C && ex < T_EXHAUST_MAX_C - 5;
    bool trouble = fanFailed || hot || sensorFault || loadLatch;

    // 4. local state machine
    int before = state;
    switch (state) {
      case NORMAL:   if (trouble) state = FAILOVER; break;
      case FAILOVER: if (backupFailed) state = DEGRADED; else if (!trouble && cool) state = RECOVERY; break;
      case DEGRADED: if (!trouble && cool) state = RECOVERY; else if (!backupFailed) state = FAILOVER; break;
      case RECOVERY: if (trouble || backupFailed) state = backupFailed ? DEGRADED : FAILOVER;
                     else if (!cool) okSecs = 0;
                     else if (okSecs >= RECOVERY_S) state = NORMAL;
                     break;
    }
    if (state != before) {
      okSecs = 0;
      Serial.printf("state %s -> %s\n", STATE_NAME[before], STATE_NAME[state]);
    }
    if (state == RECOVERY && !trouble && cool) okSecs++;
    bool protect = state != NORMAL;

    // 5. sound baseline learning: 4 fan speeds x 8 s, only in NORMAL
    if (learnReq.exchange(false)) {
      if (state == NORMAL && soundValid && !heaterArmed) { learnStep = 0; learnTick = 0; learnSum = 0; learnHf = 0; learnN = 0; Serial.println("learning sound baseline (32 s)"); }
    }
    if (learnStep >= 0 && (protect || !soundValid || backupOn)) {
      learnStep = -1;
      Serial.println("Sound learning aborted: protection, backup fan or microphone fault");
    }
    if (learnStep >= 0 && ++learnTick > 3) { learnSum += lv; learnHf += hf; learnN++; }   // first 3 s: fan settles
    if (learnStep >= 0 && learnTick >= 8) {
      newNormal[learnStep] = learnSum / learnN;
      newHf[learnStep] = learnHf / learnN;
      learnTick = 0; learnSum = 0; learnHf = 0; learnN = 0;
      if (++learnStep == 4) {
        learnStep = -1;
        for (int i = 0; i < 4; ++i) { sndBase[i] = newNormal[i]; hfBase[i] = newHf[i]; }
        saveBaseline();
      }
    }
    learning = learnStep >= 0;

    // 6. outputs
    const int fixed = fanRequest.load();
    int duty;
    if (learning) duty = SND_DUTY[learnStep];
    else if (protect || !inletValid || !exhaustValid || (HAS_LOAD_PROBE && !loadValid)) duty = 100;
    else if (!fixed) {
      float x = constrain((inletC - T_LOW_C) / (T_HIGH_C - T_LOW_C), 0.0f, 1.0f);
      duty = FAN_MIN_DUTY + (int)(x * (100 - FAN_MIN_DUTY));
    } else duty = fixed;
#if !BACKUP_HAS_TACH
    if (judge.measuring) duty = 100;                   // the first seconds at full speed: learns one fan's current
#endif
    if (abs(duty - fanDuty.load()) >= 3) { lastDutyChange = millis(); soundAvg = NAN; oddSecs = 0; }
    if (duty > fanDuty + 20) fanSince = millis();      // big speed-up: give the fan time before judging RPM
    fanDuty = duty;
    setFan(fanDuty);

    bool wantBackup = protect || backupForced;
    if (wantBackup && !backupOn) { backupSince = millis(); bkLowWins = 0; }
    setRelay(wantBackup);

    portENTER_CRITICAL(&heatLock);
    HeatRequest requested = heatRequest;
    portEXIT_CRITICAL(&heatLock);
    bool safeToHeat = HEATER_ALLOWED && heaterOutputOk && heaterMeter && fanMeter && !protect && !learning && !hot
                      && inletValid && exhaustValid && loadValid && fanTurning;
    bool leaseExpired = requested.duty > 0 && millis() - requested.at > HEATER_LEASE_MS;
    if (disarmRequest.exchange(false) || !safeToHeat || leaseExpired || !netOk) {
      heaterArmed = false;
    }
    if (armRequest.exchange(false)) {
      heaterArmed = safeToHeat && netOk && requested.duty == 0;
      Serial.println(heaterArmed ? "Heater armed; awaiting a fresh supervised request" : "Heater arm refused");
    }
    int load = requested.duty;
    if (workload && load > 0) {
      load = constrain(load + (int)(WORKLOAD_SWING * sinf(2 * PI * (now % 120000) / 120000.0f)), 0, HEATER_MAX);
    }
    if (mainsLimited) load = min(load, HEATER_MAINS_MAX);
    heaterDuty = heaterArmed.load() && safeToHeat && !leaseExpired ? load : 0;
    setHeater(heaterDuty);
    appliedSeq = requested.id;

    // 7. sound check, only in NORMAL with the backup off, against what was learned for this fan speed:
    //    level (louder or quieter than normal) and 2-7 kHz energy (bearing wear, rubbing, imbalance)
    toneExpHz = FAN_HAS_TACH ? fanRpm / 60.0f * FAN_BLADES : NAN;          // blade-pass frequency the fan should produce
    float expLevel = expectedAt(sndBase, fanDuty), expHf = expectedAt(hfBase, fanDuty);
    soundDev = isnan(expLevel) ? NAN : soundDb - expLevel;
    hfDev = isnan(expHf) ? NAN : hfDb - expHf;
    bool check = soundValid && state == NORMAL && !learning && !backupOn
                 && fanTurning && millis() - lastDutyChange >= SPINUP_MS;
    bool levelOdd = check && !isnan(soundDev) && fabs(soundDev) > SOUND_DEV_DB;
    bool hfOdd = check && !isnan(hfDev) && hfDev > SOUND_HF_DEV_DB;
    oddSecs = (levelOdd || hfOdd) ? oddSecs + 1 : 0;
    soundAbnormal = oddSecs >= SOUND_HOLD_S;
    soundCause = soundAbnormal ? (levelOdd ? 1 : 0) + (hfOdd ? 2 : 0) : 0;

    // 8. local alarm
    bool alarm = state == FAILOVER || state == DEGRADED || soundAbnormal || buzzerCmd;
    digitalWrite(PIN_BUZZER, alarm && (millis() / 500) % 2);
    digitalWrite(PIN_LED, alarm || protect || !netOk);

    esp_task_wdt_reset();
    vTaskDelayUntil(&wake, pdMS_TO_TICKS(CONTROL_MS));
  }
}

// ---------- doors: 50 ms debounce, checked every loop ----------
void readDoors() {
  static bool rawF = false, rawR = false;
  static uint32_t tF = 0, tR = 0;
  bool f = digitalRead(PIN_DOOR_FRONT) == HIGH;        // magnet away = open
  bool r = digitalRead(PIN_DOOR_REAR) == HIGH;
  if (f != rawF) { rawF = f; tF = millis(); }
  if (r != rawR) { rawR = r; tR = millis(); }
  if (millis() - tF > 50 && doorFront != rawF) { doorFront = rawF; doorChanged = true; }
  if (millis() - tR > 50 && doorRear != rawR) { doorRear = rawR; doorChanged = true; }
}

// ---------- telemetry ----------
void putNum(JsonDocument &d, const char *key, float v) { if (!isnan(v)) d[key] = v; }   // invalid readings are left out

void buildTelemetry(char *out, size_t len, uint32_t sampleSeq) {
  JsonDocument d;
  d["node"] = NODE_ID;
  d["boot"] = bootId;
  d["sess"] = sessId;
  d["seq"] = sampleSeq;
  time_t now = time(nullptr);
  if (now > 1700000000) d["ts"] = now;                // real time once NTP has synced
  d["state"] = (int)state;            d["state_name"] = STATE_NAME[state];
  putNum(d, "inlet_c", inletC);       putNum(d, "hum", hum);
  putNum(d, "outlet_c", exhaustC);    putNum(d, "load_c", loadC);
  d["fan_run"] = fanTurning ? 1 : 0;  d["fan_pwm"] = (int)fanDuty;      d["fan_failed"] = fanFailed ? 1 : 0;
  d["backup_on"] = backupOn ? 1 : 0;  d["backup_run"] = bkTurning ? 1 : 0;  d["backup_failed"] = backupFailed ? 1 : 0;
#if FAN_HAS_TACH
  d["fan_rpm"] = (int)fanRpm;
#endif
#if BACKUP_HAS_TACH
  d["backup_rpm"] = (int)bkRpm;
#endif
  putNum(d, "fan_ma", fanMa);
  d["heater_pwm"] = heaterDuty.load();
  d["heater_armed"] = heaterArmed.load() ? 1 : 0;
  d["applied_seq"] = appliedSeq.load();
  putNum(d, "heater_w", heaterW); putNum(d, "fan_w", fanW);
  putNum(d, "power_w", heaterW + fanW); putNum(d, "bus_v", busV);
  putNum(d, "sound_db", soundDb);     putNum(d, "sound_dev_db", soundDev);
  putNum(d, "hf_db", hfDb);           putNum(d, "hf_dev_db", hfDev);
  putNum(d, "tone_hz", toneHz); putNum(d, "tone_expected_hz", toneExpHz);
  for (int b = 0; b < 8; b++) putNum(d, BAND_NAME[b], bandDb[b]);
  d["sound_abnormal"] = soundAbnormal ? 1 : 0;   d["sound_cause"] = (int)soundCause;
  d["learning"] = learning ? 1 : 0;   d["fan_auto"] = fanRequest.load() == 0 ? 1 : 0;
  d["workload"] = workload ? 1 : 0;
  d["door_front"] = doorFront ? 1 : 0;           d["door_rear"] = doorRear ? 1 : 0;
  d["door"] = (doorFront || doorRear) ? 1 : 0;
  d["sensor_fault"] = sensorFault ? 1 : 0;
  d["rssi_dbm"] = WiFi.RSSI();
  d["buf_count"] = bufCount;          d["buf_dropped"] = bufDropped;     d["stale_cmds"] = staleCmds;
  serializeJson(d, out, len);
}

int16_t x(float v, float k) { return isnan(v) ? INT16_MIN : (int16_t)lroundf(v * k); }
float unx(int16_t v, float k) { return v == INT16_MIN ? NAN : v / k; }

Rec snapshot(uint32_t sampleSeq) {
  Rec r;
  time_t now = time(nullptr);
  r.ts = now > 1700000000 ? (uint32_t)now : 0;
  r.seq = sampleSeq;                       // its own sequence number, so the bridge can count gaps
  r.inlet = x(inletC, 100); r.outlet = x(exhaustC, 100); r.load = x(loadC, 100); r.hum = x(hum, 10);
  r.fanRpm = fanRpm; r.bkRpm = bkRpm;
  r.heaterW = x(heaterW, 100); r.fanW = x(fanW, 100); r.soundDb = x(soundDb, 10); r.hfDb = x(hfDb, 10);
  r.state = state; r.fanPwm = fanDuty; r.heaterPwm = heaterDuty;
  r.flags = fanFailed | backupOn << 1 | backupFailed << 2 | doorFront << 3 | doorRear << 4 | sensorFault << 5 | soundAbnormal << 6;
  return r;
}

void buildBuffered(const Rec &r, char *out, size_t len) {   // the main fields of a reading taken while offline
  JsonDocument d;
  d["node"] = NODE_ID;  d["boot"] = bootId;  d["seq"] = r.seq;  d["buffered"] = 1;
  if (r.ts) d["ts"] = r.ts;
  d["state"] = r.state;
  putNum(d, "inlet_c", unx(r.inlet, 100));  putNum(d, "outlet_c", unx(r.outlet, 100));
  putNum(d, "load_c", unx(r.load, 100));    putNum(d, "hum", unx(r.hum, 10));
  d["fan_pwm"] = r.fanPwm;  d["heater_pwm"] = r.heaterPwm;
#if FAN_HAS_TACH
  d["fan_rpm"] = r.fanRpm;
#endif
#if BACKUP_HAS_TACH
  d["backup_rpm"] = r.bkRpm;
#endif
  putNum(d, "heater_w", unx(r.heaterW, 100));  putNum(d, "fan_w", unx(r.fanW, 100));
  putNum(d, "sound_db", unx(r.soundDb, 10));   putNum(d, "hf_db", unx(r.hfDb, 10));
  d["fan_failed"] = r.flags & 1;  d["backup_on"] = r.flags >> 1 & 1;  d["backup_failed"] = r.flags >> 2 & 1;
  d["door_front"] = r.flags >> 3 & 1;  d["door_rear"] = r.flags >> 4 & 1;  d["door"] = (r.flags >> 3 & 3) ? 1 : 0;
  d["sensor_fault"] = r.flags >> 5 & 1;  d["sound_abnormal"] = r.flags >> 6 & 1;
  serializeJson(d, out, len);
}

void sendTelemetry() {
  const uint32_t sampleSeq = ++seq;
  char msg[1440];
  buildTelemetry(msg, sizeof(msg), sampleSeq);
  Serial.println(msg);
  if (mqtt.connected() && bufCount == 0 && mqtt.publish(TOPIC("telemetry"), msg)) return;
  buffered[(bufHead + bufCount) % BUFFER_SIZE] = snapshot(sampleSeq);
  if (bufCount < BUFFER_SIZE) {
    bufCount++;
  } else {
    bufHead = (bufHead + 1) % BUFFER_SIZE;
    bufDropped++;
  }
  Serial.printf("offline: %d records buffered, %lu dropped\n", bufCount, (unsigned long)bufDropped);
}

void flushBuffer() {
  char msg[640];
  int sent = 0;
  while (bufCount > 0 && mqtt.connected() && sent++ < 20) {   // 20 per loop pass, so the control task is never starved
    buildBuffered(buffered[bufHead], msg, sizeof(msg));
    if (!mqtt.publish(TOPIC("telemetry"), msg)) break;
    bufHead = (bufHead + 1) % BUFFER_SIZE;
    bufCount--;
  }
}

// ---------- commands from the central node ----------
void onMessage(char *topic, byte *payload, unsigned int len) {
  JsonDocument c;
  if (deserializeJson(c, payload, len)) return;
  time_t now = time(nullptr);                           // commands carry their send time: a stale one (> 30 s) is ignored
  if (!c["sess"].is<uint32_t>()) {                      // typed by hand (MQTT Explorer, mosquitto_pub, a demo step):
    // only commands that add protection or are harmless are accepted without the connection id;
    // heater, fan speed, switching the backup off and mains state need the rules service
    bool any = false;
    if (c["backup_fan"] == 1) { backupForced = true; any = true; }
    if (c["buzzer"].is<int>()) { buzzerCmd = c["buzzer"].as<int>() != 0; any = true; }
    if (c["workload"].is<int>()) { workload = c["workload"].as<int>() != 0; any = true; }
    if (c["sound"] == "learn") { learnReq = true; any = true; }
    if (c["heater_pwm"] == 0) { portENTER_CRITICAL(&heatLock); heatRequest = {0, millis(), 0}; portEXIT_CRITICAL(&heatLock); any = true; }
    if (any) cmdAt = millis(); else staleCmds++;      // anything else typed by hand is refused and counted
    return;
  }
  if (c["sess"].as<uint32_t>() != sessId
      || (c["ts"].is<int64_t>() && now > 1700000000 && llabs((long long)now - c["ts"].as<int64_t>()) > 30)) {
    staleCmds++;
    return;
  }
  if (c["backup_fan"] == 1) backupForced = true;
  else if (c["backup_fan"] == 0 || c["backup_fan"] == "auto") backupForced = false;
  if (c["fan_mode"] == "auto") fanRequest = 0;
  if (c["fan_mode"] == "fixed" && c["fan_pwm"].is<int>()) fanRequest = constrain(c["fan_pwm"].as<int>(), FAN_MIN_DUTY, 100);
  if (c["mains_ok"] == 0) mainsLimited = true;
  else if (c["mains_ok"] == 1) mainsLimited = false;
  if (c["heater_pwm"].is<int>()) {
    const int duty = constrain(c["heater_pwm"].as<int>(), 0, HEATER_MAX);
    if (duty > 0 && (!c["ts"].is<int64_t>() || now <= 1700000000
        || llabs((long long)now - c["ts"].as<int64_t>()) > 15)) {
      staleCmds++;
      return;
    }
    const uint32_t id = c["request_id"] | 0UL;
    portENTER_CRITICAL(&heatLock);
    heatRequest = {duty, millis(), id};
    portEXIT_CRITICAL(&heatLock);
    if (duty == 0 && c["disarm"] == 1) disarmRequest = true;
  }
  if (c["buzzer"].is<int>()) buzzerCmd = c["buzzer"].as<int>() != 0;
  if (c["sound"] == "learn") learnReq = true;
  if (c["workload"].is<int>()) workload = c["workload"].as<int>() != 0;
  cmdAt = millis();                                     // loop answers after the control task has applied it
}

// ---------- WiFi + MQTT, never blocks the control task ----------
void ensureConnected() {
  static uint32_t lastWifi = 0, lastMqtt = 0;
  if (WiFi.status() != WL_CONNECTED) {
    netOk = false;
    if (millis() - lastWifi > 10000) { lastWifi = millis(); WiFi.disconnect(); WiFi.begin(WIFI_SSID, WIFI_PASSWORD); }
    return;
  }
  if (mqtt.connected()) { netOk = true; return; }
  netOk = false;
  if (millis() - lastMqtt < 5000) return;
  lastMqtt = millis();
  // Last Will: the broker publishes "offline" for us if we disappear
  if (mqtt.connect(NODE_ID, MQTT_USER, MQTT_PASS, TOPIC("status"), 1, true, "offline", true)) {   // last true = clean session
    sessId = esp_random();
    mqtt.publish(TOPIC("status"), "online", true);   // new id for every connection: commands addressed to an earlier one are refused
    mqtt.subscribe(TOPIC("cmd"), 1);
    netOk = true;
    flushBuffer();
  } else {
    Serial.printf("MQTT connect failed, state %d\n", mqtt.state());
  }
}

void setup() {
  Serial.begin(115200);
  bootId = esp_random();
  for (auto &band : bandDb) band = NAN;
  pinMode(PIN_BK_RELAY, OUTPUT);
  setRelay(false);                                      // relay off before anything else
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_LED, OUTPUT);
  pinMode(PIN_DOOR_FRONT, INPUT_PULLUP);
  pinMode(PIN_DOOR_REAR, INPUT_PULLUP);
  pinMode(PIN_FAN_TACH, INPUT);                         // 34 and 35 are input-only: external 10 kOhm pull-ups
  pinMode(PIN_BK_TACH, INPUT);
#if FAN_HAS_TACH
  attachInterrupt(digitalPinToInterrupt(PIN_FAN_TACH), onFanTach, FALLING);
#endif
#if BACKUP_HAS_TACH
  attachInterrupt(digitalPinToInterrupt(PIN_BK_TACH), onBkTach, FALLING);
#endif
  ledcAttach(PIN_FAN_PWM, 25000, 8);
  setFan(100);                                          // start at full speed
  pinMode(PIN_HEATER, OUTPUT);
  digitalWrite(PIN_HEATER, LOW);
  heaterOutputOk = ledcAttach(PIN_HEATER, 1000, 8);
  setHeater(0);                                         // heat only once the control task has valid readings

  Wire.begin(PIN_SDA, PIN_SCL);
  shtOk = sht31.begin(0x44);
  inaHeaterOk = HAS_HEATER_METER && inaHeater.begin();
  inaFanOk = inaFan.begin();
  if (inaHeaterOk) inaAverage(INA_HEATER_ADDR);         // the heater is PWM: average, don't sample
  if (inaFanOk) inaAverage(INA_FAN_ADDR);
  if (!shtOk) Serial.println("SHT31 missing");
  if (HAS_HEATER_METER && !inaHeaterOk) Serial.println("INA219 heater missing");
  if (!HEATER_ALLOWED) Serial.println("Heater locked off: this rack has no plate probe or no heater meter");
  if (!inaFanOk) Serial.println("INA219 fan missing");
  ds18.begin();
  exhaustFound = ds18.getAddress(exhaustRom, DS_EXHAUST_IDX);
  loadFound = ds18.getAddress(loadRom, DS_LOAD_IDX);
  Serial.printf("DS18B20 sensors found: %d (expected %d)\n", ds18.getDeviceCount(), HAS_LOAD_PROBE ? 2 : 1);
  ds18.setWaitForConversion(false);
  ds18.requestTemperatures();
  i2s.setPins(PIN_MIC_SCK, PIN_MIC_WS, -1, PIN_MIC_SD);
  micOk = i2s.begin(I2S_MODE_STD, 16000, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT);
  if (!micOk) Serial.println("I2S failed");
  loadBaseline();

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTime(0, 0, "pool.ntp.org");
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(1536);
  mqtt.setKeepAlive(15);
  mqtt.setSocketTimeout(3);
  mqtt.setCallback(onMessage);

  esp_task_wdt_config_t wdt = {.timeout_ms = 10000, .idle_core_mask = 0, .trigger_panic = true};
  if (esp_task_wdt_reconfigure(&wdt) == ESP_ERR_INVALID_STATE) esp_task_wdt_init(&wdt);      // a hung control task restarts the board (fans restart at full speed)
  xTaskCreatePinnedToCore(controlTask, "control", 8192, nullptr, 2, nullptr, 1);
}

void loop() {
  static uint32_t lastPub = 0;
  static int lastFlags = -1;
  ensureConnected();
  mqtt.loop();
  readDoors();
  if (bufCount > 0 && mqtt.connected()) flushBuffer();  // send the backlog 20 records per pass
  if (Serial.available()) {                             // type "learn" in Serial Monitor (works offline)
    String line = Serial.readStringUntil('\n');
    line.trim();
    if (line == "learn") learnReq = true;
    if (line == "arm") armRequest = true;
    if (line == "disarm") disarmRequest = true;
  }
  int flags = state | fanFailed << 2 | backupFailed << 3 | sensorFault << 4 | soundAbnormal << 5 | heaterArmed << 6;
  bool cmdReply = cmdAt != 0 && millis() - cmdAt > 1100;
  if (doorChanged || flags != lastFlags || cmdReply || millis() - lastPub >= PUBLISH_MS) {
    doorChanged = false;                                // door, state and fault changes go out at once
    lastFlags = flags;
    if (cmdReply) cmdAt = 0;
    lastPub = millis();
    sendTelemetry();
  }
  delay(20);
}
