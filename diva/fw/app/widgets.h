/* The widgets drawn over (or beside) the picture: what each configuration has, where the
 * histogram goes, and the spot meter's place and value. No registers, no drawing (view.c's). */
#pragma once
#include <stdint.h>

enum { SPOT_OFF, SPOT_CENTRE, SPOT_HOTTEST };
enum { HISTO_OFF, HISTO_RIGHT, HISTO_LEFT };
/* The configurations, in the order the button goes through them. (Saved by number: only add at
 * the end.) */
#define N_WIDGETS 7
struct widgets { uint8_t histogram, spot; };
extern const struct widgets WIDGETS[N_WIDGETS];
extern const char *const WIDGET_NAMES[N_WIDGETS];

/* Where a panel may go, best first: `n` from 0 until it returns 0. In the space beside the
 * picture (`pic_x`, `pic_w` of the screen's `screen_w`), on the side asked for, then the other;
 * then over the picture, in the corners. `wide` and `narrow` are its widths: the narrow one only
 * where a space has no room for the other. */
struct place { int x, w, bottom; };     /* bottom: against the screen's bottom, else its top */
int widget_place(int n, int left, int screen_w, int pic_x, int pic_w, int wide, int narrow,
                 struct place *p);

/* The screen's pixel (from the picture's first) that shows the middle of source pixel `at`:
 * the scaler's start and step (16.16; ScaleHStart, or V); `smooth` as VideoCtrl's. */
int32_t widget_screen(uint32_t at, int32_t start, uint32_t step, int smooth);

/* The spot meter: the mean of 3 x 3 raw values at x, y of a frame. */
struct spot {
    int valid;
    uint32_t x, y;
    uint32_t value;             /* smoothed, x16 */
};
void spot_centre(struct spot *s, const volatile uint16_t *frame, uint32_t w, uint32_t h);
/* Follows the hottest: `peak` is where the last frame's greatest value is (HistPeak). It moves
 * there only if that is hotter than where it is by `margin`: so not for noise, nor between two
 * places about as hot. */
void spot_hottest(struct spot *s, const volatile uint16_t *frame, uint32_t w, uint32_t h,
                  uint32_t peak, uint32_t margin);
