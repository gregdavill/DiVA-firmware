/* The boot screen: a text console on the overlay, as a computer's start-up used to look: the
 * DiVA banner, then a line for each thing that happens, until the camera is up. The lines go on
 * being kept after that, for the Status menu's Log. */
#pragma once
#include <stdint.h>
#include "console.h"

/* A line (kept from before the overlay is up). %u, %x (with a width: %08x), %s and %%. */
void splash_print(const char *fmt, ...);
void splash_warn(const char *fmt, ...);         /* the same, in red */
void splash_text(const char *s);                /* a line of the camera's own, dim */
/* The same into the log and onto the screen; a %s must be a constant string (console.h). */
#define EVENT(fmt, ...) do { LOG(fmt "\n", ##__VA_ARGS__); splash_print(fmt, ##__VA_ARGS__); } while (0)
#define EVENT_WARN(fmt, ...) do { LOG(fmt "\n", ##__VA_ARGS__); splash_warn(fmt, ##__VA_ARGS__); } while (0)

void splash_start(void);                        /* the overlay is up: show it */
void splash_end(uint32_t s);                    /* take it away after `s` seconds, counted down (3 at
                                                 * most; from view_poll) */
int splash_showing(void);
void splash_draw(void);                         /* the scene's one panel (view.c) */
#define LOG_W 768                               /* (800x600 has room for no more) */
void splash_draw_log(void);                     /* the lines, as a panel over the picture */
int splash_poll(void);                          /* 1: it needs drawing again (the cursor, its end) */
/* The formatter, for its test: at most `size` - 1 characters. */
#include <stdarg.h>
void splash_format(char *out, uint32_t size, const char *fmt, va_list ap);
