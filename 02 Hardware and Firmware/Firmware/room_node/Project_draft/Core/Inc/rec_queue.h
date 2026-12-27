/* rec_queue.h : FIFO of telemetry records. Every record goes through it, so the same
 * queue is the outgoing queue when online and the offline buffer when the network is down. */
#ifndef REC_QUEUE_H
#define REC_QUEUE_H

#include <stdint.h>
#include <stdbool.h>

typedef enum {
    REC_PERIODIC = 0,  /* 60 s summary (NORMAL) */
    REC_ALARM,         /* one per sample while in ALARM (faster reporting) */
    REC_DOOR,          /* door changed */
    REC_LEAK,          /* leak changed */
    REC_TEMP,          /* entered or left ALARM */
    REC_FAULT,         /* entered or left FAULT */
    REC_BOOT,          /* node started */
    REC_REPORT,        /* on-demand (REPORT / report_now) */
    REC_TYPE_COUNT
} rec_type_t;

typedef struct {
    uint32_t seq;            /* message counter (restarts at 1 on reset) */
    uint32_t tick;           /* HAL tick (ms) when created; converted to Unix time when sent */
    int16_t  t_x100;         /* mean temperature, 0.01 C */
    int16_t  tmax_x100;      /* max temperature in the window */
    uint16_t rh_x100;        /* mean humidity, 0.01 % */
    uint8_t  type;           /* rec_type_t */
    uint8_t  state;          /* node state when created */
    uint8_t  n_samples;
    uint8_t  door_open;
    uint8_t  leak;
    uint8_t  sensor_ok;
    uint8_t  buffered;       /* 1 = waited in the queue because the link was down */
} record_t;

void      rq_init(void);
void      rq_push(const record_t *r);     /* full: the oldest record is dropped and counted */
record_t *rq_peek(void);                  /* oldest record, NULL if empty */
void      rq_pop(void);
uint16_t  rq_count(void);
void      rq_mark_all_buffered(void);     /* called when the link goes down */

extern volatile uint32_t g_rq_dropped;    /* records lost to overflow (must stay 0 for REQ-03) */
extern volatile uint16_t g_rq_max;        /* highest fill level seen */

#endif
