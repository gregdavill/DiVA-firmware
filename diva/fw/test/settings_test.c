/* The settings in the EEPROM: saved and loaded, and the saves of older firmware. */
#include <stdio.h>
#include <string.h>
#include "diva.h"
#include "i2c.h"
#include "settings.h"

static uint8_t rom[256];
static volatile uint32_t uptime;
volatile uint32_t *sim_reg(uint32_t a) { (void)a; uptime += 1000; return &uptime; }
void splash_print(const char *f, ...) { (void)f; }
void splash_warn(const char *f, ...) { (void)f; }
int i2c_read_a(int on, uint8_t dev, uint32_t reg, int alen, uint8_t *b, uint32_t n)
{
    (void)on; (void)dev; (void)alen; memcpy(b, rom + reg, n); return 0;
}
int i2c_write_a(int on, uint8_t dev, uint32_t reg, int alen, const uint8_t *b, uint32_t n)
{
    (void)on; (void)dev; (void)alen; memcpy(rom + reg, b, n); return 0;
}

static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)

static void old_save(uint8_t version, const uint8_t *v, int n)  /* as that firmware wrote it */
{
    uint8_t *b = rom + 0x20;
    b[0] = 'D'; b[1] = 'V'; b[2] = version;
    memcpy(b + 3, v, (size_t)n);
    uint16_t crc = 0xFFFF;
    for (int i = 0; i < 3 + n; i++) {
        crc ^= (uint16_t)(b[i] << 8);
        for (int k = 0; k < 8; k++) crc = (uint16_t)(crc & 0x8000 ? crc << 1 ^ 0x1021 : crc << 1);
    }
    b[3 + n] = (uint8_t)(crc >> 8); b[4 + n] = (uint8_t)crc;
}

int main(void)
{
    struct settings s = { .histogram = 1 }, t;
    memset(rom, 0xFF, sizeof rom);
    CHECK(settings_load(&s) == -1 && s.histogram == 1);
    static const uint8_t OLD[8] = { 6, 1, 3, 1, 2, 1, 4, 7 };
    old_save(3, OLD, 8);
    CHECK(settings_load(&s) == 0 && !memcmp(&s, OLD, 8) && s.histogram == 1);   /* left as it was */
    old_save(2, OLD, 8);
    CHECK(settings_load(&s) == 0 && s.output == 5 && s.ffc == 7);
    s.histogram = 1; s.palette = 9;
    CHECK(settings_save(&s) == 0);
    memset(&t, 0, sizeof t);
    CHECK(settings_load(&t) == 0 && !memcmp(&s, &t, sizeof s));
    for (int i = 0x20; i < 0x20 + 5 + (int)sizeof s; i++) {     /* any byte wrong: none of it */
        rom[i] ^= 1;
        CHECK(settings_load(&t) == -1);
        rom[i] ^= 1;
    }
    CHECK(rom[0x1F] == 0xFF && rom[0x20 + 5 + sizeof s] == 0xFF);
    printf("settings: %s\n", bad ? "FAILED" : "ok");
    return bad;
}
