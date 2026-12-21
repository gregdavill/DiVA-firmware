#include "i2c.h"
#include "diva.h"
#include "timing.h"

#define HALF 300u      /* cycles: 5 us, half a 100 kHz clock */

static void wait(void)
{
    uint32_t t = UPTIME + HALF;
    while ((int32_t)(UPTIME - t) < 0) {}
}

static uint32_t out = I2C_OUT_SCL(1) | I2C_OUT_SDA(1);

static void scl(int v)
{
    out = (out & ~I2C_OUT_SCL(1)) | I2C_OUT_SCL(v);
    I2C_OUT = out;
    if (v) {                           /* a device may hold it low (clock stretching) */
        uint32_t t = deadline_ms(2);
        while (!i2c_in_scl_get() && !time_after(t)) {}
    }
    wait();
}

static void sda(int v)
{
    out = (out & ~I2C_OUT_SDA(1)) | I2C_OUT_SDA(v);
    I2C_OUT = out;
}

static void start(void) { sda(1); scl(1); sda(0); wait(); scl(0); }
static void stop(void) { sda(0); scl(1); sda(1); wait(); }

static int put(uint8_t b)              /* 0: acknowledged */
{
    for (int i = 7; i >= 0; i--) {
        sda((b >> i) & 1);
        scl(1);
        scl(0);
    }
    sda(1);
    scl(1);
    int nack = (int)i2c_in_sda_get();
    scl(0);
    return nack;
}

static uint8_t get(int ack)
{
    uint8_t b = 0;
    sda(1);
    for (int i = 0; i < 8; i++) {
        scl(1);
        b = (uint8_t)(b << 1 | i2c_in_sda_get());
        scl(0);
    }
    sda(!ack);
    scl(1);
    scl(0);
    sda(1);
    return b;
}

/* The register's address: `alen` bytes (1 or 2), high first. */
static int put_reg(uint8_t dev, uint32_t reg, int alen)
{
    if (put((uint8_t)(dev << 1)))
        return -1;
    if (alen == 2 && put((uint8_t)(reg >> 8)))
        return -1;
    return put((uint8_t)reg);
}

int i2c_read_a(uint8_t dev, uint32_t reg, int alen, uint8_t *buf, uint32_t n)
{
    start();
    if (put_reg(dev, reg, alen)) {
        stop();
        return -1;
    }
    start();
    if (put((uint8_t)(dev << 1 | 1))) {
        stop();
        return -1;
    }
    for (uint32_t i = 0; i < n; i++)
        buf[i] = get(i + 1 < n);
    stop();
    return 0;
}

int i2c_write_a(uint8_t dev, uint32_t reg, int alen, const uint8_t *buf, uint32_t n)
{
    start();
    int bad = put_reg(dev, reg, alen);
    for (uint32_t i = 0; i < n && !bad; i++)
        bad = put(buf[i]);
    stop();
    return bad ? -1 : 0;
}

int i2c_read(uint8_t dev, uint8_t reg, uint8_t *buf, uint32_t n)
{
    return i2c_read_a(dev, reg, 1, buf, n);
}

int i2c_write(uint8_t dev, uint8_t reg, const uint8_t *buf, uint32_t n)
{
    return i2c_write_a(dev, reg, 1, buf, n);
}
