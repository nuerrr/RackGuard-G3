/* esp_link.h : the network link to the ESP-01, as its own state machine
 * (lab guide section 9: "a second state machine for the network link").
 *
 *   OFFLINE --(every 15 s: PING)--> PROBING --PONG 1--> ONLINE --PUB--> WAIT_ACK
 *      ^                               |                  ^               |
 *      +---- PONG 0 / timeout ---------+                  +---- OK <seq> -+
 *      +------------------------- FAIL / timeout ------------------------+
 */
#ifndef ESP_LINK_H
#define ESP_LINK_H

#include <stdint.h>
#include <stdbool.h>

typedef enum { LINK_OFFLINE = 0, LINK_PROBING, LINK_ONLINE, LINK_WAIT_ACK } link_state_t;

typedef struct {
    uint32_t published;        /* records acknowledged by the ESP-01 */
    uint32_t publish_fail;     /* FAIL answers */
    uint32_t timeouts;         /* no answer within ACK_TIMEOUT_MS */
    uint32_t esp_resets;       /* hardware resets through ESP_RST */
    uint32_t link_drops;       /* ONLINE -> OFFLINE transitions */
    uint32_t last_backfill_n;  /* records sent in the last backfill */
    uint32_t last_backfill_ms; /* time from reconnection to empty queue (REQ-04) */
} link_stats_t;

extern volatile link_state_t g_link;      /* Live Expressions */
extern link_stats_t          g_link_stats;

void link_init(void);
void link_run(uint32_t now_ms);           /* call every loop pass */
bool link_is_online(void);
const char *link_state_name(void);
void link_set_test_down(bool down);       /* NET OFF / NET ON test hook */
bool link_test_down(void);

/* time from NTP (TIME lines from the ESP-01) */
bool     clock_valid(void);
uint32_t clock_epoch_of(uint32_t tick_ms);   /* Unix time of a HAL tick, 0 if never synced */

#endif
