/*
 * node_fsm.c : Server Room Monitoring node, interrupt-driven state machine with
 * production hardening (the lab guide's V5 architecture applied to our proposal).
 *
 *              T >= 28.00                     T <= 27.50
 *   NORMAL ------------------> ALARM ------------------> NORMAL
 *     |  ^                       |
 *     |  | sensor OK again       | 3 failed reads in a row
 *     v  |                       v
 *   FAULT <----------------------+
 *
 *   State    Records sent                         Meaning
 *   NORMAL   one 60 s summary (6 x 10 s samples)  everything fine
 *   ALARM    one record per 10 s sample           temperature high: faster reporting
 *   FAULT    60 s heartbeat with sensor_ok=false  DHT22 lost, server raises SENSOR_FAULT
 *
 *   Door and leak changes are sent immediately in every state.
 *   All records go through rec_queue: when the link is down they wait there (REQ-03)
 *   and are sent oldest-first when it comes back (REQ-04).
 */
#include "node.h"
#include "app_config.h"
#include "board_config.h"
#include "uart_io.h"
#include "cmd.h"
#include "sensor.h"
#include "inputs.h"
#include "esp_link.h"
#include "rec_queue.h"
#include "timer.h"
#include "wdg.h"
#include <stdio.h>
#include <string.h>

volatile node_state_t g_state = ST_NORMAL;
volatile node_debug_t g_dbg;
volatile uint32_t     g_max_loop_ms = 0;

static const char *const k_state_name[] = { "NORMAL", "ALARM", "FAULT" };
static const char *const k_type_name[REC_TYPE_COUNT] = {
    "periodic", "alarm", "door", "leak", "temp", "fault", "boot", "report" };

static soft_timer_t s_sample;
static bool     s_fast = false;
static uint32_t s_seq = 1;

/* 60 s window */
static int32_t  s_t_sum, s_rh_sum;
static int16_t  s_t_max;
static uint8_t  s_n_ok, s_n_tries;

/* failure filter (lab V5) */
static uint32_t s_fail_count;
static int16_t  s_last_t = 2500;
static uint16_t s_last_rh = 4500;

/* statistics for STATUS */
static uint32_t s_samples, s_sensor_errors, s_records, s_state_changes;
static bool     s_wdg_reset;

/* ================= helpers ================= */

const char *node_type_name(uint8_t type) { return type < REC_TYPE_COUNT ? k_type_name[type] : "?"; }

/* hundredths -> "-12.34" (no float printf on the MCU) */
static const char *fmt_x100(char *out, int n, int32_t v)
{
    const char *sign = "";
    if (v < 0) { sign = "-"; v = -v; }
    snprintf(out, (size_t)n, "%s%ld.%02ld", sign, (long)(v / 100), (long)(v % 100));
    return out;
}

static void change_state(node_state_t ns)
{
    if (ns == g_state) { return; }
    char t[12];
    uart_io_printf(PORT_CONSOLE, "STATE %s->%s T=%s\r\n",
                   k_state_name[g_state], k_state_name[ns], fmt_x100(t, sizeof t, s_last_t));
    g_state = ns;
    s_state_changes++;
    g_dbg.change_t_x100 = s_last_t;
    g_dbg.change_tick   = HAL_GetTick();
//
    }

static void window_reset(void) { s_t_sum = s_rh_sum = 0; s_t_max = -32768; s_n_ok = s_n_tries = 0; }

static void queue(rec_type_t type, int16_t t, int16_t tmax, uint16_t rh, uint8_t n)
{
    record_t r;
    memset(&r, 0, sizeof r);
    r.seq = s_seq++;
    r.tick = HAL_GetTick();
    r.type = (uint8_t)type;
    r.state = (uint8_t)g_state;
    r.t_x100 = t; r.tmax_x100 = tmax; r.rh_x100 = rh; r.n_samples = n;
    r.door_open = inputs_door_open();
    r.leak = inputs_leak();
    r.sensor_ok = (g_state != ST_FAULT);
    r.buffered = link_is_online() ? 0 : 1;
    rq_push(&r);
    s_records++;
}

