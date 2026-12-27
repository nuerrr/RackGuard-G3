/* dht22.h : DHT22 / AM2302 temperature + humidity sensor, single-wire protocol
 *
 * Pin: one GPIO labelled DHT in CubeMX, mode Output Open Drain, pull-up, level High.
 * (The red module already has a pull-up resistor on the data line.)
 *
 * Protocol (datasheet):
 *   MCU pulls the line LOW >= 1 ms, then releases it.
 *   Sensor answers 80 us LOW + 80 us HIGH, then sends 40 bits.
 *   Each bit = 50 us LOW, then HIGH for 26-28 us (bit 0) or 70 us (bit 1).
 *   Bytes: RH high, RH low, T high, T low, checksum. Values in tenths; T bit 15 = sign.
 *   The sensor needs at least 2 s between two reads.
 */
#ifndef DHT22_H
#define DHT22_H

#include <stdint.h>
#include <stdbool.h>

void dht22_init(void);                                    /* starts the DWT cycle counter */
bool dht22_read(int16_t *t_x100, uint16_t *rh_x100);      /* false = no answer / checksum error */

/* pure decoding of the 5 received bytes (tested on the PC) */
bool dht22_decode(const uint8_t b[5], int16_t *t_x100, uint16_t *rh_x100);

#endif
