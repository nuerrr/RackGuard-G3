/* node.h : interface between main.c and the application */
#ifndef NODE_H
#define NODE_H

#include <stdint.h>
#include <stdbool.h>
#include "rec_queue.h"

typedef enum { ST_NORMAL = 0, ST_ALARM, ST_FAULT } node_state_t;

void node_init(void);     /* call once in USER CODE 2 */
void node_run(void);      /* call forever in USER CODE 3 */

/* used by esp_link.c */
int         node_format_record(const record_t *r, char *out, int size);
void        node_on_remote_command(const char *cmd);
const char *node_type_name(uint8_t type);

/* Everything worth watching in one place: add "g_dbg" to Live Expressions in Debug mode.
 * Useful when no serial console is connected. */
typedef struct {
    int16_t  t_x100;          /* last temperature, 0.01 C (2430 = 24.30 C) */
    uint16_t rh_x100;         /* last humidity, 0.01 % */
    uint8_t  door_open;       /* 1 = open */
    uint8_t  leak;            /* 1 = water */
    uint8_t  sensor_ok;       /* 0 = DHT22 not answering */
    uint32_t samples;         /* +1 every 10 s */
    uint32_t sensor_errors;
    uint32_t records;         /* records created */
    uint16_t queue;           /* records waiting (grows when no ESP-01S is connected) */
    int16_t  change_t_x100;   /* temperature that caused the last state change */
    uint32_t change_tick;     /* uwTick at the last state change */

} node_debug_t;

extern volatile node_debug_t g_dbg;
extern volatile node_state_t g_state;        /* Live Expressions */
extern volatile uint32_t     g_max_loop_ms;  /* longest gap between two node_run() calls */

#endif