static void update_debug(void)
{
    g_dbg.t_x100 = s_last_t;
    g_dbg.rh_x100 = s_last_rh;
    g_dbg.door_open = inputs_door_open();
    g_dbg.leak = inputs_leak();
    g_dbg.sensor_ok = (g_state != ST_FAULT) && (s_fail_count == 0);
    g_dbg.samples = s_samples;
    g_dbg.sensor_errors = s_sensor_errors;
    g_dbg.records = s_records;
    g_dbg.queue = rq_count();
}

static void queue_event(rec_type_t type) { queue(type, s_last_t, s_last_t, s_last_rh, 1); }

/* lab V5 filter: tolerate up to SENSOR_FAIL_LIMIT-1 failures in a row using the last good value */
static bool read_filtered(int16_t *t, uint16_t *rh)
{
    s_samples++;
    if (sensor_read(t, rh)) {
        s_fail_count = 0;
        s_last_t = *t; s_last_rh = *rh;
        return true;
    }
    s_sensor_errors++;
    uart_io_puts(PORT_CONSOLE, "ERR sensor\r\n");
    if (++s_fail_count < SENSOR_FAIL_LIMIT) { *t = s_last_t; *rh = s_last_rh; return true; }
    return false;
}

static void print_line(const char *prefix, int16_t t, uint16_t rh)
{
    char a[12], b[12];
    uart_io_printf(PORT_CONSOLE, "%sT=%s RH=%s DOOR=%d LEAK=%d ST=%s LINK=%s Q=%u%s\r\n",
                   prefix, fmt_x100(a, sizeof a, t), fmt_x100(b, sizeof b, rh),
                   inputs_door_open(), inputs_leak(), k_state_name[g_state],
                   link_state_name(), rq_count(), sensor_sim_active() ? " SIM" : "");
}

/* ================= event: sample timer ================= */

static void on_sample(void)
{
    int16_t t; uint16_t rh;
    bool ok = read_filtered(&t, &rh);
    uint8_t window = s_fast ? 1U : SUMMARY_SAMPLES;

    switch (g_state) {
    case ST_NORMAL:
        if (!ok) { change_state(ST_FAULT); queue_event(REC_FAULT); window_reset(); break; }
        if (t >= TEMP_ALARM_ON_X100) { change_state(ST_ALARM); queue_event(REC_TEMP); window_reset(); break; }
        s_t_sum += t; s_rh_sum += rh; if (t > s_t_max) { s_t_max = t; }
        s_n_ok++; s_n_tries++;
        if (s_n_tries >= window) {
            queue(REC_PERIODIC, (int16_t)(s_t_sum / s_n_ok), s_t_max, (uint16_t)(s_rh_sum / s_n_ok), s_n_ok);
            window_reset();
        }
        break;

    case ST_ALARM:
        if (!ok) { change_state(ST_FAULT); queue_event(REC_FAULT); window_reset(); break; }
        if (t <= TEMP_ALARM_OFF_X100) { change_state(ST_NORMAL); queue_event(REC_TEMP); window_reset(); }
        else { queue_event(REC_ALARM); }                     /* faster reporting while hot */
        break;

    case ST_FAULT:
        if (ok) { change_state(ST_NORMAL); queue_event(REC_FAULT); window_reset(); break; }
        if (++s_n_tries >= window) { queue(REC_PERIODIC, 0, 0, 0, 0); window_reset(); }   /* heartbeat */
        break;

    default:
        break;
    }
    print_line("", s_last_t, s_last_rh);
}

/* ================= event: console / remote commands ================= */

