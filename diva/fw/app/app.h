/* What the menu changes, and how (main.c). */
#pragma once
#include <stdint.h>
#include "boson.h"

struct settings {
    uint8_t palette;
    uint8_t agc;
    uint8_t zoom;           /* 0: 1x, 1: 2x (the 320 camera) */
    uint8_t averager;
    uint8_t debug;
};

extern struct settings settings;
extern struct boson_info camera;
extern int have_camera;

void app_apply_palette(void);
void app_apply_agc(void);
void app_apply_zoom(void);
void app_apply_averager(void);
void app_apply_sync(void);              /* sync pulses to suit the averager and rate */
uint32_t app_display_mhz(void);          /* the output's frame rate, mHz */
void app_apply_debug(void);
void app_run_ffc(void);
void app_settings_done(void);      /* an edit is finished: save the settings if they changed */
