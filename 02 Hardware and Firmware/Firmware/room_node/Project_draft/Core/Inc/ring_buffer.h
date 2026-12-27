/* ring_buffer.h : byte FIFO filled by the UART interrupt (same design as the lab guide) */
#ifndef RING_BUFFER_H
#define RING_BUFFER_H

#include <stdint.h>
#include <stdbool.h>

typedef struct {
    uint8_t           *buf;
    uint16_t           size;   /* usable capacity is size - 1 */
    volatile uint16_t  head;   /* written only by the ISR (producer) */
    volatile uint16_t  tail;   /* written only by the main loop (consumer) */
} rb_t;

void     rb_init(rb_t *rb, uint8_t *storage, uint16_t size);
bool     rb_put(rb_t *rb, uint8_t byte);
bool     rb_get(rb_t *rb, uint8_t *byte);
uint16_t rb_count(const rb_t *rb);

#endif
