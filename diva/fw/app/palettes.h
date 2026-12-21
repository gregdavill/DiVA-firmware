/* The display palettes (the gateware's 256-entry palette after the tone LUT). */
#pragma once
#include <stdint.h>

#define N_PALETTES 10
extern const char *const PALETTE_NAMES[N_PALETTES];
void palette_load(uint32_t n);
