#include "ring_buffer.h"

void rb_init(rb_t *rb, uint8_t *storage, uint16_t size)
{
    rb->buf = storage; rb->size = size; rb->head = 0; rb->tail = 0;
}

bool rb_put(rb_t *rb, uint8_t byte)
{
    uint16_t next = (uint16_t)((rb->head + 1U) % rb->size);
    if (next == rb->tail) { return false; }   /* full */
    rb->buf[rb->head] = byte;                 /* write the data first ... */
    rb->head = next;                          /* ... then publish it */
    return true;
}

bool rb_get(rb_t *rb, uint8_t *byte)
{
    if (rb->head == rb->tail) { return false; }
    *byte = rb->buf[rb->tail];
    rb->tail = (uint16_t)((rb->tail + 1U) % rb->size);
    return true;
}

uint16_t rb_count(const rb_t *rb)
{
    return (uint16_t)((rb->head + rb->size - rb->tail) % rb->size);
}
