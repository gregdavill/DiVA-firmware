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
