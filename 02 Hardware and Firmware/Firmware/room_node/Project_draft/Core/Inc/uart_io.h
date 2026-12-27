/* uart_io.h : two UART ports, interrupt receive into ring buffers, blocking transmit
 *   PORT_CONSOLE = PC terminal (test commands + trace log)
 *   PORT_ESP     = ESP-01 Wi-Fi/MQTT bridge
 */
#ifndef UART_IO_H
#define UART_IO_H

#include <stdint.h>
#include <stdbool.h>

typedef enum { PORT_CONSOLE = 0, PORT_ESP = 1, PORT_COUNT } port_t;

void uart_io_init(void);
bool uart_io_read(port_t p, uint8_t *byte);           /* non-blocking: false if no byte */
void uart_io_puts(port_t p, const char *s);           /* blocking transmit */
void uart_io_printf(port_t p, const char *fmt, ...);  /* %d %u %ld %lu %s only, no float */

/* line assembly: returns true when a full line (without CR/LF) is in out */
typedef struct { char buf[64]; uint16_t idx; } line_reader_t;
bool uart_io_get_line(port_t p, line_reader_t *lr, char *out, uint16_t out_size);

extern volatile uint32_t g_uart_overruns;   /* bytes the hardware lost  (Live Expressions) */
extern volatile uint32_t g_rx_dropped;      /* bytes the ring buffer lost */

#endif
