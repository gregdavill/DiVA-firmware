/* The histogram panel's numbers: the camera's raw values counted into columns over the range
 * shown, from the AGC's bins (agc.h). No hardware, no drawing (that is view.c's). */
#pragma once
#include <stdint.h>

#define HISTO_COLS 128
#define HISTO_EDGE 8        /* columns below the range shown, and as many above it */

/* The raw value (x256) at column `i`'s left edge, for the range `lo`..`hi`: column HISTO_EDGE
 * starts at `lo`, column HISTO_COLS - HISTO_EDGE at `hi`. */
int32_t histogram_raw(uint32_t lo, uint32_t hi, int i);

/* The pixels (x16) in each column: bin `n` of the 256 has those from raw `bins_lo` + (n << shift),
 * taken as spread evenly over it, as a column can be narrower than a bin or wider. */
void histogram_columns(const uint32_t *bins, uint32_t bins_lo, uint32_t shift,
                       uint32_t lo, uint32_t hi, uint32_t cols[HISTO_COLS]);

/* The columns' heights, the tallest `h`. The scale follows the peak: up at once (no bar is ever
 * cut off), down gradually over calls, from `*peak` (kept by the caller; 0 to start). */
void histogram_heights(const uint32_t cols[HISTO_COLS], uint32_t h, uint32_t *peak,
                       uint8_t heights[HISTO_COLS]);
