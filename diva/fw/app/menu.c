#include "menu.h"
#include "app.h"
#include "buttons.h"
#include "view.h"

const uint16_t MENU_ROWS[N_ROWS] = {
    M_PALETTE, M_CONTRAST, M_SCALING, M_SMOOTHING, M_OUTPUT, M_AVERAGER, M_FFC, ROW_RUN_FFC,
    M_STATUS,
};
#define IDLE_MS 20000u

static struct menu m;
static uint32_t idle_ms, touched;
static uint8_t last_status = STATUS_PANEL;

const struct menu *menu(void) { return &m; }

static void step(uint32_t item, uint32_t by)
{
    model_set(item, (model_get(item) + by) % model_count(item));
}

void menu_event(uint32_t ev)
{
    uint32_t row = MENU_ROWS[m.sel];
    touched = 1;
    switch (m.state) {
    case MENU_HIDDEN:
        if (ev & BTN_A_HOLD) {
            m.state = MENU_BROWSE;
        } else if (ev & BTN_B_HOLD) {           /* the status readout on and off */
            uint32_t was = model_get(M_STATUS);
            if (was)
                last_status = (uint8_t)was;
            model_set(M_STATUS, was ? STATUS_OFF : last_status);
        }
        break;
    case MENU_BROWSE:
        if ((ev & BTN_A_PRESS) && m.sel > 0)
            m.sel--;
        if ((ev & BTN_B_PRESS) && m.sel + 1 < N_ROWS)
            m.sel++;
        if (ev & BTN_A_HOLD) {
            if (MENU_ROWS[m.sel] == ROW_RUN_FFC)
                app_run_ffc();
            else
                m.state = MENU_EDIT;
        }
        if (ev & BTN_B_HOLD)
            m.state = MENU_HIDDEN;
        break;
    case MENU_EDIT:
        if (ev & BTN_A_PRESS)
            step(row, 1);
        if (ev & BTN_B_PRESS)
            step(row, model_count(row) - 1);
        if (ev & (BTN_B_HOLD | BTN_A_HOLD)) {
            m.state = MENU_BROWSE;
            if (model_save() != 0)
                view_toast("Settings not saved", NO_NUM, 2000);
        }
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
    if (m.state != MENU_HIDDEN && now - idle_ms >= IDLE_MS) {
        m.state = MENU_HIDDEN;
        model_touch();
    }
}
