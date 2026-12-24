/* The controller: button events to changes of the model, and the menu's own state (which the
 * view draws).
 *
 * Three levels: groups, a group's settings, a setting's values. A / B move up / down in the one
 * open, hold A goes in, hold B back out (and from the groups, closes). Hidden, hold A opens the
 * menu, where it was (hold B: the USB to the camera or back; B: the next of the widgets, saved once they are
 * left alone).
 *
 * A value is applied as it is moved to, so that the picture shows it, and saved on the way out;
 * but an output only on hold A, as the display may show nothing on the way past it.
 * The menu closes itself after 20 s untouched. */
#pragma once
#include <stdint.h>
#include "model.h"

enum { MENU_HIDDEN, MENU_GROUPS, MENU_ITEMS, MENU_VALUES };
/* A group's rows: M_ items, or one that is an action. */
#define ROW_RUN_FFC 0x100u
#define N_GROUPS 3
#define MAX_ROWS 4
struct menu_group {
    const char *name;
    uint8_t n;
    uint16_t rows[MAX_ROWS];
};
extern const struct menu_group MENU[N_GROUPS];

struct menu {
    int level;                  /* MENU_ */
    uint32_t group;
    uint32_t row[N_GROUPS];     /* each group's */
    uint32_t value;             /* the one at the cursor, in MENU_VALUES */
};
const struct menu *menu(void);
uint32_t menu_row(void);                /* the row at the cursor: an M_ item or a ROW_ */
void menu_event(uint32_t events);
void menu_poll(uint32_t now_ms);        /* its time-out */
