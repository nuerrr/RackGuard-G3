#include "uart_io.h"
#include "app_config.h"
#include "board_config.h"
#include "ring_buffer.h"
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

volatile uint32_t g_uart_overruns = 0;
volatile uint32_t g_rx_dropped    = 0;

static UART_HandleTypeDef *const s_huart[PORT_COUNT] = { &BOARD_CONSOLE_UART, &BOARD_ESP_UART };
static uint8_t s_storage[PORT_COUNT][RX_STORAGE_SIZE];
static rb_t    s_rb[PORT_COUNT];
static uint8_t s_rx_byte[PORT_COUNT];        /* the one byte HAL receives into */

static int port_of(UART_HandleTypeDef *h)
{
    for (int p = 0; p < PORT_COUNT; p++) { if (h == s_huart[p]) { return p; } }
    return -1;
}

void uart_io_init(void)
{
    for (int p = 0; p < PORT_COUNT; p++) {
        rb_init(&s_rb[p], s_storage[p], RX_STORAGE_SIZE);
        HAL_UART_Receive_IT(s_huart[p], &s_rx_byte[p], 1);   /* arm the interrupt receive */
    }
}

bool uart_io_read(port_t p, uint8_t *byte) { return rb_get(&s_rb[p], byte); }

void uart_io_puts(port_t p, const char *s)
{
    HAL_UART_Transmit(s_huart[p], (uint8_t *)s, (uint16_t)strlen(s), 200);
}

void uart_io_printf(port_t p, const char *fmt, ...)
{
    char buf[TX_LINE_MAX];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (n > 0) {
        if (n > (int)sizeof buf - 1) { n = (int)sizeof buf - 1; }
        HAL_UART_Transmit(s_huart[p], (uint8_t *)buf, (uint16_t)n, 200);
    }
}

bool uart_io_get_line(port_t p, line_reader_t *lr, char *out, uint16_t out_size)
{
    uint8_t c;
    while (uart_io_read(p, &c)) {
        if (c == '\r' || c == '\n') {
            if (lr->idx > 0) {                         /* ignore empty lines (CR+LF) */
                lr->buf[lr->idx] = '\0';
                strncpy(out, lr->buf, out_size - 1U);
                out[out_size - 1U] = '\0';
                lr->idx = 0;
                return true;                           /* one line per call */
            }
        } else if (lr->idx < sizeof(lr->buf) - 1U) {
            lr->buf[lr->idx++] = (char)c;
        }
        /* line too long: extra characters are dropped until the newline */
    }
    return false;
}

/* ---- HAL callbacks (USART1 and USART2 interrupts) ---- */
void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
    int p = port_of(huart);
    if (p < 0) { return; }
    if (!rb_put(&s_rb[p], s_rx_byte[p])) { g_rx_dropped++; }
    HAL_UART_Receive_IT(huart, &s_rx_byte[p], 1);       /* re-arm for the next byte */
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart)
{
    int p = port_of(huart);
    if (p < 0) { return; }
    if (huart->ErrorCode & HAL_UART_ERROR_ORE) { g_uart_overruns++; }
    HAL_UART_Receive_IT(huart, &s_rx_byte[p], 1);       /* HAL stops after an error: restart */
}
