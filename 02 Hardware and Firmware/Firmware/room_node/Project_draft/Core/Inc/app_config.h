/* app_config.h : every tunable number of the node lives here (no magic numbers in the code) */
#ifndef APP_CONFIG_H
#define APP_CONFIG_H

#define DEVICE_ID              "SR-NODE-01"
#define FW_VERSION             "1.0"

/* ===== sampling (proposal section 4) ===== */
#define SAMPLE_PERIOD_MS       10000U   /* read the DHT22 every 10 s */
#define SUMMARY_SAMPLES        6U       /* 6 x 10 s = one 60 s summary frame */
#define FAST_SAMPLE_PERIOD_MS  2000U    /* test mode FAST ON: 2 s samples, 1 record per sample */

/* ===== sensor: DHT22 ===== */
#define DHT_MIN_INTERVAL_MS    2000U    /* datasheet: at least 2 s between two reads */

/* ===== thresholds (temperatures in hundredths of a degree: 2800 = 28.00 C) ===== */
#define TEMP_ALARM_ON_X100     2800     /* enter ALARM at or above 28.00 C */
#define TEMP_ALARM_OFF_X100    2750     /* leave ALARM at or below 27.50 C (hysteresis) */

/* ===== inputs ===== */
#define DOOR_DEBOUNCE_MS       50U
#define LEAK_POLL_MS           1000U
#define LEAK_CONFIRM_SAMPLES   3U       /* proposal risk matrix: 3 equal reads before a change */
#define LEAK_WET_LEVEL         GPIO_PIN_RESET   /* LM393 module: DO goes LOW when wet */

/* ===== sensor failure filter (lab V5) ===== */
#define SENSOR_FAIL_LIMIT      3U       /* consecutive failed reads before FAULT */

/* ===== ESP-01 link ===== */
#define ACK_TIMEOUT_MS         3000U    /* wait for OK/FAIL after PUB */
#define RETRY_PERIOD_MS        15000U   /* proposal: renegotiate every 15 s while offline */
#define ESP_RESET_AFTER        3U       /* silent timeouts before pulsing ESP_RST */
#define ESP_RESET_PULSE_MS     100U

/* ===== buffers ===== */
#define REC_CAPACITY           180U     /* offline records (180 x 60 s = 3 h) */
#define RX_STORAGE_SIZE        512U     /* UART receive ring buffer per port, bytes */
#define LINE_MAX_LEN           64U      /* longest received line */
#define TX_LINE_MAX            400U     /* longest transmitted line (JSON) */

/* ===== production hardening (lab V5) ===== */
#define WDG_TIMEOUT_MS         4000U
#define DEBUG_FAULT_INJECTION  1        /* enables SIM, FAULT, NET, FAST, HANG; 0 for release */

#endif /* APP_CONFIG_H */
