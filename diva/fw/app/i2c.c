#include "i2c.h"
#include "diva.h"
#include "timing.h"

#define HALF 300u      /* cycles: 5 us, half a 100 kHz clock */

static void wait(void)
{
    uint32_t t = TIMER_UPTIME + HALF;
    while ((int32_t)(TIMER_UPTIME - t) < 0) {}
}

/* The board's own bus (the settings EEPROM) and the HDMI connector's DDC: their registers are
 * laid out alike. */
static struct bus {
    uint32_t out, in;       /* the registers' addresses */
    uint32_t lines;
    int stuck;              /* the clock was held low too long: do not wait for it again */
} BUS[] = {
    [I2C_BOARD] = { I2C_OUT_ADDRESS, I2C_IN_ADDRESS, I2C_OUT_SCL(1) | I2C_OUT_SDA(1), 0 },
    [I2C_DDC]   = { DDC_OUT_ADDRESS, DDC_IN_ADDRESS, I2C_OUT_SCL(1) | I2C_OUT_SDA(1), 0 },
};
static struct bus *bus = &BUS[I2C_BOARD];       /* the one in use */

static int in_scl(void) { return (REG32(bus->in) & I2C_IN_SCL_MASK) != 0; }
static int in_sda(void) { return (REG32(bus->in) & I2C_IN_SDA_MASK) != 0; }

static void scl(int v)
{
    bus->lines = (bus->lines & ~I2C_OUT_SCL(1)) | I2C_OUT_SCL(v);
    REG32(bus->out) = bus->lines;
    if (v && !bus->stuck) {            /* a device may hold it low (clock stretching) */
        uint32_t t = deadline_ms(2);
        while (!in_scl())
            if (time_after(t)) {
                bus->stuck = 1;
                break;
            }
    }
    wait();
}

static void sda(int v)
{
    bus->lines = (bus->lines & ~I2C_OUT_SDA(1)) | I2C_OUT_SDA(v);
    REG32(bus->out) = bus->lines;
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
    int nack = in_sda();
    scl(0);
    return nack;
}

static uint8_t get(int ack)
{
    uint8_t b = 0;
    sda(1);
    for (int i = 0; i < 8; i++) {
        scl(1);
        b = (uint8_t)(b << 1 | in_sda());
        scl(0);
    }
    sda(!ack);
    scl(1);
    scl(0);
    sda(1);
    return b;
}

/* Take a bus. A device stopped in the middle of sending a byte (we were restarted while reading
 * it) holds the data line low until it has been clocked on to a 1, or the byte's end: do that,
 * then end the transfer. Returns whether the bus is free. */
static int use(int on)
{
    bus = &BUS[on];
    bus->stuck = 0;
    if (in_scl() && !in_sda()) {
        sda(1);
        for (int i = 0; i < 9 && !in_sda(); i++) {
            scl(0);
            scl(1);
        }
        if (in_sda()) {             /* now, with no clock: its next bit might be a 0 */
            wait();
            sda(0);                 /* a start, which any device listens for */
            wait();
            sda(1);                 /* and a stop */
            wait();
        }
    }
    return in_scl() && in_sda();
}

int i2c_idle(int on) { return use(on); }

/* The register's address: `alen` bytes (1 or 2), high first. */
static int put_reg(uint8_t dev, uint32_t reg, int alen)
{
    if (put((uint8_t)(dev << 1)))
        return -1;
    if (alen == 2 && put((uint8_t)(reg >> 8)))
        return -1;
    return put((uint8_t)reg);
}

int i2c_read_a(int on, uint8_t dev, uint32_t reg, int alen, uint8_t *buf, uint32_t n)
{
    use(on);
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
    return bus->stuck ? -1 : 0;
}

int i2c_write_a(int on, uint8_t dev, uint32_t reg, int alen, const uint8_t *buf, uint32_t n)
{
    use(on);
    start();
    int bad = put_reg(dev, reg, alen);
    for (uint32_t i = 0; i < n && !bad; i++)
        bad = put(buf[i]);
    stop();
    return bad || bus->stuck ? -1 : 0;
}

int i2c_read(int on, uint8_t dev, uint8_t reg, uint8_t *buf, uint32_t n)
{
    return i2c_read_a(on, dev, reg, 1, buf, n);
}

int i2c_write(int on, uint8_t dev, uint8_t reg, const uint8_t *buf, uint32_t n)
{
    return i2c_write_a(on, dev, reg, 1, buf, n);
}
