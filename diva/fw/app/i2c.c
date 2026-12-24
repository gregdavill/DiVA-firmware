#include "i2c.h"
#include "diva.h"

/* The two controllers' registers are laid out alike (rdl/blocks/i2c.rdl). */
static const uint32_t BASE[] = { [I2C_BOARD] = I2C_DIVIDER_ADDRESS, [I2C_DDC] = DDC_DIVIDER_ADDRESS };
#define TX(on) REG32(BASE[on] + (I2C_TX_ADDRESS - I2C_DIVIDER_ADDRESS))
#define RX(on) REG32(BASE[on] + (I2C_RX_ADDRESS - I2C_DIVIDER_ADDRESS))

#define START I2C_TX_START(1)
#define STOP  I2C_TX_STOP(1)
#define LINES (I2C_RX_SCL_MASK | I2C_RX_SDA_MASK)

static uint32_t wait(int on)
{
    uint32_t rx;
    while ((rx = RX(on)) & I2C_RX_BUSY_MASK) {}
    return rx;
}

static uint32_t transfer(int on, uint32_t tx)
{
    TX(on) = tx;
    return wait(on);
}

/* 0: acknowledged. If not, the bus has been let go. */
static int put(int on, uint32_t b, uint32_t flags)
{
    uint32_t rx = transfer(on, b | I2C_TX_XFER(1) | flags);
    if (!(rx & I2C_RX_TIMEOUT_MASK) && (rx & I2C_RX_ACK_MASK))
        return 0;
    if (rx & I2C_RX_HELD_MASK)
        transfer(on, STOP);
    return -1;
}

/* Take a bus. We may have been restarted in the middle of using it: end that transfer, and free
 * the data line if the target was sending a byte and holds it low. Returns whether the bus is
 * free. */
static int use(int on)
{
    uint32_t rx = wait(on);
    if (rx & I2C_RX_HELD_MASK)
        rx = transfer(on, STOP);
    if ((rx & LINES) == I2C_RX_SCL_MASK)
        rx = transfer(on, I2C_TX_CLEAR(1));
    return (rx & LINES) == LINES;
}

int i2c_idle(int on) { return use(on); }

/* The register's address: `alen` bytes (1 or 2), high first. */
static int put_reg(int on, uint8_t dev, uint32_t reg, int alen)
{
    if (put(on, (uint32_t)dev << 1, START))
        return -1;
    if (alen == 2 && put(on, reg >> 8 & 0xFFu, 0))
        return -1;
    return put(on, reg & 0xFFu, 0);
}

int i2c_read_a(int on, uint8_t dev, uint32_t reg, int alen, uint8_t *buf, uint32_t n)
{
    use(on);
    if (put_reg(on, dev, reg, alen) || put(on, (uint32_t)dev << 1 | 1u, START))
        return -1;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t rx = transfer(on, 0xFFu | I2C_TX_XFER(1) | (i + 1 < n ? I2C_TX_ACK(1) : STOP));
        if (rx & I2C_RX_TIMEOUT_MASK)
            return -1;
        buf[i] = (uint8_t)(rx & I2C_RX_DATA_MASK);
    }
    return 0;
}

int i2c_write_a(int on, uint8_t dev, uint32_t reg, int alen, const uint8_t *buf, uint32_t n)
{
    use(on);
    if (put_reg(on, dev, reg, alen))
        return -1;
    for (uint32_t i = 0; i < n; i++)
        if (put(on, buf[i], 0))
            return -1;
    return transfer(on, STOP) & I2C_RX_TIMEOUT_MASK ? -1 : 0;
}

int i2c_read(int on, uint8_t dev, uint8_t reg, uint8_t *buf, uint32_t n)
{
    return i2c_read_a(on, dev, reg, 1, buf, n);
}

int i2c_write(int on, uint8_t dev, uint8_t reg, const uint8_t *buf, uint32_t n)
{
    return i2c_write_a(on, dev, reg, 1, buf, n);
}
