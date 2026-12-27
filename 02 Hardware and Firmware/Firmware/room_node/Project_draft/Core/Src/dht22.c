/* dht22.c : DHT22 driver using the Cortex-M DWT cycle counter for microsecond timing.
 *
 * Interrupts stay ENABLED during the read: the UART interrupts must keep collecting bytes
 * from the ESP-01 and the console (disabling them for ~5 ms would cause UART overruns).
 * An interrupt adds only a few microseconds to a measured pulse, and a bit is decided by
 * comparing the HIGH time with 48 us (bit 0 = ~27 us, bit 1 = ~70 us), so there is margin.
 * The checksum rejects any corrupted frame, and the failure filter in node_fsm.c tolerates it.
 */
#include "dht22.h"
#include "main.h"

#define BIT_THRESHOLD_US   48U      /* HIGH longer than this = 1 */
#define START_LOW_MS       2U       /* host start signal (>= 1 ms) */

static uint32_t s_cyc_per_us = 72U;

void dht22_init(void)
{
    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;     /* enable the trace unit */
    DWT->CYCCNT = 0;
    DWT->CTRL  |= DWT_CTRL_CYCCNTENA_Msk;              /* start counting CPU cycles */
    s_cyc_per_us = SystemCoreClock / 1000000U;
    if (s_cyc_per_us == 0U) { s_cyc_per_us = 1U; }
    HAL_GPIO_WritePin(DHT_GPIO_Port, DHT_Pin, GPIO_PIN_SET);   /* release the line */
}

/* wait while the line stays at 'level'; returns how long in us, or -1 after timeout_us */
static int32_t wait_while(GPIO_PinState level, uint32_t timeout_us)
{
    uint32_t start = DWT->CYCCNT;
    uint32_t limit = timeout_us * s_cyc_per_us;
    while (HAL_GPIO_ReadPin(DHT_GPIO_Port, DHT_Pin) == level) {
        if ((uint32_t)(DWT->CYCCNT - start) > limit) { return -1; }
    }
    return (int32_t)((uint32_t)(DWT->CYCCNT - start) / s_cyc_per_us);
}

bool dht22_decode(const uint8_t b[5], int16_t *t_x100, uint16_t *rh_x100)
{
    if ((uint8_t)(b[0] + b[1] + b[2] + b[3]) != b[4]) { return false; }   /* checksum */

    uint16_t rh = (uint16_t)((b[0] << 8) | b[1]);                    /* tenths of % */
    int16_t  t  = (int16_t)(((b[2] & 0x7F) << 8) | b[3]);            /* tenths of C */
    if (b[2] & 0x80) { t = (int16_t)-t; }

    if (rh > 1000U || t < -400 || t > 800) { return false; }          /* outside DHT22 range */
    *rh_x100 = (uint16_t)(rh * 10U);
    *t_x100  = (int16_t)(t * 10);
    return true;
}

bool dht22_read(int16_t *t_x100, uint16_t *rh_x100)
{
    uint8_t b[5] = {0};

    /* 1. start signal: pull LOW >= 1 ms, then release */
    HAL_GPIO_WritePin(DHT_GPIO_Port, DHT_Pin, GPIO_PIN_RESET);
    HAL_Delay(START_LOW_MS);
    HAL_GPIO_WritePin(DHT_GPIO_Port, DHT_Pin, GPIO_PIN_SET);

    /* 2. sensor response: line goes LOW (20-40 us), 80 us LOW, 80 us HIGH */
    if (wait_while(GPIO_PIN_SET,   200U) < 0) { return false; }   /* no answer: wiring/power */
    if (wait_while(GPIO_PIN_RESET, 120U) < 0) { return false; }
    if (wait_while(GPIO_PIN_SET,   120U) < 0) { return false; }

    /* 3. 40 data bits */
    for (int i = 0; i < 40; i++) {
        if (wait_while(GPIO_PIN_RESET, 100U) < 0) { return false; }   /* 50 us LOW */
        int32_t high = wait_while(GPIO_PIN_SET, 120U);                /* 27 or 70 us HIGH */
        if (high < 0) { return false; }
        b[i / 8] = (uint8_t)(b[i / 8] << 1);
        if ((uint32_t)high > BIT_THRESHOLD_US) { b[i / 8] |= 1U; }
    }
    return dht22_decode(b, t_x100, rh_x100);
}
