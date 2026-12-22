/* The display palettes (the gateware's 256-entry palette after the tone LUT). */
#pragma once
#include <stdint.h>

#define N_PALETTES 10
extern const char *const PALETTE_NAMES[N_PALETTES];
uint32_t palette_colour(uint32_t n, uint32_t level);     /* RGB */
void palette_load(uint32_t n);
