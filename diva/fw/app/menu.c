#include "menu.h"
#include "app.h"
#include "buttons.h"
#include "view.h"

const struct menu_group MENU[N_GROUPS] = {
    { "Image",   4, { M_PALETTE, M_CONTRAST, M_SCALING, M_SMOOTHING } },
    { "Camera",  3, { M_AVERAGER, M_FFC, ROW_RUN_FFC } },
    { "Display", 3, { M_OUTPUT, M_STATUS, M_WIDGETS } },
};
#define IDLE_MS 20000u
#define WIDGETS_MS 2000u

static struct menu m;
static uint32_t idle_ms, touched;
static int widgets_changed;             /* to save, WIDGETS_MS after the last touch */
static uint8_t last_status = STATUS_PANEL;

/* Whether a value is applied as it is moved to. */
static int live(void) { return menu_row() != M_OUTPUT; }

const struct menu *menu(void)
{
    if (m.level == MENU_VALUES && live())
        m.value = model_get(menu_row());        /* the host may have changed it */
    return &m;
}

uint32_t menu_row(void) { return MENU[m.group].rows[m.row[m.group]]; }

static void move(uint32_t *at, uint32_t n, uint32_t ev)
{
    if ((ev & BTN_A_PRESS) && *at > 0)
        --*at;
    if ((ev & BTN_B_PRESS) && *at + 1 < n)
        ++*at;
}

static void values(uint32_t ev)
{
    uint32_t item = menu_row(), n = model_count(item), v = menu()->value;
    if (ev & BTN_A_PRESS)               /* round the ends */
        v = (v + n - 1) % n;
    if (ev & BTN_B_PRESS)
        v = (v + 1) % n;
    m.value = v;
    if (live() ? ev & (BTN_A_PRESS | BTN_B_PRESS) : ev & BTN_A_HOLD)
        model_set(item, v);
    if (ev & (BTN_A_HOLD | BTN_B_HOLD)) {
        m.level = MENU_ITEMS;
        if (model_save() != 0)
            view_toast("Settings not saved", NO_NUM, 2000);
    }
}

void menu_event(uint32_t ev)
{
    touched = 1;
    switch (m.level) {
    case MENU_HIDDEN:
        if (ev & BTN_A_HOLD) {
            m.level = MENU_GROUPS;
        } else if (ev & BTN_B_HOLD) {           /* the status readout on and off */
            uint32_t was = model_get(M_STATUS);
            if (was)
                last_status = (uint8_t)was;
            model_set(M_STATUS, was ? STATUS_OFF : last_status);
        } else if (ev & BTN_B_PRESS) {          /* the next widgets */
            uint32_t next = (model_get(M_WIDGETS) + 1) % model_count(M_WIDGETS);
            model_set(M_WIDGETS, next);
            view_toast(next ? model_name(M_WIDGETS, next) : "Widgets off", NO_NUM, 1500);
            widgets_changed = 1;
        }
        break;
    case MENU_GROUPS:
        move(&m.group, N_GROUPS, ev);
        if (ev & BTN_A_HOLD)
            m.level = MENU_ITEMS;
        else if (ev & BTN_B_HOLD)
            m.level = MENU_HIDDEN;
        break;
    case MENU_ITEMS:
        move(&m.row[m.group], MENU[m.group].n, ev);
        if (ev & BTN_B_HOLD) {
            m.level = MENU_GROUPS;
        } else if (ev & BTN_A_HOLD) {
            if (menu_row() == ROW_RUN_FFC) {
                app_run_ffc();
            } else {
                m.level = MENU_VALUES;
                m.value = model_get(menu_row());
            }
        }
        break;
    case MENU_VALUES:
        values(ev);
        break;
    }
    model_touch();
}

void menu_poll(uint32_t now)
{
    if (touched) {
        touched = 0;
        idle_ms = now;
    }
    if (widgets_changed && now - idle_ms >= WIDGETS_MS) {
        widgets_changed = 0;
        if (model_save_item(M_WIDGETS) != 0)
            view_toast("Settings not saved", NO_NUM, 2000);
    }
    if (m.level != MENU_HIDDEN && now - idle_ms >= IDLE_MS) {
        m.level = MENU_HIDDEN;
        model_touch();
    }
}
