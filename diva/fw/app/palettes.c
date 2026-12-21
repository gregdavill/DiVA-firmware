/* The original firmware's palette names (it chose them among the Boson's own colour tables);
 * these are drawn here instead, from colour stops, as the camera now sends raw 16-bit data. */
#include "palettes.h"
#include "diva.h"

struct stop { uint8_t at, r, g, b; };

static const struct stop WHITE_HOT[] = {{0, 0, 0, 0}, {255, 255, 255, 255}};
static const struct stop RAINBOW[] = {
    {0, 0, 0, 80}, {40, 0, 0, 255}, {90, 0, 220, 255}, {130, 0, 230, 0}, {175, 255, 255, 0},
    {215, 255, 60, 0}, {245, 255, 0, 0}, {255, 255, 255, 255}};
static const struct stop IRONBOW[] = {
    {0, 0, 0, 16}, {40, 40, 0, 110}, {90, 150, 0, 150}, {140, 220, 60, 40},
    {190, 250, 150, 0}, {235, 255, 230, 90}, {255, 255, 255, 255}};
static const struct stop LAVA[] = {
    {0, 10, 10, 40}, {60, 30, 40, 140}, {110, 120, 40, 150}, {160, 220, 40, 50},
    {205, 255, 140, 0}, {240, 255, 230, 120}, {255, 255, 255, 255}};
static const struct stop ARCTIC[] = {
    {0, 0, 0, 30}, {70, 0, 50, 140}, {130, 40, 150, 220}, {170, 120, 220, 255},
    {200, 230, 190, 80}, {235, 255, 140, 0}, {255, 255, 255, 200}};
static const struct stop GLOWBOW[] = {
    {0, 0, 0, 0}, {90, 150, 0, 0}, {160, 255, 90, 0}, {215, 255, 200, 40}, {255, 255, 255, 255}};
static const struct stop FIRE[] = {
    {0, 0, 0, 0}, {70, 110, 0, 0}, {140, 220, 50, 0}, {200, 255, 170, 0}, {255, 255, 255, 200}};
static const struct stop HOTTEST[] = {
    {0, 0, 0, 0}, {229, 229, 229, 229}, {230, 255, 0, 0}, {255, 255, 255, 0}};

const char *const PALETTE_NAMES[N_PALETTES] = {
    "White Hot", "Black Hot", "Rainbow", "Rainbow HC", "Ironbow", "Lava", "Arctic", "Glowbow",
    "Graded Fire", "Hottest",
};

static uint32_t sample(const struct stop *s, uint32_t n, uint32_t i)
{
    uint32_t k = 0;
    while (k + 2 < n && i > s[k + 1].at)
        k++;
    const struct stop *a = &s[k], *b = &s[k + 1];
    uint32_t span = b->at - a->at;
    uint32_t t = span ? ((i - a->at) * 256u) / span : 0;
    if (i <= a->at)
        t = 0;
    if (t > 256)
        t = 256;
#define MIX(c) ((a->c * (256u - t) + b->c * t) >> 8)
    return MIX(r) << 16 | MIX(g) << 8 | MIX(b);
#undef MIX
}

#define STOPS(x) x, sizeof x / sizeof x[0]

void palette_load(uint32_t n)
{
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t rgb;
        switch (n) {
        default:
        case 0: rgb = sample(STOPS(WHITE_HOT), i); break;
        case 1: rgb = sample(STOPS(WHITE_HOT), 255 - i); break;
        case 2: rgb = sample(STOPS(RAINBOW), i); break;
        case 3: rgb = sample(STOPS(RAINBOW), (i * 3) & 255); break;
        case 4: rgb = sample(STOPS(IRONBOW), i); break;
        case 5: rgb = sample(STOPS(LAVA), i); break;
        case 6: rgb = sample(STOPS(ARCTIC), i); break;
        case 7: rgb = sample(STOPS(GLOWBOW), i); break;
        case 8: rgb = sample(STOPS(FIRE), (i & ~15u) + 8); break;
        case 9: rgb = sample(STOPS(HOTTEST), i); break;
        }
        PALETTE = PALETTE_RGB(rgb) | PALETTE_ADDR(i);
    }
}
