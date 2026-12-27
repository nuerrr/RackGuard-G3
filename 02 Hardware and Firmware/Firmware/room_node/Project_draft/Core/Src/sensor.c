#include "sensor.h"
#include "dht22.h"
#include "app_config.h"
#include "main.h"

static bool     s_fault = false;
static bool     s_sim = false;
static int16_t  s_sim_t = 2500;

/* the DHT22 must not be read more often than every 2 s: keep the last result */
static bool     s_have_last = false;
static bool     s_attempted = false;
static uint32_t s_last_ms;
static int16_t  s_last_t;
static uint16_t s_last_rh;

void sensor_init(void)                       { dht22_init(); }
void sensor_set_fault(bool fault)            { s_fault = fault; }
void sensor_set_sim(bool on, int16_t t_x100) { s_sim = on; s_sim_t = t_x100; }
bool sensor_sim_active(void)                 { return s_sim; }

static bool read_dht(int16_t *t, uint16_t *rh)
{
    uint32_t now = HAL_GetTick();
    if (s_attempted && (uint32_t)(now - s_last_ms) < DHT_MIN_INTERVAL_MS) {
        if (!s_have_last) { return false; }      /* last attempt failed and it is too soon to retry */
        *t = s_last_t; *rh = s_last_rh;          /* too soon: reuse the last good reading */
        return true;
    }
    s_attempted = true;
    s_last_ms = now;
    if (!dht22_read(t, rh)) { s_have_last = false; return false; }   /* ~7 ms blocking */
    s_have_last = true; s_last_t = *t; s_last_rh = *rh;
    return true;
}

bool sensor_read(int16_t *t_x100, uint16_t *rh_x100)
{
    if (s_fault) { return false; }

    int16_t  t;
    uint16_t rh;
    bool ok = read_dht(&t, &rh);

    if (s_sim) {                                 /* injected temperature, real humidity if available */
        *t_x100  = s_sim_t;
        *rh_x100 = ok ? rh : 4500U;
        return true;
    }
    if (!ok) { return false; }
    *t_x100 = t;
    *rh_x100 = rh;
    return true;
}
