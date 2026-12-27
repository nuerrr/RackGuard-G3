#include "rec_queue.h"
#include "app_config.h"

volatile uint32_t g_rq_dropped = 0;
volatile uint16_t g_rq_max = 0;

static record_t s_buf[REC_CAPACITY];
static uint16_t s_head, s_tail, s_count;

void rq_init(void) { s_head = s_tail = s_count = 0; }

void rq_push(const record_t *r)
{
    if (s_count == REC_CAPACITY) {                 /* full: drop the oldest */
        s_tail = (uint16_t)((s_tail + 1U) % REC_CAPACITY);
        s_count--;
        g_rq_dropped++;
    }
    s_buf[s_head] = *r;
    s_head = (uint16_t)((s_head + 1U) % REC_CAPACITY);
    s_count++;
    if (s_count > g_rq_max) { g_rq_max = s_count; }
}

record_t *rq_peek(void) { return s_count ? &s_buf[s_tail] : 0; }

void rq_pop(void)
{
    if (!s_count) { return; }
    s_tail = (uint16_t)((s_tail + 1U) % REC_CAPACITY);
    s_count--;
}

uint16_t rq_count(void) { return s_count; }

void rq_mark_all_buffered(void)
{
    for (uint16_t i = 0, k = s_tail; i < s_count; i++, k = (uint16_t)((k + 1U) % REC_CAPACITY)) {
        s_buf[k].buffered = 1;
    }
}
