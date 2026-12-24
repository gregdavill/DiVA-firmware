/* The I2C driver against a 256-byte memory at 0x50 (one address byte), behind the DDC controller's
 * registers. The bus itself is blocks/test/test_i2c_controller.py's. */
#include <stdio.h>
#include <string.h>
#include "diva.h"
#include "i2c.h"

#define NONE 0xFFFFFFFFu
static uint8_t rom[256];
static volatile uint32_t tx = NONE, rx, other;
static enum { IDLE, ADDR, REG, WRITE, SEND } st;
static int reg, busy, transfers, clears, starts, stops;
static int held, sda = 1, scl = 1, stuck;       /* SCL by the controller; the lines; SCL by a target */
static uint32_t result;

static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)

static void run(uint32_t t)
{
    CHECK(!busy);
    transfers++;
    busy = 3;
    result = 0;
    if (stuck) { result = I2C_RX_TIMEOUT_MASK; held = 0; scl = 0; return; }
    if (t & I2C_TX_CLEAR(1)) {
        CHECK(!held && !sda);
        clears++;
        if (st == SEND) { sda = 1; st = IDLE; }
        return;
    }
    if (t & I2C_TX_START(1)) { CHECK(sda); st = ADDR; starts++; }
    if (t & I2C_TX_XFER(1)) {
        uint32_t d = t & 0xFF;
        int ack = 1;
        CHECK(st != IDLE);
        switch (st) {
        case ADDR:
            ack = d >> 1 == 0x50;
            st = !ack ? IDLE : d & 1 ? SEND : REG;
            break;
        case REG: reg = (int)d; st = WRITE; break;
        case WRITE: rom[reg] = (uint8_t)d; reg = (reg + 1) & 255; break;
        case SEND:
            CHECK(d == 0xFF);
            d = rom[reg];
            reg = (reg + 1) & 255;
            ack = (t & I2C_TX_ACK(1)) != 0;
            if (!ack) st = IDLE;
            break;
        case IDLE: ack = 0; break;
        }
        result = d | (ack ? I2C_RX_ACK_MASK : 0);
    }
    held = 1;
    if (t & I2C_TX_STOP(1)) {
        stops++;
        held = 0;
        if (st == SEND) sda = 0;            /* it is still sending, a 0: this did not end it */
        else st = IDLE;
    }
}

volatile uint32_t *sim_reg(uint32_t a)
{
    if (tx != NONE) {                       /* written since the last access */
        run(tx);
        tx = NONE;
    }
    if (a == DDC_TX_ADDRESS) return &tx;
    if (a == DDC_RX_ADDRESS) {
        if (busy) { busy--; rx = I2C_RX_BUSY_MASK | 0xEE; return &rx; }
        rx = result | (held ? I2C_RX_HELD_MASK : 0) | (scl && !held ? I2C_RX_SCL_MASK : 0)
           | (sda ? I2C_RX_SDA_MASK : 0);
        return &rx;
    }
    CHECK(!"another register");
    return &other;
}

int main(void)
{
    uint8_t b[16];
    static const uint8_t NEW[] = { 0xA5, 0x5A, 0xFF };
    for (int i = 0; i < 256; i++) rom[i] = (uint8_t)(i * 7);
    CHECK(i2c_idle(I2C_DDC) && transfers == 0);         /* a free bus is left alone */
    CHECK(i2c_read(I2C_DDC, 0x50, 32, b, 16) == 0 && !memcmp(b, rom + 32, 16));
    CHECK(starts == 2 && stops == 1 && !held && st == IDLE);
    CHECK(i2c_read(I2C_DDC, 0x51, 0, b, 1) == -1);      /* nobody there */
    CHECK(i2c_write(I2C_DDC, 0x51, 0, b, 1) == -1);
    CHECK(stops == 3 && i2c_idle(I2C_DDC));
    CHECK(i2c_write(I2C_DDC, 0x50, 40, NEW, 3) == 0 && !memcmp(NEW, rom + 40, 3));
    CHECK(stops == 4 && !held && rom[43] == (uint8_t)(43 * 7));

    /* Restarted while a target was sending: a byte still under way, the clock held after one, or
     * the controller's lines let go. */
    for (int how = 0; how < 3; how++) {
        clears = 0;
        st = SEND; reg = 9;
        held = how < 2; busy = how == 0 ? 3 : 0; sda = how < 2;
        CHECK(i2c_read(I2C_DDC, 0x50, 8, b, 4) == 0 && !memcmp(b, rom + 8, 4));
        CHECK(clears == 1 && i2c_idle(I2C_DDC));
    }

    sda = 0;                            /* a short: given up on, and never a wrong "free" */
    CHECK(!i2c_idle(I2C_DDC));
    sda = 1;
    stuck = 1;                          /* the clock held low: one time-out, not one a byte */
    transfers = 0;
    CHECK(i2c_read(I2C_DDC, 0x50, 0, b, 16) == -1 && transfers == 1);
    CHECK(!i2c_idle(I2C_DDC) && transfers == 1);
    printf("i2c: %s\n", bad ? "FAILED" : "ok");
    return bad;
}
