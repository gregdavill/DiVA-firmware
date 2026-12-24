/* The two I2C buses (100 kHz), each with a controller in the gateware: the board's own and the HDMI
 * connector's DDC. `on` is which. */
#pragma once
#include <stdint.h>

enum { I2C_BOARD, I2C_DDC };

/* Whether both lines are high, as they are with nothing going on (and a target powered). */
int i2c_idle(int on);

/* Bytes from / to a target with one-byte register addresses. 0 on success, -1 on no
 * ack or a clock held low. */
int i2c_read(int on, uint8_t dev, uint8_t reg, uint8_t *buf, uint32_t n);
int i2c_write(int on, uint8_t dev, uint8_t reg, const uint8_t *buf, uint32_t n);
/* The same with `alen` (1 or 2) register-address bytes, high first: EEPROMs of 32 Kbit and up
 * take two. */
int i2c_read_a(int on, uint8_t dev, uint32_t reg, int alen, uint8_t *buf, uint32_t n);
int i2c_write_a(int on, uint8_t dev, uint32_t reg, int alen, const uint8_t *buf, uint32_t n);
