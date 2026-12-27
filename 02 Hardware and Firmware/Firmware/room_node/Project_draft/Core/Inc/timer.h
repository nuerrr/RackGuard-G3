/* timer.h : non-blocking millisecond timers (same as the lab guide) */
#ifndef TIMER_H
#define TIMER_H

#include <stdint.h>
#include <stdbool.h>

typedef struct { uint32_t period_ms; uint32_t last_ms; } soft_timer_t;

static inline void soft_timer_start(soft_timer_t *t, uint32_t period_ms, uint32_t now_ms)
{
    t->period_ms = period_ms;
    t->last_ms   = now_ms;
}

/* true once per period; unsigned subtraction survives the 49.7-day tick wrap */
static inline bool soft_timer_expired(soft_timer_t *t, uint32_t now_ms)
{
    if ((uint32_t)(now_ms - t->last_ms) >= t->period_ms) {
        t->last_ms += t->period_ms;          /* fixed rhythm, no drift */
        return true;
    }
    return false;
}

#endif
