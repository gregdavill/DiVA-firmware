/* The widgets' places, the scaler's mapping, and the spot meter on synthetic frames. */
#include <stdio.h>
#include <stdlib.h>
#include "widgets.h"

static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)
#define W 640
#define H 512
static uint16_t f[W * H];

static void scene(int hx, int hy, int peak)     /* noise, and a hot place 9 across */
{
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            int d = abs(x - hx) > abs(y - hy) ? abs(x - hx) : abs(y - hy);
            f[y * W + x] = (uint16_t)(20000 + rand() % 24 + (d < 5 ? peak * (5 - d) / 5 : 0));
        }
}
static uint32_t top(void)
{
    uint32_t k = 0;
    for (uint32_t i = 0; i < W * H; i++) if (f[i] > f[k]) k = i;
    return k;
}

int main(void)
{
    struct place p;
    /* 720p with the picture 640 wide in its middle: beside it, on the side asked for. */
    CHECK(widget_place(0, 0, 1280, 320, 640, 272, 144, &p) && p.x == 984 && p.w == 272 && !p.bottom);
    CHECK(widget_place(0, 1, 1280, 320, 640, 272, 144, &p) && p.x == 24 && p.w == 272);
    CHECK(widget_place(1, 1, 1280, 320, 640, 272, 144, &p) && p.x == 24 && p.bottom);
    CHECK(widget_place(2, 1, 1280, 320, 640, 272, 144, &p) && p.x == 984);
    /* Fit: 900 wide, so the narrow one. 800x600: no room, over the picture. */
    CHECK(widget_place(0, 0, 1280, 190, 900, 272, 144, &p) && p.w == 144 && p.x >= 1090 && p.x + 144 <= 1280);
    CHECK(widget_place(0, 0, 800, 80, 640, 272, 144, &p) && p.x < 0);
    CHECK(widget_place(4, 0, 800, 80, 640, 272, 144, &p) && p.x == 512 && p.w == 272);
    CHECK(widget_place(4, 1, 800, 80, 640, 272, 144, &p) && p.x == 16);
    CHECK(!widget_place(8, 0, 800, 80, 640, 272, 144, &p));

    /* A source pixel's middle, scaled: where main.c's start and step put it. */
    for (uint32_t k = 1; k <= 4; k++)
        for (uint32_t smooth = 0; smooth < 2; smooth++)
            for (uint32_t at = 0; at < W; at++) {
                int32_t step = 65536 / (int32_t)k, start = (step - 65536) / 2 + (smooth ? 0 : 32768);
                int32_t n = widget_screen(at, start, (uint32_t)step, (int)smooth);
                CHECK(n >= (int32_t)(at * k + (k - 1) / 2) && n <= (int32_t)(at * k + k / 2));
            }

    /* The spot: the centre's mean; then the hottest, found at once, still under noise, followed
     * as it moves, and not left for one about as hot. */
    struct spot s = { 0 };
    scene(W / 2, H / 2, 1000);
    spot_centre(&s, f, W, H);
    CHECK(s.x == W / 2 && s.y == H / 2 && s.value / 16 > 20600 && s.value / 16 < 21100);
    s.valid = 0;
    scene(100, 50, 1000);
    spot_hottest(&s, f, W, H, top(), 60);
    CHECK(abs((int)s.x - 100) <= 1 && abs((int)s.y - 50) <= 1);
    uint32_t x = s.x, y = s.y, moves = 0;
    for (int k = 0; k < 30; k++) {
        scene(100, 50, 1000);
        spot_hottest(&s, f, W, H, top(), 60);
        moves += s.x != x || s.y != y;
        x = s.x; y = s.y;
    }
    CHECK(moves <= 1 && abs((int)s.x - 100) <= 1);
    for (int k = 0; k < 40; k++) {
        scene(100 + k * 2, 50 + k, 1000);
        spot_hottest(&s, f, W, H, top(), 60);
        CHECK(abs((int)s.x - (100 + k * 2)) <= 3 && abs((int)s.y - (50 + k)) <= 3);
    }
    for (int j = -1; j <= 1; j++) for (int i = -1; i <= 1; i++) f[(300 + j) * W + 400 + i] = 20860;     /* (the peak's own mean: about 20830) */
    spot_hottest(&s, f, W, H, 300 * W + 400, 60);
    CHECK(s.x != 400);
    scene(400, 300, 3000);                              /* much hotter: it goes there */
    spot_hottest(&s, f, W, H, top(), 60);
    CHECK(abs((int)s.x - 400) <= 1 && s.value / 16 > 22000);
    /* At the corners, on nonsense from the hardware, and with a smaller camera after. */
    scene(0, 0, 9000); spot_hottest(&s, f, W, H, 0, 60); CHECK(s.x == 0 && s.y == 0);
    scene(W - 1, H - 1, 20000); spot_hottest(&s, f, W, H, W * H - 1, 60); CHECK(s.x == W - 1 && s.y == H - 1);
    spot_hottest(&s, f, W, H, 0x7FFFF, 60); CHECK(s.x == W - 1);
    spot_hottest(&s, f, 320, 256, 0x7FFFF, 60); CHECK(s.x == 160 && s.y == 128);
    printf("widgets: %s\n", bad ? "FAILED" : "ok");
    return bad;
}
