#include "edid.h"

static int sums_to_0(const uint8_t *b)
{
    uint8_t s = 0;
    for (int i = 0; i < 128; i++)
        s = (uint8_t)(s + b[i]);
    return s == 0;
}

/* The MODE_ of an 18-byte detailed timing, by its size and its rate to within half a hertz; -1
 * if it is not one of ours, or is not a timing but a descriptor. */
static int detailed(const uint8_t *d)
{
    static const struct { uint16_t w, h; uint8_t hz; } SIZE[N_MODES] = {
        { 1280, 720, 60 }, { 1280, 720, 50 }, { 1280, 720, 30 }, { 1280, 720, 25 },
        { 1280, 720, 24 }, { 800, 600, 60 }, { 1920, 1080, 30 }, { 1920, 1080, 24 },
    };
    uint32_t clk = (d[0] | (uint32_t)d[1] << 8) * 10000u;
    uint32_t h = d[2] | (d[4] & 0xF0u) << 4, hb = d[3] | (d[4] & 0x0Fu) << 8;
    uint32_t v = d[5] | (d[7] & 0xF0u) << 4, vb = d[6] | (d[7] & 0x0Fu) << 8;
    uint32_t total = (h + hb) * (v + vb);
    if (!clk || !total || (d[17] & 0x80))        /* (0x80: interlaced) */
        return -1;
    for (int m = 0; m < N_MODES; m++) {
        uint32_t want = SIZE[m].hz * total, off = clk > want ? clk - want : want - clk;
        if (h == SIZE[m].w && v == SIZE[m].h && off <= total / 2)
            return m;
    }
    return -1;
}

static void list(struct edid *e, int mode)
{
    if (mode >= 0)
        e->listed |= (uint8_t)(1u << mode);
}

static int vic_mode(uint8_t b)
{
    if (b >= 129 && b <= 192)                    /* bit 7: a native mode, for VICs to 64 */
        b &= 0x7F;
    switch (b) {
    case 4:  return MODE_720P60;
    case 19: return MODE_720P50;
    case 62: return MODE_720P30;
    case 61: return MODE_720P25;
    case 60: return MODE_720P24;
    case 34: return MODE_1080P30;
    case 32: return MODE_1080P24;
    }
    return -1;
}

static void extension(const uint8_t *x, struct edid *e)
{
    uint32_t end = x[2];                         /* where its detailed timings start */
    if (x[0] != 2 || end > 127 || !sums_to_0(x))
        return;
    for (uint32_t i = 4; i < end;) {             /* the data blocks */
        uint32_t n = x[i] & 31u;
        if (i + 1 + n > end)
            break;
        if (x[i] >> 5 == 2)                      /* video */
            for (uint32_t k = 1; k <= n; k++)
                list(e, vic_mode(x[i + k]));
        i += 1 + n;
    }
    for (uint32_t i = end; end >= 4 && i + 18 <= 127 && (x[i] | x[i + 1]); i += 18)
        list(e, detailed(x + i));
}

int edid_parse(const uint8_t *b, uint32_t len, struct edid *e)
{
    *e = (struct edid){ .preferred = -1 };
    if (len < 128 || !sums_to_0(b))
        return 0;
    for (int i = 0; i < 8; i++)
        if (b[i] != (i == 0 || i == 7 ? 0x00 : 0xFF))
            return 0;
    e->valid = 1;
    if (b[35] & 1)                               /* established: 800x600 at 60 */
        list(e, MODE_800X600);
    for (int i = 38; i < 54; i += 2) {           /* standard: width / 8 - 31, aspect and rate */
        if (b[i] == 0x81 && b[i + 1] == 0xC0)
            list(e, MODE_720P60);
        if (b[i] == 0x45 && b[i + 1] == 0x40)
            list(e, MODE_800X600);
    }
    e->preferred = (int8_t)detailed(b + 54);
    for (int i = 54; i < 126; i += 18) {
        const uint8_t *d = b + i;
        if (d[0] | d[1]) {
            list(e, detailed(d));
        } else if (d[3] == 0xFC) {               /* the name, ended by a newline */
            int n = 0;
            while (n < 13 && d[5 + n] != '\n') {
                e->name[n] = d[5 + n] >= ' ' && d[5 + n] < 0x7F ? (char)d[5 + n] : '?';
                n++;
            }
            while (n && e->name[n - 1] == ' ')
                n--;
            e->name[n] = 0;
        }
    }
    if (b[126] && len >= 256)
        extension(b + 128, e);
    return 1;
}

int edid_choose(const struct edid *e, uint32_t can)
{
    static const uint8_t MERIT[N_MODES] = { MODE_720P60, MODE_720P50, MODE_800X600,
                                            MODE_720P30, MODE_720P25, MODE_720P24,
                                            MODE_1080P30, MODE_1080P24 };
    uint32_t ok = e->valid ? e->listed & can : 0;
    if (e->valid && e->preferred >= 0 && e->preferred < MODE_1080P30 && (ok >> e->preferred & 1))
        return e->preferred;
    for (int i = 0; i < N_MODES; i++)
        if (ok >> MERIT[i] & 1)
            return MERIT[i];
    return MODE_720P60;
}

int edid_takes(const struct edid *e, int mode) { return !e->valid || (e->listed >> mode & 1); }