static void send_status(void)
{
    char a[12];
    uart_io_printf(PORT_CONSOLE, "STATUS %s fw=%s up=%lus st=%s link=%s clock=%s reset=%s\r\n",
                   DEVICE_ID, FW_VERSION, (unsigned long)(HAL_GetTick() / 1000U), k_state_name[g_state],
                   link_state_name(), clock_valid() ? "ok" : "none", s_wdg_reset ? "watchdog" : "power/pin");
    uart_io_printf(PORT_CONSOLE, "  samples=%lu sensor_err=%lu last_T=%s state_changes=%lu\r\n",
                   (unsigned long)s_samples, (unsigned long)s_sensor_errors,
                   fmt_x100(a, sizeof a, s_last_t), (unsigned long)s_state_changes);
    uart_io_printf(PORT_CONSOLE, "  records=%lu published=%lu pub_fail=%lu timeouts=%lu esp_resets=%lu link_drops=%lu\r\n",
                   (unsigned long)s_records, (unsigned long)g_link_stats.published,
                   (unsigned long)g_link_stats.publish_fail, (unsigned long)g_link_stats.timeouts,
                   (unsigned long)g_link_stats.esp_resets, (unsigned long)g_link_stats.link_drops);
    uart_io_printf(PORT_CONSOLE, "  queue=%u max_queue=%u dropped=%lu last_backfill=%lu rec/%lu ms\r\n",
                   rq_count(), g_rq_max, (unsigned long)g_rq_dropped,
                   (unsigned long)g_link_stats.last_backfill_n, (unsigned long)g_link_stats.last_backfill_ms);
    uart_io_printf(PORT_CONSOLE, "  uart_overruns=%lu rx_dropped=%lu max_loop_ms=%lu door_edges=%lu\r\n",
                   (unsigned long)g_uart_overruns, (unsigned long)g_rx_dropped,
                   (unsigned long)g_max_loop_ms, (unsigned long)g_door_edges);
    uart_io_printf(PORT_CONSOLE, "  test: sim=%d net_off=%d fast=%d\r\n",
                   sensor_sim_active(), link_test_down(), s_fast);
}

static void send_help(void)
{
    uart_io_puts(PORT_CONSOLE,
        "Commands: GET STATUS REPORT HELP\r\n"
        "Tests:    SIM TEMP <x.x> | SIM OFF | FAULT ON|OFF | NET OFF|ON | FAST ON|OFF | HANG\r\n");
}

static void on_command(cmd_t c, int16_t arg)
{
    char a[12];
    int16_t t; uint16_t rh;
    uint32_t now = HAL_GetTick();

    switch (c) {
    case CMD_HELP:   send_help(); break;
    case CMD_STATUS: send_status(); break;
    case CMD_REPORT: queue_event(REC_REPORT); uart_io_puts(PORT_CONSOLE, "OK report queued\r\n"); break;
    case CMD_GET:    /* direct read, no filter: used for the REQ-02 accuracy test */
        if (sensor_read(&t, &rh)) { print_line("GET ", t, rh); }
        else { uart_io_puts(PORT_CONSOLE, "GET ERR sensor\r\n"); }
        break;
#if DEBUG_FAULT_INJECTION
    case CMD_SIM_TEMP:
        sensor_set_sim(true, arg);
        uart_io_printf(PORT_CONSOLE, "OK sim temp %s (next sample)\r\n", fmt_x100(a, sizeof a, arg));
        soft_timer_start(&s_sample, s_fast ? FAST_SAMPLE_PERIOD_MS : SAMPLE_PERIOD_MS, now - (s_fast ? FAST_SAMPLE_PERIOD_MS : SAMPLE_PERIOD_MS));
        break;   /* timer restarted "already expired" so the injected value is sampled at once */
    case CMD_SIM_OFF:   sensor_set_sim(false, 0);   uart_io_puts(PORT_CONSOLE, "OK sim off\r\n"); break;
    case CMD_FAULT_ON:  sensor_set_fault(true);     uart_io_puts(PORT_CONSOLE, "OK fault on\r\n"); break;
    case CMD_FAULT_OFF: sensor_set_fault(false);    uart_io_puts(PORT_CONSOLE, "OK fault off\r\n"); break;
    case CMD_NET_OFF:   link_set_test_down(true);   uart_io_puts(PORT_CONSOLE, "OK net off\r\n"); break;
    case CMD_NET_ON:    link_set_test_down(false);  uart_io_puts(PORT_CONSOLE, "OK net on\r\n"); break;
    case CMD_FAST_ON:
    case CMD_FAST_OFF:
        s_fast = (c == CMD_FAST_ON);
        window_reset();
        soft_timer_start(&s_sample, s_fast ? FAST_SAMPLE_PERIOD_MS : SAMPLE_PERIOD_MS, now);
        uart_io_printf(PORT_CONSOLE, "OK fast %s\r\n", s_fast ? "on" : "off");
        break;
    case CMD_HANG:
        uart_io_puts(PORT_CONSOLE, "HANGING (watchdog test)\r\n");
        while (1) { }                                 /* never feeds the watchdog */
#endif
    default:
        uart_io_puts(PORT_CONSOLE, "ERR cmd (type HELP)\r\n");
        break;
    }
}

