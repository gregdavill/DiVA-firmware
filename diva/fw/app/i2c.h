/* The I2C bus, bit-banged (about 100 kHz) through I2cOut / I2cIn. */
#pragma once
#include <stdint.h>

/* Bytes from / to a device with one-byte register addresses. 0 on success, -1 on no ack. */
int i2c_read(uint8_t dev, uint8_t reg, uint8_t *buf, uint32_t n);
int i2c_write(uint8_t dev, uint8_t reg, const uint8_t *buf, uint32_t n);
/* The same with `alen` (1 or 2) register-address bytes, high first: EEPROMs of 32 Kbit and up
 * take two. */
int i2c_read_a(uint8_t dev, uint32_t reg, int alen, uint8_t *buf, uint32_t n);
int i2c_write_a(uint8_t dev, uint32_t reg, int alen, const uint8_t *buf, uint32_t n);
