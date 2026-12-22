#include "display.h"
#include "console.h"
#include "i2c.h"

#define EDID_ADDR 0x50
#define CHUNK     16u
#define LOOK_MS   1000u     /* between looks for a display */
#define REREAD_MS 10000u    /* a display swapped between looks is found by reading again */

struct display display;
static uint8_t cur[256], buf[256];      /* the EDID we have; the one being read */
static uint32_t cur_len, len, pos, look_ms, read_ms;
static int reading, second, misses, looked;

static int differs(const uint8_t *a, const uint8_t *b, uint32_t n)
{
    while (n--)
        if (*a++ != *b++)
            return 1;
    return 0;
}

static void look(uint32_t now)
{
    uint8_t b;
    looked = 1;
    look_ms = now;
    if (!i2c_idle(I2C_DDC) || i2c_read(I2C_DDC, EDID_ADDR, 0, &b, 1)) {
        if (misses < 2 && ++misses == 2 && display.present) {   /* (once can be bad luck) */
            display.present = 0;
            LOG("display: gone\n");
        }
        return;
    }
    misses = 0;
    if (!display.present || now - read_ms >= REREAD_MS) {
        reading = 1;
        second = 0;
        pos = 0;
        len = 128;
    }
}

int display_poll(uint32_t now)
{
    if (!reading) {
        if (!looked || now - look_ms >= LOOK_MS)
            look(now);
        return 0;
    }
    uint8_t b[CHUNK];
    if (i2c_read(I2C_DDC, EDID_ADDR, (uint8_t)pos, b, CHUNK)) {
        if (second || pos != 128) {
            reading = 0;                /* try again at the next look */
            return 0;
        }
        len = 128;                      /* an extension promised but not there */
    } else {
        if (second && differs(b, buf + pos, CHUNK)) {
            reading = 0;
            return 0;
        }
        for (uint32_t i = 0; i < CHUNK; i++)
            buf[pos + i] = b[i];
        pos += CHUNK;
        if (pos == 128 && !second && buf[126])
            len = 256;                  /* the first extension; more need the segment pointer */
    }
    if (pos < len)
        return 0;
    int changed = len != cur_len || differs(buf, cur, len);
    if (changed && !second) {           /* new: only if it reads the same again */
        second = 1;
        pos = 0;
        return 0;
    }
    reading = 0;
    read_ms = now;
    if (!display.present || changed) {
        display.present = 1;
        for (uint32_t i = 0; i < len; i++)
            cur[i] = buf[i];
        cur_len = len;
        edid_parse(cur, cur_len, &display.edid);
        LOG("display: EDID %s, modes %x, preferred %d\n", display.edid.valid ? "read" : "bad",
            display.edid.listed, display.edid.preferred);
    }
    return changed;
}

int display_start(uint32_t now)
{
    int changed = 0;
    look(now);
    while (reading)
        changed |= display_poll(now);
    return changed;
}
