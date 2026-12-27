/* inputs.h : door reed switch (EXTI + debounce) and leak probe (polled + confirmation) */
#ifndef INPUTS_H
#define INPUTS_H

#include <stdint.h>
#include <stdbool.h>

void inputs_init(void);
bool inputs_door_open(void);          /* debounced state */
bool inputs_leak(void);               /* confirmed state */

/* call every loop pass; each returns true once when its state has changed */
bool inputs_door_changed(uint32_t now_ms);
bool inputs_leak_changed(uint32_t now_ms);

extern volatile uint32_t g_door_edges;   /* raw EXTI edges (bounce counter, Live Expressions) */

#endif
