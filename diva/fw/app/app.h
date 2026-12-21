/* What the menu changes, and how (main.c). */
#pragma once
#include <stdint.h>
#include "boson.h"

/* The picture's size on the output (video_setup in main.c). */
enum { SCALE_1TO1, SCALE_INTEGER, SCALE_FIT, SCALE_FILL, SCALE_STRETCH, N_SCALE };
/* The status readout: none, a panel at the top left, or a bar along the top or bottom. */
enum { STATUS_OFF, STATUS_PANEL, STATUS_TOP, STATUS_BOTTOM, N_STATUS };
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
    uint8_t output;         /* OUTPUTS[] */
    uint8_t ffc;            /* FFC_ */
};

extern const char *const SCALE_NAMES[N_SCALE];
extern const char *const STATUS_NAMES[N_STATUS];
extern const char *const FFC_NAMES[N_FFC];
extern const char *const OUTPUT_NAMES[];
uint8_t app_output_count(void);         /* 800x600 only where the pixel clock is the NCO's */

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
uint32_t app_display_mhz(void);          /* the output's frame rate, mHz */
void app_apply_debug(void);
void app_run_ffc(void);
void app_settings_done(void);      /* an edit is finished: save the settings if they changed */
