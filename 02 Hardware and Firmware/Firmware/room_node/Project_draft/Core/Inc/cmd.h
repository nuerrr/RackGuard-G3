/* cmd.h : console commands (PC terminal, 115200 8N1, lines ending with Enter) */
#ifndef CMD_H
#define CMD_H

#include <stdint.h>

typedef enum {
    CMD_NONE = 0,
    CMD_HELP,        /* HELP            list commands */
    CMD_GET,         /* GET             read the sensors now and print one line (REQ-02) */
    CMD_STATUS,      /* STATUS          statistics */
    CMD_REPORT,      /* REPORT          publish a report record now */
    CMD_SIM_TEMP,    /* SIM TEMP 29.5   inject a temperature (REQ-01 breach without heating) */
    CMD_SIM_OFF,     /* SIM OFF         back to the real DHT22 */
    CMD_FAULT_ON,    /* FAULT ON        pretend the DHT22 is broken */
    CMD_FAULT_OFF,   /* FAULT OFF */
    CMD_NET_OFF,     /* NET OFF         pretend the network is down (REQ-03) */
    CMD_NET_ON,      /* NET ON          network back -> backfill (REQ-04) */
    CMD_FAST_ON,     /* FAST ON         1 s samples, 1 record per sample (compressed-time tests) */
    CMD_FAST_OFF,    /* FAST OFF */
    CMD_HANG,        /* HANG            freeze the loop to prove the watchdog */
    CMD_UNKNOWN
} cmd_t;

/* returns a command when a full console line has arrived; *arg_x100 gets the number of
 * "SIM TEMP <value>" in hundredths of a degree */
cmd_t cmd_poll(int16_t *arg_x100);

#endif