void node_on_remote_command(const char *cmd)
{
    uart_io_printf(PORT_CONSOLE, "REMOTE CMD %s\r\n", cmd);
    if (strcmp(cmd, "report_now") == 0) { queue_event(REC_REPORT); }
}

/* ================= record -> JSON (data contract, docs/data_contract.md) ================= */

int node_format_record(const record_t *r, char *out, int size)
{
    char t[12], tm[12], rh[12];
    return snprintf(out, (size_t)size,
        "{\"device_id\":\"%s\",\"seq\":%lu,\"type\":\"%s\",\"timestamp\":%lu,"
        "\"temperature_c\":%s,\"temperature_max_c\":%s,\"humidity_pct\":%s,"
        "\"door_open\":%s,\"samples\":%u,\"sensor_ok\":%s,"
        "\"state\":\"%s\",\"buffered\":%s,\"queue_len\":%u,\"dropped\":%lu}",
        DEVICE_ID, (unsigned long)r->seq, node_type_name(r->type),
        (unsigned long)clock_epoch_of(r->tick),
        fmt_x100(t, sizeof t, r->t_x100), fmt_x100(tm, sizeof tm, r->tmax_x100),
        fmt_x100(rh, sizeof rh, r->rh_x100),
        r->door_open ? "true" : "false", r->n_samples,
        r->sensor_ok ? "true" : "false", k_state_name[r->state < 3 ? r->state : 0],
        r->buffered ? "true" : "false", rq_count(), (unsigned long)g_rq_dropped);
}

/* ================= public ================= */

static void probe(void)        /* longest time between two node_run() calls */
{
    static uint32_t last = 0;
    static bool started = false;
    uint32_t now = HAL_GetTick();
    if (started && (now - last) > g_max_loop_ms) { g_max_loop_ms = now - last; }
    last = now; started = true;
}

void node_init(void)
{
    uart_io_init();
    inputs_init();
    rq_init();
    sensor_init();
    link_init();
    window_reset();

    uart_io_printf(PORT_CONSOLE, "\r\nNODE %s fw %s ready (type HELP)\r\n", DEVICE_ID, FW_VERSION);
    s_wdg_reset = __HAL_RCC_GET_FLAG(RCC_FLAG_IWDGRST) != 0U;
    if (s_wdg_reset) { uart_io_puts(PORT_CONSOLE, "BOOT: reset by watchdog\r\n"); }
    __HAL_RCC_CLEAR_RESET_FLAGS();

    int16_t t; uint16_t rh;
    if (sensor_read(&t, &rh)) { s_last_t = t; s_last_rh = rh; }
    else { uart_io_puts(PORT_CONSOLE, "ERR sensor at boot\r\n"); }
    queue_event(REC_BOOT);

    soft_timer_start(&s_sample, SAMPLE_PERIOD_MS, HAL_GetTick());
    wdg_start();
}

void node_run(void)
{
    probe();
    uint32_t now = HAL_GetTick();

    int16_t arg = 0;
    cmd_t c = cmd_poll(&arg);
    if (c != CMD_NONE) { on_command(c, arg); }

    if (inputs_door_changed(now)) {
        queue_event(REC_DOOR);
        uart_io_printf(PORT_CONSOLE, "EVENT door %s\r\n", inputs_door_open() ? "OPEN" : "closed");
    }

    if (soft_timer_expired(&s_sample, HAL_GetTick())) { on_sample(); }

    link_run(HAL_GetTick());

    update_debug();
    wdg_feed();          /* only at the end of a healthy pass */
}
