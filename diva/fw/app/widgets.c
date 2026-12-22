#include "widgets.h"

const struct widgets WIDGETS[N_WIDGETS] = {
    { HISTO_OFF,   SPOT_OFF },
    { HISTO_RIGHT, SPOT_OFF },
    { HISTO_LEFT,  SPOT_OFF },
    { HISTO_OFF,   SPOT_CENTRE },
    { HISTO_OFF,   SPOT_HOTTEST },
    { HISTO_RIGHT, SPOT_CENTRE },
    { HISTO_RIGHT, SPOT_HOTTEST },
};
const char *const WIDGET_NAMES[N_WIDGETS] = {
    "Off", "Histogram right", "Histogram left", "Centre spot", "Hottest spot",
    "Hist + centre", "Hist + hottest",
};

int widget_place(int n, int left, int screen_w, int pic_x, int pic_w, int wide, int narrow,
                 struct place *p)
{
    if (n < 0 || n > 7)
        return 0;
    if (n & 2)
        left = !left;
    p->bottom = n & 1;
    p->w = wide;
    if (n < 4) {
        int from = left ? 0 : pic_x + pic_w, room = left ? pic_x : screen_w - from;
        if (room < wide + 8)
            p->w = narrow;
        p->x = room < p->w + 8 ? -1 : from + (room - p->w) / 2;     /* -1: no room (off the screen) */
    } else {
        p->x = left ? 16 : screen_w - 16 - wide;
    }
    return 1;
}

int32_t widget_screen(uint32_t at, int32_t start, uint32_t step, int smooth)
{
    /* Output pixel n samples start + n * step: rounded down to a source pixel without the
     * filter, so its middle is half a pixel on. */
    int32_t d = (int32_t)(at << 16) + (smooth ? 0 : 32768) - start;
    return step ? (d + (int32_t)step / 2) / (int32_t)step : 0;
}

static uint32_t mean(const volatile uint16_t *f, uint32_t w, uint32_t h, uint32_t x, uint32_t y)
{
    uint32_t sum = 0;
    x = x < 1 ? 1 : x > w - 2 ? w - 2 : x;
    y = y < 1 ? 1 : y > h - 2 ? h - 2 : y;
    for (uint32_t j = y - 1; j <= y + 1; j++)
        for (uint32_t i = x - 1; i <= x + 1; i++)
            sum += f[j * w + i];
    return (sum + 4) / 9;
}

static void take(struct spot *s, uint32_t v, int fresh)
{
    if (fresh || !s->valid)
        s->value = v * 16;
    else
        s->value = (uint32_t)((int32_t)s->value + ((int32_t)(v * 16) - (int32_t)s->value) / 4);
    s->valid = 1;
}

void spot_centre(struct spot *s, const volatile uint16_t *f, uint32_t w, uint32_t h)
{
    int moved = s->x != w / 2 || s->y != h / 2;
    s->x = w / 2;
    s->y = h / 2;
    take(s, mean(f, w, h, s->x, s->y), moved);
}

void spot_hottest(struct spot *s, const volatile uint16_t *f, uint32_t w, uint32_t h,
                  uint32_t peak, uint32_t margin)
{
    uint32_t x = peak % w, y = peak / w;
    int lost = !s->valid || s->x >= w || s->y >= h;
    uint32_t was = lost ? 0 : mean(f, w, h, s->x, s->y);
    if (y < h && !lost) {
        uint32_t v = mean(f, w, h, x, y);
        int near = x + 4 >= s->x && x <= s->x + 4 && y + 4 >= s->y && y <= s->y + 4;
        if (v > was + (near ? margin / 2 : margin)) {
            s->x = x;
            s->y = y;
            take(s, v, !near);
            return;
        }
    } else if (lost) {
        s->x = y < h ? x : w / 2;
        s->y = y < h ? y : h / 2;
        take(s, mean(f, w, h, s->x, s->y), 1);
        return;
    }
    take(s, was, 0);
}
