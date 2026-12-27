/* board_config.h : the only file that knows which board is used.
 *
 * In CubeMX give these User Labels to the pins (same names on both boards):
 *   DOOR (input, EXTI both edges, pull-up)   LEAK (input, pull-up)
 *   ESP_RST (output, high)                   LED_NET (output)
 *   DHT (output OPEN DRAIN, pull-up, level high, speed high) = DHT22 data pin
 * CubeMX then creates DOOR_Pin, DOOR_GPIO_Port, ... in main.h.
 */
#ifndef BOARD_CONFIG_H
#define BOARD_CONFIG_H

#include "main.h"

/* 1 = Nucleo-F303RE (course board, built-in ST-Link and USB serial)
 * 0 = Blue Pill STM32F103C8T6 (needs ST-Link + a USB-TTL adapter for the console) */
#define BOARD_NUCLEO           0

extern UART_HandleTypeDef huart1;    /* ESP-01 link  : USART1 PA9 (TX) / PA10 (RX) */
extern UART_HandleTypeDef huart2;    /* PC console   : USART2 PA2 (TX) / PA3 (RX)  */

#define BOARD_ESP_UART         huart1
#define BOARD_CONSOLE_UART     huart2

#if BOARD_NUCLEO
  /* LD2 (PA5) labelled LED_NET, active high. Console = ST-Link virtual COM port. */
  #define BOARD_LED_ON_LEVEL   GPIO_PIN_SET
  #define BOARD_LED_OFF_LEVEL  GPIO_PIN_RESET
#else
  /* on-board LED PC13 labelled LED_NET, active LOW */
  #define BOARD_LED_ON_LEVEL   GPIO_PIN_RESET
  #define BOARD_LED_OFF_LEVEL  GPIO_PIN_SET
#endif

#endif /* BOARD_CONFIG_H */
