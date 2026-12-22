/* The histogram panel's columns: against counting the pixels one by one. */
#include <stdio.h>
#include <stdlib.h>
#include "histogram.h"

static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)

static uint32_t bins[256], cols[HISTO_COLS];
static uint8_t heights[HISTO_COLS];

int main(void)
{
    /* The range's ends are at their columns, whatever it is. */
    static const uint32_t R[][2] = { {0, 64}, {20993, 21163}, {0, 65535}, {65000, 65535}, {5, 40000} };
    for (unsigned k = 0; k < sizeof R / sizeof R[0]; k++) {
        CHECK(histogram_raw(R[k][0], R[k][1], HISTO_EDGE) == (int32_t)R[k][0] * 256);
        CHECK(histogram_raw(R[k][0], R[k][1], HISTO_COLS - HISTO_EDGE) == (int32_t)R[k][1] * 256);
        for (int i = 0; i < HISTO_COLS; i++)
            CHECK(histogram_raw(R[k][0], R[k][1], i) < histogram_raw(R[k][0], R[k][1], i + 1));
    }

    /* Random bins, ranges and scales: each column has its share of each bin, and a range that
     * covers them all has every pixel. */
    srand(1);
    for (int t = 0; t < 2000; t++) {
        uint32_t shift = (uint32_t)rand() % 9, from = (uint32_t)rand() % (65536 - (255u << shift));
        uint32_t lo = (uint32_t)rand() % 65000, hi = lo + 64 + (uint32_t)rand() % (65536 - lo - 64);
        if (t & 1) {                            /* mostly about where the bins are */
            lo = from + (uint32_t)rand() % (128u << shift);
            hi = lo + 64 + (uint32_t)rand() % (128u << shift);
        }
        for (int n = 0; n < 256; n++)
            bins[n] = (uint32_t)rand() % 1280;
        histogram_columns(bins, from, shift, lo, hi, cols);
        for (int i = 0; i < HISTO_COLS; i++) {
            double a = histogram_raw(lo, hi, i) / 256.0, b = histogram_raw(lo, hi, i + 1) / 256.0;
            double want = 0, most = 0;
            for (int n = 0; n < 256; n++) {
                double l = from + ((double)n * (1u << shift)), h = l + (1u << shift);
                double o = (b < h ? b : h) - (a > l ? a : l);
                if (o > 0) want += bins[n] * o / (1u << shift);
                if (bins[n] > most) most = bins[n];
            }
            double d = cols[i] / 16.0 - want;
            CHECK(d < most / 128 + 1 && d > -most / 128 - 1);
        }
    }

    /* A whole 640x512 frame in one bin, and none at all. */
    uint32_t peak = 0;
    for (int n = 0; n < 256; n++) bins[n] = n == 100 ? 640 * 512 : 0;
    histogram_columns(bins, 1000, 2, 1300, 1500, cols);
    histogram_heights(cols, 80, &peak, heights);
    int top = 0;
    uint32_t sum = 0;
    for (int i = 0; i < HISTO_COLS; i++) { sum += cols[i]; if (heights[i] > top) top = heights[i]; }
    CHECK(top == 80 && sum / 16 > 640 * 512 - 100 && sum / 16 <= 640 * 512);
    uint32_t was = peak;
    for (int i = 0; i < HISTO_COLS; i++) cols[i] = i == 9 ? 160 : 0;
    histogram_heights(cols, 80, &peak, heights);
    CHECK(peak < was && peak > was / 2 && heights[9] == 1 && heights[8] == 0);  /* down gradually */
    for (int k = 0; k < 200; k++) histogram_heights(cols, 80, &peak, heights);
    CHECK(peak == 160 && heights[9] == 80);                                     /* and all the way */
    cols[3] = 0; cols[9] = 0;
    for (int k = 0; k < 200; k++) histogram_heights(cols, 80, &peak, heights);
    CHECK(peak >= 1 && heights[9] == 0);
    printf("histogram: %s\n", bad ? "FAILED" : "ok");
    return bad;
}
