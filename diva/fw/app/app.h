/* What the settings do (main.c). */
#pragma once
#include <stdint.h>
#include "boson.h"
#include "edid.h"
#include "model.h"

/* The output modes on offer: 0 is Auto (named with its choice), then the MODE_s this build can
 * make (800x600 only where the pixel clock is the NCO's). */
uint32_t app_output_count(void);
const char *app_output_name(uint32_t v);
/* Whether the display lists output `v` (or has not said what it takes). */
int app_output_listed(uint32_t v);
/* Whether the output set is not used, as the display attached does not list it: it has Auto's
 * choice instead, until the setting is changed (or set again) or another display comes. */
int app_output_fallback(void);

extern volatile uint32_t ticks;          /* 10 ms each, since the application started */
extern struct boson_info camera;
extern int have_camera;

void app_apply(uint32_t item);           /* an M_ item of the model has changed */
/* Seconds since the camera's last flat field correction; -1 if none seen. */
int32_t app_ffc_age_s(void);
/* The output's clocks and rates as set: from the raster registers and NcoInc. */
uint32_t app_nco_hz(void);               /* the NCO's frequency; 0 if this build has none */
uint32_t app_pixel_hz(void);
uint32_t app_line_hz(void);
uint32_t app_display_mhz(void);          /* the frame rate, mHz */
/* The rates as measured; 0 until known. */
uint32_t app_measured_mhz(void);         /* the output's frames against the system clock, mHz */
uint32_t app_camera_hz(void);            /* the camera core's frames, from its telemetry */
int app_run_ffc(void);                   /* 0, or -1: no camera, or no answer */
