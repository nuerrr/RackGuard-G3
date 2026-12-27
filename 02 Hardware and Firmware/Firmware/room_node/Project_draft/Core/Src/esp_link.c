#include "esp_link.h"
#include "rec_queue.h"
#include "uart_io.h"
#include "node.h"
#include "app_config.h"
#include "board_config.h"
#include <stdlib.h>
#include <string.h>

volatile link_state_t g_link = LINK_OFFLINE;
link_stats_t          g_link_stats;

static const char *const k_link_name[] = { "OFFLINE", "PROBING", "ONLINE", "WAIT_ACK" };

static line_reader_t s_lr;
static uint32_t s_sent_ms, s_retry_ms, s_wait_seq;
static uint8_t  s_silent;
static bool     s_test_down;
static bool     s_backfilling;
static uint32_t s_backfill_start_ms, s_backfill_n;

static bool     s_clock_ok;
static uint32_t s_epoch_base, s_tick_base;

/* ---------- clock ---------- */
bool clock_valid(void) { return s_clock_ok; }

uint32_t clock_epoch_of(uint32_t tick_ms)
{
    if (!s_clock_ok) { return 0; }
    int32_t diff_ms = (int32_t)(tick_ms - s_tick_base);   /* negative for older records: fine */
    return (uint32_t)((int32_t)s_epoch_base + diff_ms / 1000);
}

/* ---------- helpers ---------- */
const char *link_state_name(void) { return k_link_name[g_link]; }
bool link_is_online(void)         { return g_link == LINK_ONLINE || g_link == LINK_WAIT_ACK; }
bool link_test_down(void)         { return s_test_down; }
void link_set_test_down(bool down){ s_test_down = down; }

static void set_led(bool on)
{
    HAL_GPIO_WritePin(LED_NET_GPIO_Port, LED_NET_Pin, on ? BOARD_LED_ON_LEVEL : BOARD_LED_OFF_LEVEL);
}

static void change_link(link_state_t ns, uint32_t now)
{
    if (ns == g_link) { return; }
    bool was_up = link_is_online();
    g_link = ns;
    bool is_up = link_is_online();

    if (was_up && !is_up) {                       /* lost the network */
        g_link_stats.link_drops++;
        rq_mark_all_buffered();
        s_backfilling = false;
    }
    if (!was_up && is_up && rq_count() > 0) {     /* reconnected with data waiting: backfill */
        s_backfilling = true;
        s_backfill_start_ms = now;
        s_backfill_n = rq_count();
    }
    set_led(is_up);
    if (was_up != is_up) {                        /* trace log: only real up/down changes */
        uart_io_printf(PORT_CONSOLE, "LINK %s q=%u\r\n",
                       is_up ? "OFFLINE->ONLINE" : "ONLINE->OFFLINE", rq_count());
    }
    s_retry_ms = now;
}

static void esp_hard_reset(void)
{
    uart_io_puts(PORT_CONSOLE, "ESP RESET\r\n");
    HAL_GPIO_WritePin(ESP_RST_GPIO_Port, ESP_RST_Pin, GPIO_PIN_RESET);
    HAL_Delay(ESP_RESET_PULSE_MS);
    HAL_GPIO_WritePin(ESP_RST_GPIO_Port, ESP_RST_Pin, GPIO_PIN_SET);
    g_link_stats.esp_resets++;
}

static void on_silence(uint32_t now)
{
    g_link_stats.timeouts++;
    if (++s_silent >= ESP_RESET_AFTER) { s_silent = 0; esp_hard_reset(); }
    change_link(LINK_OFFLINE, now);
}

/* ---------- lines from the ESP-01 ---------- */
static void on_esp_line(const char *l, uint32_t now)
{
    if (strncmp(l, "TIME ", 5) == 0) {
        uint32_t e = strtoul(l + 5, 0, 10);
        if (e > 1700000000UL) {
            if (!s_clock_ok) { uart_io_printf(PORT_CONSOLE, "CLOCK synced %lu\r\n", (unsigned long)e); }
            s_epoch_base = e; s_tick_base = now; s_clock_ok = true;
        }
    } else if (strncmp(l, "CMD ", 4) == 0) {
        node_on_remote_command(l + 4);
    } else if (strncmp(l, "PONG ", 5) == 0 && g_link == LINK_PROBING) {
        s_silent = 0;
        change_link(l[5] == '1' ? LINK_ONLINE : LINK_OFFLINE, now);
    } else if (strncmp(l, "OK ", 3) == 0 && g_link == LINK_WAIT_ACK) {
        if (strtoul(l + 3, 0, 10) == s_wait_seq) {
            record_t *r = rq_peek();
            uart_io_printf(PORT_CONSOLE, "PUB OK seq=%lu type=%s q=%u\r\n",
                           (unsigned long)s_wait_seq, r ? node_type_name(r->type) : "?", rq_count() - 1U);
            rq_pop();
            g_link_stats.published++;
            s_silent = 0;
            g_link = LINK_ONLINE;
            if (s_backfilling && rq_count() == 0) {
                s_backfilling = false;
                g_link_stats.last_backfill_n = s_backfill_n;
                g_link_stats.last_backfill_ms = now - s_backfill_start_ms;
                uart_io_printf(PORT_CONSOLE, "BACKFILL done: %lu records in %lu ms\r\n",
                               (unsigned long)s_backfill_n, (unsigned long)g_link_stats.last_backfill_ms);
            }
        }
    } else if (strncmp(l, "FAIL ", 5) == 0 && g_link == LINK_WAIT_ACK) {
        g_link_stats.publish_fail++;
        s_silent = 0;
        change_link(LINK_OFFLINE, now);
    }
    /* anything else (ESP boot noise) is ignored */
}

/* ---------- public ---------- */
void link_init(void)
{
    HAL_GPIO_WritePin(ESP_RST_GPIO_Port, ESP_RST_Pin, GPIO_PIN_SET);
    set_led(false);
    g_link = LINK_OFFLINE;
    s_retry_ms = HAL_GetTick() - RETRY_PERIOD_MS + 3000U;   /* first PING ~3 s after boot */
}

void link_run(uint32_t now)
{
    char line[LINE_MAX_LEN];
    while (uart_io_get_line(PORT_ESP, &s_lr, line, sizeof line)) { on_esp_line(line, now); }

    switch (g_link) {
    case LINK_OFFLINE:
        if (!s_test_down && (uint32_t)(now - s_retry_ms) >= RETRY_PERIOD_MS) {
            uart_io_puts(PORT_ESP, "PING\n");
            if (!s_clock_ok) { uart_io_puts(PORT_ESP, "TIME?\n"); }
            s_sent_ms = now;
            g_link = LINK_PROBING;
        }
        break;

    case LINK_PROBING:
        if ((uint32_t)(now - s_sent_ms) >= ACK_TIMEOUT_MS) { on_silence(now); }
        break;

    case LINK_ONLINE:
        if (s_test_down) { change_link(LINK_OFFLINE, now); break; }
        {
            record_t *r = rq_peek();
            if (r) {
                static char json[TX_LINE_MAX];
                node_format_record(r, json, sizeof json);
                uart_io_puts(PORT_ESP, "PUB ");
                uart_io_puts(PORT_ESP, json);
                uart_io_puts(PORT_ESP, "\n");
                s_wait_seq = r->seq;
                s_sent_ms = now;
                g_link = LINK_WAIT_ACK;
            }
        }
        break;

    case LINK_WAIT_ACK:
        if ((uint32_t)(now - s_sent_ms) >= ACK_TIMEOUT_MS) { on_silence(now); }
        break;

    default:
        break;
    }
}
