/* sensor.h : the rest of the program only calls sensor_read(). It does not know whether
 * the values come from the DHT22 or from a test injection (SIM TEMP / FAULT ON).
 * Changing the sensor means rewriting sensor.c only (lab guide 3.7). */
#ifndef SENSOR_H
#define SENSOR_H

#include <stdint.h>
#include <stdbool.h>

void sensor_init(void);
bool sensor_read(int16_t *t_x100, uint16_t *rh_x100);   /* false = read failed (no answer / checksum) */

/* test hooks (console commands, only with DEBUG_FAULT_INJECTION) */
void sensor_set_fault(bool fault);                       /* FAULT ON / FAULT OFF */
void sensor_set_sim(bool on, int16_t t_x100);            /* SIM TEMP 29.5 / SIM OFF */
bool sensor_sim_active(void);

#endif
