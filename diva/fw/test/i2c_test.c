/* The I2C master against a 256-byte memory at 0x50 (one address byte), on the DDC bus's pins,
 * which can be left in the middle of sending a byte. */
#include <stdio.h>
#include <string.h>
#include "diva.h"
#include "i2c.h"

static uint8_t rom[256];
static volatile uint32_t out = 3, in = 3, uptime, other = 3;
static int scl = 1, sda = 1;            /* the master's lines, as last seen */
/* The device: its line, and what it is doing. */
static enum { IDLE, ADDR, REG, WRITE, SEND, WAIT_ACK } st;
static int pull, bits, shift, reg, reading, forever, clocks;

static void device(void)
{
    int c = out & 1, d = out >> 1 & 1;
    if (forever) { pull = 1; if (c && !scl) clocks++; scl = c; sda = d; return; }
    if (scl && c && !pull && sda != d) {        /* start or stop */
        st = d ? IDLE : ADDR;
        bits = shift = 0;
    } else if (c && !scl) {                     /* rising: a bit in */
        clocks++;
        int line = d && !pull;
        if (st == ADDR || st == REG || st == WRITE) {
            if (bits < 8) shift = shift << 1 | line;
            bits++;
        } else if (st == SEND) {
            bits++;
        } else if (st == WAIT_ACK) {
            if (line) st = IDLE;                /* not acknowledged: done */
            bits = 9;
        }
    } else if (!c && scl) {                     /* falling: the next bit out */
        if (st == ADDR || st == REG || st == WRITE) {
            if (bits == 8) {
                pull = 1;
                if (st == ADDR && shift >> 1 != 0x50) { pull = 0; st = IDLE; }
            } else if (bits == 9) {
                pull = 0;
                if (st == ADDR) { reading = shift & 1; st = reading ? SEND : REG; }
                else if (st == REG) { reg = shift; st = WRITE; }
                bits = shift = 0;
            }
        }
        if (st == WAIT_ACK && bits == 9) { st = SEND; bits = 0; reg = (reg + 1) & 255; }
        if (st == SEND) {
            if (bits == 8) { pull = 0; st = WAIT_ACK; }
            else pull = !(rom[reg] >> (7 - bits) & 1);
        }
        if (st == IDLE) pull = 0;
    }
    scl = c;
    sda = d;
}

volatile uint32_t *sim_reg(uint32_t a)
{
    device();
    if (a == DDC_OUT_ADDRESS) return &out;
    if (a == DDC_IN_ADDRESS) { in = (out & 1) | (uint32_t)((out >> 1 & 1) && !pull) << 1; return &in; }
    if (a == TIMER_UPTIME_ADDRESS) { uptime += 100; return &uptime; }
    return &other;
}

static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)

int main(void)
{
    uint8_t b[16];
    for (int i = 0; i < 256; i++) rom[i] = (uint8_t)(i * 7);
    CHECK(i2c_idle(I2C_DDC) && clocks == 0);            /* a free bus is left alone */
    CHECK(i2c_read(I2C_DDC, 0x50, 32, b, 16) == 0 && !memcmp(b, rom + 32, 16));
    CHECK(i2c_read(I2C_DDC, 0x51, 0, b, 1) == -1);      /* nobody there */
    CHECK(i2c_idle(I2C_DDC));

    /* Stopped after each bit of a byte, of several values: freed, and then read rightly. */
    int held = 0;
    for (int v = 0; v < 4; v++)
        for (int at = 0; at < 8; at++) {
            static const uint8_t VALUES[] = { 0x00, 0x01, 0x80, 0x5A };
            rom[9] = VALUES[v];
            out = 3; device();
            st = SEND; reg = 9; bits = at; scl = 1; sda = 1;
            pull = !(rom[9] >> (7 - at) & 1);
            held += pull;
            CHECK(i2c_read(I2C_DDC, 0x50, 8, b, 4) == 0 && !memcmp(b, rom + 8, 4));
            CHECK(i2c_idle(I2C_DDC));
        }
    CHECK(held > 20);

    forever = 1;                        /* a short: given up on, and never a wrong "free" */
    clocks = 0;
    CHECK(!i2c_idle(I2C_DDC) && clocks <= 9);
    printf("i2c: %s\n", bad ? "FAILED" : "ok");
    return bad;
}
