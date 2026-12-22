/* Automatic gain: each frame's histogram (from the gateware, over the camera's raw values) sets
 * the tone mapping's range (its 1st..99th percentiles, smoothed over frames) and, equalising,
 * the tone LUT. */
#pragma once
#include <stdint.h>

enum { AGC_LINEAR, AGC_EQUALISE, N_AGC };
extern const char *const AGC_NAMES[N_AGC];

struct agc_stats {
    uint32_t frames;
    uint32_t lo, hi;            /* the range shown */
    uint32_t min, max;          /* the frame's */
};

void agc_mode(uint32_t mode);
int agc_frame(void);            /* 1 if a frame was taken */
const struct agc_stats *agc_stats(void);
/* The last histogram taken (none at first: 0): 256 bins, bin n the pixels of raw values from
 * lo + (n << shift). */
struct agc_histogram {
    const uint32_t *bins;
    uint32_t lo, shift;
};
int agc_histogram(struct agc_histogram *h);
uint32_t agc_level(uint32_t raw);       /* the level (0..255) a raw value is shown as */
