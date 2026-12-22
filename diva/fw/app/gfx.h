/* The overlay: a full-screen 8-bit plane in the HyperRAM, two of them (one shown while the
 * other is drawn), through a 256-entry ARGB palette blended over the picture.
 *
 * Drawing is in scenes: gfx_begin(), then panels and what is on them, then gfx_end(), which
 * clears the panels the last scene in that plane had and this one does not, and shows it. Each
 * scene is drawn whole. Panels must not overlap. */
#pragma once
#include <stdint.h>

#define GFX_MAX_W 1280         /* a plane's room */
#define GFX_MAX_H 720

/* The screen: the raster's active size (gfx_resize), up to a plane's room, the planes' rows that
 * many bytes. */
extern int gfx_w, gfx_h;

/* Palette: single colours, and 16-entry ramps from one colour (entry 0) to another (15) for the
 * text's and the corners' coverage. */
enum {
    C_CLEAR = 0, C_PANEL, C_BAR, C_RULE,
    R_PANEL_EDGE = 16,     /* clear → panel */
    R_TEXT = 32,           /* panel → text */
    R_DIM = 48,            /* panel → dim text */
    R_ACCENT = 64,         /* panel → accent */
    R_BAR_EDGE = 80,       /* panel → bar */
    R_BAR_TEXT = 96,       /* bar → text */
    R_GOOD = 144,          /* panel → green */
    R_WARN = 160,          /* panel → red */
};

void gfx_init(void);
/* A new screen size: both planes cleared, the overlay sized to it; draw the scene again. */
void gfx_resize(int w, int h);
/* Where the screen is in a larger raster (1080p): in its middle, against its top or bottom
 * (centred across), or in its top left corner. */
enum { GFX_MIDDLE, GFX_TOP, GFX_BOTTOM, GFX_CORNER };
void gfx_place(int where);
/* The part of the raster on the screen wherever that is placed, in the screen's coordinates now:
 * what is drawn there can stay still on the display when the place changes. */
void gfx_shared(int *left, int *top, int *right, int *bottom);
/* From the interrupt handler: IrqPending's bits (frame, blit). */
void gfx_irq(uint32_t pending);
/* Frame starts seen (the display's vertical blanking), from the interrupt. */
void gfx_poll(void);        /* from the main loop */
uint32_t gfx_frames(void);
/* The same, with the time (UPTIME) of the last one. */
uint32_t gfx_frame_time(uint32_t *at);
void gfx_begin(void);
void gfx_end(void);

/* A panel (rounded, on clear), recorded for clearing later. */
void gfx_panel(int x, int y, int w, int h, int r);
/* A rounded box on something already drawn: fill `fill`, corners `edge_ramp`. */
void gfx_box(int x, int y, int w, int h, int r, uint8_t fill, uint8_t edge_ramp);
void gfx_fill(int x, int y, int w, int h, uint8_t c);
/* Text with its top-left at x, y in a ramp; returns its width. Align right: gfx_text_width. */
int gfx_text(int x, int y, const char *s, uint8_t ramp);
int gfx_text_width(const char *s);
/* The same in the monospaced font (MONO): numbers that change in place keep their width. */
int gfx_mono(int x, int y, const char *s, uint8_t ramp);
int gfx_mono_width(const char *s);
/* A decimal number, as text. */
int gfx_num(int x, int y, uint32_t v, uint8_t ramp);
char *gfx_fmt_num(char *buf, uint32_t v);
