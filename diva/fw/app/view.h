/* The view: the settings menu, the status readouts and short notices, drawn on the overlay from
 * the model (model.h), the menu's state (menu.h) and the hardware's counters. It changes none of
 * them. */
#pragma once
#include <stdint.h>

void view_invalidate(void);          /* draw again at the next poll */
void view_poll(void);                /* timers, and redrawing when something changed */
/* A notice for `ms`: `msg` (a constant string), then `num` if it is not NO_NUM. */
#define NO_NUM 0xFFFFFFFFu
void view_toast(const char *msg, uint32_t num, uint32_t ms);
void view_redraw(void);
/* Count the status panel's late/dropped and skipped/repeated frames from now (after a
 * couple of seconds' settling): call once the video is set up. */
void view_reset_counts(void);
