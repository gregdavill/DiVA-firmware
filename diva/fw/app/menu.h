/* The controller: button events to changes of the model, and the menu's own state (which the
 * view draws).
 *
 * Hidden: hold A to open the menu (hold B: the status panel on or off).
 * Menu: A / B move up / down, hold A changes the item (or runs it), hold B closes.
 * Changing: A / B step the value (applied at once), hold B is done (and saves).
 * The menu closes itself after 20 s untouched. */
#pragma once
#include <stdint.h>
#include "model.h"

enum { MENU_HIDDEN, MENU_BROWSE, MENU_EDIT };
struct menu {
    int state;
    uint32_t sel;           /* a row */
};
/* The rows: M_ items, and one that is an action. */
#define ROW_RUN_FFC 0x100u
#define N_ROWS 9
extern const uint16_t MENU_ROWS[N_ROWS];

const struct menu *menu(void);
void menu_event(uint32_t events);
void menu_poll(uint32_t now_ms);        /* its time-out */
