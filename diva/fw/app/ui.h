/* The on-screen display: the settings menu, the status panel and short notices, drawn on the
 * overlay and driven by the buttons.
 *
 * Hidden: hold A to open the menu (hold B: the status panel on or off).
 * Menu: A / B move up / down, hold A changes the item (or runs it), hold B closes.
 * Changing: A / B step the value (applied at once), hold B is done.
 * The menu closes itself after 20 s untouched. */
#pragma once
#include <stdint.h>

void ui_init(void);
void ui_event(uint32_t events);
void ui_poll(void);                  /* timers, and redrawing when something changed */
/* A notice for `ms`: `msg` (a constant string), then `num` if it is not NO_NUM. */
#define NO_NUM 0xFFFFFFFFu
void ui_toast(const char *msg, uint32_t num, uint32_t ms);
void ui_redraw(void);
/* Count the status panel's late/dropped and skipped/repeated frames from now (after a
 * couple of seconds' settling): call once the video is set up. */
void ui_reset_counts(void);
