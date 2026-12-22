/* What the menu changes, and how (main.c). */
#pragma once
#include <stdint.h>
#include "boson.h"
#include "edid.h"

/* The picture's size on the output (video_setup in main.c). */
enum { SCALE_1TO1, SCALE_INTEGER, SCALE_FIT, SCALE_FILL, SCALE_STRETCH, N_SCALE };
/* The status readout: none, a panel at the top left, a bar along the top or bottom, or the
 * output's and the sync's details (a panel). */
enum { STATUS_OFF, STATUS_PANEL, STATUS_TOP, STATUS_BOTTOM, STATUS_DEBUG, N_STATUS };
/* Flat field corrections: by the camera's own rules, never (but from the menu), at a fixed
 * interval, or when the sensor's temperature has moved since the last. */
enum { FFC_CAMERA, FFC_OFF, FFC_1MIN, FFC_5MIN, FFC_15MIN, FFC_HALF_C, FFC_1C, FFC_2C, N_FFC };

struct settings {
    uint8_t palette;
    uint8_t agc;
    uint8_t scaling;        /* SCALE_ */
    uint8_t averager;
    uint8_t status;         /* STATUS_ */
    uint8_t smooth;         /* the cubic filter (else the nearest pixel) */
    uint8_t output;         /* 0: Auto, from the display's EDID; else MODE_ + 1 */
    uint8_t ffc;            /* FFC_ */
};

extern const char *const SCALE_NAMES[N_SCALE];
extern const char *const STATUS_NAMES[N_STATUS];
extern const char *const FFC_NAMES[N_FFC];
extern const char *OUTPUT_NAMES[];       /* Auto (its choice), then the modes */
uint8_t app_output_count(void);         /* 800x600 only where the pixel clock is the NCO's */
/* Whether the display lists settings.output == `v` (or has not said what it takes). */
int app_output_listed(uint8_t v);

extern struct settings settings;
extern struct boson_info camera;
extern int have_camera;

void app_apply_palette(void);
void app_apply_agc(void);
void app_apply_scaling(void);
void app_apply_output(void);
void app_apply_ffc(void);
/* Seconds since the camera's last flat field correction; -1 if none seen. */
int32_t app_ffc_age_s(void);
void app_apply_averager(void);
void app_apply_sync(void);              /* sync pulses to suit the averager and rate */
/* The output's clocks and rates as set: from the raster registers and NcoInc. */
uint32_t app_nco_hz(void);               /* the NCO's frequency; 0 if this build has none */
uint32_t app_pixel_hz(void);
uint32_t app_line_hz(void);
uint32_t app_display_mhz(void);          /* the frame rate, mHz */
/* The rates as measured; 0 until known. */
uint32_t app_measured_mhz(void);         /* the output's frames against the system clock, mHz */
uint32_t app_camera_hz(void);            /* the camera core's frames, from its telemetry */
void app_apply_debug(void);
void app_run_ffc(void);
void app_settings_done(void);      /* an edit is finished: save the settings if they changed */
