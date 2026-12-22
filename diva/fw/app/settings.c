#include "settings.h"
#include "console.h"
#include "i2c.h"
#include "splash.h"
#include "timing.h"

#define EEPROM        0x50
#define EEPROM_OFFSET 0x20
#define ALEN          2       /* the board's EEPROM (a 24LC32 or larger): 16-bit addresses */
#define MAGIC0 'D'
#define MAGIC1 'V'
/* 2: scaling, smoothing, output, FFC policy; 3: output 0 is Auto; 4: histogram */
#define VERSION 4
#define N_BEFORE_4 8    /* the settings then: the first ones of now */
#define LEN (3 + sizeof(struct settings) + 2)

static uint16_t crc16(const uint8_t *p, uint32_t n)
{
    uint16_t crc = 0xFFFF;
    while (n--) {
        crc ^= (uint16_t)(*p++ << 8);
        for (int i = 0; i < 8; i++)
            crc = (crc & 0x8000u) ? (uint16_t)(crc << 1 ^ 0x1021u) : (uint16_t)(crc << 1);
    }
    return crc;
}

static void pack(uint8_t *b, const struct settings *s)
{
    const uint8_t *p = (const uint8_t *)s;
    b[0] = MAGIC0;
    b[1] = MAGIC1;
    b[2] = VERSION;
    for (uint32_t i = 0; i < sizeof *s; i++)
        b[3 + i] = p[i];
    uint16_t crc = crc16(b, LEN - 2);
    b[LEN - 2] = (uint8_t)(crc >> 8);
    b[LEN - 1] = (uint8_t)crc;
}

int settings_load(struct settings *s)
{
    uint8_t b[LEN];
    if (i2c_read_a(I2C_BOARD, EEPROM, EEPROM_OFFSET, ALEN, b, LEN)) {
        EVENT_WARN("settings: no EEPROM, using the defaults");
        return -1;
    }
    uint32_t n = b[2] == VERSION ? sizeof *s : N_BEFORE_4;
    if (b[0] != MAGIC0 || b[1] != MAGIC1 || b[2] < 2 || b[2] > VERSION ||
        crc16(b, 3 + n + 2) != 0) {
        EVENT("settings: none saved, using the defaults");
        return -1;
    }
    uint8_t *p = (uint8_t *)s;
    for (uint32_t i = 0; i < n; i++)
        p[i] = b[3 + i];
    if (b[2] == 2)
        s->output++;            /* the fixed modes were numbered from 0 */
    EVENT("settings: loaded");
    return 0;
}

int settings_save(const struct settings *s)
{
    uint8_t b[LEN], back[LEN];
    pack(b, s);
    /* A byte at a time: no page boundaries to mind; each write takes the EEPROM up to 5 ms. */
    for (uint32_t i = 0; i < LEN; i++) {
        uint32_t t = deadline_ms(20);
        while (i2c_write_a(I2C_BOARD, EEPROM, EEPROM_OFFSET + i, ALEN, &b[i], 1))
            if (time_after(t)) {
                EVENT_WARN("settings: EEPROM write failed");
                return -1;
            }
    }
    uint32_t t = deadline_ms(20);
    while (i2c_read_a(I2C_BOARD, EEPROM, EEPROM_OFFSET, ALEN, back, LEN))
        if (time_after(t))
            return -1;
    for (uint32_t i = 0; i < LEN; i++)
        if (back[i] != b[i]) {
            EVENT_WARN("settings: EEPROM read back wrong");
            return -1;
        }
    EVENT("settings: saved");
    return 0;
}
