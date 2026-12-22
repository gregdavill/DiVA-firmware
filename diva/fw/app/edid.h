/* What a display's EDID says about the output modes this board can make. No hardware here: the
 * host tests build it too. */
#pragma once
#include <stdint.h>

/* The output modes, in the order of OUTPUTS[] (main.c); saved by number, so only add at the end.
 * Those from MODE_800X600 on need the NCO, or are offered with it only. */
enum { MODE_720P60, MODE_720P50, MODE_720P30, MODE_720P25, MODE_720P24, MODE_800X600,
       MODE_1080P30, MODE_1080P24, N_MODES };

struct edid {
    uint8_t valid;          /* block 0 was good */
    uint8_t listed;         /* a bit per MODE_: the display lists it */
    int8_t preferred;       /* the MODE_ its preferred timing is; -1: none of ours */
    char name[14];          /* "" if it gives none */
};

/* Reads block 0, and a CTA-861 extension if `len` has it (256). A bad extension is ignored.
 * Returns e->valid. */
int edid_parse(const uint8_t *b, uint32_t len, struct edid *e);

/* The mode to use: of those in `can` (a bit per MODE_), the display's preferred one, or the
 * first it lists in order of merit (1080p, at 30 Hz at most, only as a last resort); 720p60 if there is none, or no valid EDID. */
int edid_choose(const struct edid *e, uint32_t can);
/* Whether the display takes `mode`: it lists it, or has not said (no valid EDID). */
int edid_takes(const struct edid *e, int mode);
