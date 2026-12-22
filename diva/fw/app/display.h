/* The display attached: found, and its EDID read, by polling the HDMI connector's DDC bus (the
 * board has no hot-plug detect). */
#pragma once
#include <stdint.h>
#include "edid.h"

struct display {
    int present;            /* it answers */
    struct edid edid;       /* the last one read: kept when the display goes */
};
extern struct display display;

/* A look, or a piece (16 bytes) of a read: at most about 2 ms. Returns whether a display's EDID,
 * read the same twice, is not the one we had. */
int display_poll(uint32_t now_ms);
/* The same for start-up: a whole read at once, if a display answers (~100 ms). */
int display_start(uint32_t now_ms);
