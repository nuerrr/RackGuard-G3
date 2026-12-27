#include "inputs.h"
#include "app_config.h"
#include "board_config.h"

volatile uint32_t g_door_edges = 0;

static volatile bool     s_door_edge = false;
static volatile uint32_t s_door_edge_ms = 0;
static bool     s_door_open = false;
static bool     s_leak = false;
static uint8_t  s_leak_cnt = 0;
static uint32_t s_leak_last_ms = 0;

/* reed switch to GND with pull-up: magnet near (door closed) -> switch closed -> LOW */
static bool read_door_pin(void) { return HAL_GPIO_ReadPin(DOOR_GPIO_Port, DOOR_Pin) == GPIO_PIN_SET; }
static bool read_leak_pin(void) { return HAL_GPIO_ReadPin(LEAK_GPIO_Port, LEAK_Pin) == LEAK_WET_LEVEL; }

void inputs_init(void)
{
    s_door_open = read_door_pin();
    s_leak = read_leak_pin();
}

bool inputs_door_open(void) { return s_door_open; }
bool inputs_leak(void)      { return s_leak; }

/* EXTI interrupt: only remember that something happened and when (never wait in an ISR) */
void HAL_GPIO_EXTI_Callback(uint16_t pin)
{
    if (pin == DOOR_Pin) {
        g_door_edges++;
        s_door_edge = true;
        s_door_edge_ms = HAL_GetTick();
    }
}

bool inputs_door_changed(uint32_t now_ms)
{
    /* wait until the contact has been quiet for DOOR_DEBOUNCE_MS, then read the level */
    if (s_door_edge && (uint32_t)(now_ms - s_door_edge_ms) >= DOOR_DEBOUNCE_MS) {
        s_door_edge = false;
        bool d = read_door_pin();
        if (d != s_door_open) { s_door_open = d; return true; }
    }
    return false;
}

bool inputs_leak_changed(uint32_t now_ms)
{
    if ((uint32_t)(now_ms - s_leak_last_ms) < LEAK_POLL_MS) { return false; }
    s_leak_last_ms = now_ms;

    bool raw = read_leak_pin();
    if (raw == s_leak) { s_leak_cnt = 0; return false; }
    if (++s_leak_cnt >= LEAK_CONFIRM_SAMPLES) {    /* 3 equal reads in a row */
        s_leak = raw;
        s_leak_cnt = 0;
        return true;
    }
    return false;
}
