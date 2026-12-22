/* The model: the settings, what they are called and may be, and the one way to change them. The
 * menu (menu.c) and the host (command.c) both go through model_set, so neither depends on what
 * the other is doing; the view (view.c) draws what is here. No hardware: applying a change is
 * app_apply's (main.c), and keeping them settings.c's. */
#pragma once
#include <stdint.h>

/* The picture's size on the output (video_setup in main.c). */
enum { SCALE_1TO1, SCALE_INTEGER, SCALE_FIT, SCALE_FILL, SCALE_STRETCH, N_SCALE };
/* The status readout: none, a panel at the top left, a bar along the top or bottom, the
 * output's and the sync's details (a panel), or the boot screen's log, kept up to date. */
enum { STATUS_OFF, STATUS_PANEL, STATUS_TOP, STATUS_BOTTOM, STATUS_DEBUG, STATUS_LOG, N_STATUS };
/* Flat field corrections: by the camera's own rules, never (but from the menu), at a fixed
 * interval, or when the sensor's temperature has moved since the last. */
enum { FFC_CAMERA, FFC_OFF, FFC_1MIN, FFC_5MIN, FFC_15MIN, FFC_HALF_C, FFC_1C, FFC_2C, N_FFC };

/* As saved: a byte per M_ item, in that order. */
struct settings {
    uint8_t palette;
    uint8_t agc;
    uint8_t scaling;        /* SCALE_ */
    uint8_t averager;
    uint8_t status;         /* STATUS_ */
    uint8_t smooth;         /* the cubic filter (else the nearest pixel) */
    uint8_t output;         /* 0: Auto, from the display's EDID; else MODE_ + 1 */
    uint8_t ffc;            /* FFC_ */
    uint8_t widgets;        /* a WIDGETS (widgets.h) */
};
/* The items (the host's commands use these numbers: only add at the end). */
enum { M_PALETTE, M_CONTRAST, M_SCALING, M_AVERAGER, M_STATUS, M_SMOOTHING, M_OUTPUT, M_FFC,
       M_WIDGETS, N_MODEL };

/* The settings, to read. */
const struct settings *model(void);
/* Changes whenever anything the view draws from here does. */
uint32_t model_revision(void);
void model_touch(void);                         /* something behind a name changed */

/* At start: the saved settings, or (none, or `reset`) the defaults. Applies nothing. */
void model_load(int reset);

uint32_t model_count(uint32_t item);            /* how many values; 0: no such item */
uint32_t model_get(uint32_t item);
/* Sets and applies it, if it is not that already (an output not in use, for the display, is). 0, or -1 if there is no such item or value. */
int model_set(uint32_t item, uint32_t value);
/* Saves the settings if they are not as saved. 0, or -1 if that failed. */
int model_save(void);
int model_save_item(uint32_t item);              /* that one only, the rest as saved */
int model_defaults(void);                       /* sets them all; does not save */

const char *model_label(uint32_t item);
const char *model_name(uint32_t item, uint32_t value);
