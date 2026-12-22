#include "histogram.h"

int32_t histogram_raw(uint32_t lo, uint32_t hi, int i)
{
    int32_t span = (int32_t)(hi - lo) * 256, n = HISTO_COLS - 2 * HISTO_EDGE;
    int32_t d = i - HISTO_EDGE;                 /* (whole and part: the product would not fit) */
    return (int32_t)lo * 256 + span / n * d + span % n * d / n;
}

void histogram_columns(const uint32_t *bins, uint32_t bins_lo, uint32_t shift,
                       uint32_t lo, uint32_t hi, uint32_t cols[HISTO_COLS])
{
    /* Differences of the count below each column's edge: `below`, in whole bins, and a part of
     * bin `n`. All x256: a 640x512 frame is 2^27. */
    uint32_t below = 0, n = 0, last = 0;
    for (int i = 0; i <= HISTO_COLS; i++) {
        int32_t d = histogram_raw(lo, hi, i) - (int32_t)bins_lo * 256;
        uint32_t x = d < 0 ? 0 : (uint32_t)d >> shift;          /* in bins, x256 */
        while (n < 256 && n < x >> 8)
            below += bins[n++] << 8;
        uint32_t c = below + (n < 256 ? bins[n] * (x & 255u) : 0);
        if (i)
            cols[i - 1] = (c - last) >> 4;
        last = c;
    }
}

void histogram_heights(const uint32_t cols[HISTO_COLS], uint32_t h, uint32_t *peak,
                       uint8_t heights[HISTO_COLS])
{
    uint32_t top = 1;
    for (int i = 0; i < HISTO_COLS; i++)
        if (cols[i] > top)
            top = cols[i];
    *peak = top >= *peak ? top : *peak - (*peak - top + 7) / 8;
    for (int i = 0; i < HISTO_COLS; i++) {
        uint32_t v = (cols[i] * h + *peak / 2) / *peak;         /* 2^23 x h: under 2^32 */
        heights[i] = (uint8_t)(v || !cols[i] ? v : 1);          /* something: at least a line */
    }
}
