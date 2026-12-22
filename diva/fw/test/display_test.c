/* The display poller against a simulated display on the DDC bus. */
#include <stdio.h>
#include <string.h>
#include "display.h"
#include "i2c.h"

static uint8_t rom[256];
static int plugged, low, size = 256, noise_every, reads, fail_at = -1, total;

int i2c_idle(int on) { return on == I2C_DDC && !low; }
int i2c_read(int on, uint8_t dev, uint8_t reg, uint8_t *b, uint32_t n)
{
    total++;
    if (on != I2C_DDC || dev != 0x50 || !plugged || low || reg + (int)n > size)
        return -1;
    if (fail_at >= 0 && fail_at-- == 0)
        plugged = 0;                        /* pulled out in the middle of a read */
    memcpy(b, rom + reg, n);
    if (noise_every && n > 1 && ++reads % noise_every == 0)
        b[3] ^= 0x10;
    return 0;
}

static void sum(uint8_t *b) { b[127] = 0; uint8_t s = 0; for (int i = 0; i < 127; i++) s += b[i]; b[127] = -s; }
static void make(int vic, const char *name)
{
    memset(rom, 0, sizeof rom);
    memset(rom + 1, 0xFF, 6);
    rom[54 + 3] = 0xFC;
    memcpy(rom + 59, name, strlen(name));
    rom[59 + strlen(name)] = '\n';
    rom[126] = 1;
    rom[128] = 2; rom[130] = 6; rom[132] = 0x41; rom[133] = (uint8_t)vic;
    sum(rom);
    sum(rom + 128);
}

static uint32_t t;
static int run(int ms)                      /* a pass of the main loop every 2 ms */
{
    int changed = 0;
    for (int i = 0; i < ms; i += 2)
        changed += display_poll(t += 2);
    return changed;
}
static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)

int main(void)
{
    CHECK(!display_start(t));                                /* nothing there at the start */
    CHECK(run(5000) == 0 && !display.present);
    make(19, "A"); plugged = 1;
    CHECK(run(1500) == 1 && display.present && display.edid.listed == 1 << MODE_720P50);
    total = 0;
    CHECK(run(30000) == 0 && total < 30 + 4 * 16);           /* left alone but for re-reads */
    plugged = 0;
    CHECK(run(3000) == 0 && !display.present);
    CHECK(display.edid.valid && !strcmp(display.edid.name, "A"));      /* kept */
    plugged = 1;
    CHECK(run(1500) == 0 && display.present);                /* the same one back */
    make(4, "B");                                            /* swapped between looks */
    CHECK(run(12000) == 1 && !strcmp(display.edid.name, "B"));
    CHECK(display.edid.listed == 1 << MODE_720P60);
    make(62, "C"); plugged = 0; run(3000); plugged = 1; fail_at = 20;
    CHECK(run(3000) == 0 && !strcmp(display.edid.name, "B"));          /* pulled during a read */
    fail_at = -1; plugged = 1;
    CHECK(run(3000) == 1 && !strcmp(display.edid.name, "C"));
    make(60, "D"); noise_every = 7;                          /* never the same twice */
    CHECK(run(40000) == 0 && !strcmp(display.edid.name, "C"));
    noise_every = 0;
    CHECK(run(12000) == 1 && !strcmp(display.edid.name, "D"));
    make(4, "E"); size = 128;                                /* its extension does not answer */
    CHECK(run(12000) == 1 && display.edid.valid && !display.edid.listed);
    size = 256; low = 1;                                     /* unpowered, holding the bus */
    total = 0;
    CHECK(run(5000) == 0 && !display.present && total == 0);
    low = 0;
    CHECK(run(3000) == 1 && display.edid.listed == 1 << MODE_720P60);
    rom[20] ^= 1; run(12000);                                /* a bad checksum, twice alike */
    CHECK(display.present && !display.edid.valid && edid_choose(&display.edid, 63) == MODE_720P60);
    make(61, "F"); t = 0xFFFFFFFFu - 3000;                   /* across the clock's wrap */
    CHECK(run(12000) == 1 && display.edid.listed == 1 << MODE_720P25);
    make(19, "G"); plugged = 0; run(3000); plugged = 1;
    CHECK(display_start(t) && display.edid.listed == 1 << MODE_720P50);
    puts(bad ? "failed" : "display: ok");
    return bad;
}
