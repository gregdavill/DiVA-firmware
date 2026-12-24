/* The model, with the menu (buttons) and the host (commands) both changing it. */
#include <stdio.h>
#include <string.h>
#include "agc.h"
#include "app.h"
#include "board.h"
#include "buttons.h"
#include "command.h"
#include "diva.h"
#include "menu.h"
#include "palettes.h"
#include "settings.h"
#include "view.h"
#include "widgets.h"

static volatile uint32_t cmd, reply, ctrl, other;
volatile uint32_t *sim_reg(uint32_t a)
{
    return a == FW_CMD_ADDRESS ? &cmd : a == FW_REPLY_ADDRESS ? &reply
         : a == FW_CTRL_ADDRESS ? &ctrl : &other;
}

const char *const AGC_NAMES[N_AGC] = { "Linear", "Equalise" };
const char *const PALETTE_NAMES[N_PALETTES] = { "p0", "p1", "p2", "p3", "p4", "p5", "p6", "p7", "p8", "p9" };
char board_id[BOARD_ID_MAX + 1] = "id";
static uint32_t outputs = 7, applied[N_MODEL], ffcs, toasts, saves, usb_toggles;
static int camera_ok = 1, eeprom_ok = 1, stored;
static struct settings rom;
uint32_t app_output_count(void) { return outputs; }
const char *app_output_name(uint32_t v) { return v ? "mode" : "Auto"; }
static int fallback;
int app_output_fallback(void) { return fallback; }
void app_apply(uint32_t i) { applied[i]++; if (i == M_OUTPUT) fallback = 0; }
int app_run_ffc(void) { ffcs++; return camera_ok ? 0 : -1; }
void app_usb_toggle(void) { usb_toggles++; }
void view_toast(const char *m, uint32_t n, uint32_t ms) { (void)m; (void)n; (void)ms; toasts++; }
int settings_load(struct settings *s) { if (!stored) return -1; *s = rom; return 0; }
int settings_save(const struct settings *s)
{
    if (!eeprom_ok) return -1;
    rom = *s; stored = 1; saves++;
    return 0;
}

static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)

static int run(uint32_t op, uint32_t item, uint32_t value)      /* 0, or -1: refused */
{
    cmd = FW_CMD_OP(op) | FW_CMD_ITEM(item) | FW_CMD_VALUE(value);
    command_poll();
    CHECK(!(cmd & FW_CMD_OP_MASK));                             /* taken */
    return cmd & FW_CMD_FAILED_MASK ? -1 : 0;
}

int main(void)
{
    /* Nothing saved; then a save from another build, with a mode this one lacks. */
    model_load(0);
    CHECK(model()->palette == 4 && model()->scaling == SCALE_FIT && model()->smooth == 1 && !saves);
    rom = *model(); rom.output = 6; rom.ffc = FFC_1C; rom.status = 99; stored = 1; outputs = 6;
    model_load(0);
    CHECK(model()->output == 0 && model()->ffc == FFC_1C && model()->status == STATUS_OFF);
    outputs = 7;
    /* A saved output the display does not list: kept, and used if set again. */
    rom.output = 6; fallback = 1;
    model_load(0);
    uint32_t before = applied[M_OUTPUT];
    CHECK(model()->output == 6 && model_save() == 0 && rom.output == 6);
    CHECK(model_set(M_OUTPUT, 6) == 0 && applied[M_OUTPUT] == before + 1 && !fallback);
    CHECK(model_set(M_OUTPUT, 6) == 0 && applied[M_OUTPUT] == before + 1);
    rom.output = 0; applied[M_OUTPUT] = before;
    model_load(0);
    for (int i = 0; i < N_MODEL; i++) CHECK(!applied[i]);       /* loading applies nothing */
    model_load(1);
    CHECK(model()->ffc == FFC_CAMERA && rom.ffc == FFC_CAMERA && saves == 1);

    /* Every item and value by command, each applied once; none past the end. */
    for (uint32_t i = 0; i < N_MODEL; i++) {
        CHECK(run(FW_CMD_OP_COUNT, i, 0) == 0 && reply == model_count(i) && reply > 1);
        CHECK(run(FW_CMD_OP_LABEL, i, 0) == 0 && model_label(i)[0]);
        for (uint32_t v = 0, n = model_count(i); v < n; v++) {
            uint32_t was = applied[i], same = model_get(i) == v;
            CHECK(run(FW_CMD_OP_SET, i, v) == 0 && reply == v && model_get(i) == v);
            CHECK(applied[i] == was + !same);
            CHECK(run(FW_CMD_OP_NAME, i, v) == 0 && model_name(i, v)[0]);
        }
        uint32_t was = model_get(i);
        CHECK(run(FW_CMD_OP_SET, i, model_count(i)) == -1 && model_get(i) == was);
        CHECK(run(FW_CMD_OP_NAME, i, model_count(i)) == -1);
    }
    CHECK(run(FW_CMD_OP_COUNT, N_MODEL, 0) == 0 && reply == 0);
    CHECK(run(FW_CMD_OP_SET, N_MODEL, 0) == -1 && run(FW_CMD_OP_GET, 255, 0) == -1);
    CHECK(run(FW_CMD_OP_LABEL, N_MODEL, 0) == -1 && run(99, 0, 0) == -1);
    CHECK(saves == 1);                                          /* none of it saved */
    CHECK(run(FW_CMD_OP_DEFAULTS, 0, 0) == 0 && model()->palette == 4 && model()->output == 0);
    CHECK(run(FW_CMD_OP_SAVE, 0, 0) == 0 && saves == 1);        /* as saved already */

    /* The menu: groups, a group's settings, a setting's values. Moving through an output's only
     * moves the cursor; hold A uses it. */
    menu_event(BTN_A_HOLD);
    CHECK(menu()->level == MENU_GROUPS && menu()->group == 0);
    menu_event(BTN_A_PRESS); CHECK(menu()->group == 0);
    for (int i = 0; i < 9; i++) menu_event(BTN_B_PRESS);
    CHECK(menu()->group == N_GROUPS - 1);
    menu_event(BTN_A_HOLD);
    CHECK(menu()->level == MENU_ITEMS && menu_row() == M_OUTPUT);
    menu_event(BTN_A_HOLD);
    before = applied[M_OUTPUT];
    menu_event(BTN_B_PRESS); menu_event(BTN_B_PRESS);
    CHECK(menu()->level == MENU_VALUES && menu()->value == 2 && model()->output == 0);
    uint32_t rev = model_revision();
    CHECK(run(FW_CMD_OP_SET, M_OUTPUT, 5) == 0 && run(FW_CMD_OP_SET, M_PALETTE, 2) == 0);
    CHECK(model_revision() != rev);                             /* the view draws it again */
    CHECK(menu()->level == MENU_VALUES && menu()->value == 2 && model()->output == 5);
    menu_event(BTN_B_HOLD);                                     /* back: as it was */
    CHECK(menu()->level == MENU_ITEMS && model()->output == 5 && applied[M_OUTPUT] == before + 1);
    menu_event(BTN_A_HOLD); CHECK(menu()->value == 5);
    menu_event(BTN_B_PRESS); menu_event(BTN_B_PRESS); CHECK(menu()->value == 0);    /* round */
    menu_event(BTN_A_PRESS); CHECK(menu()->value == 6 && model()->output == 5);
    menu_event(BTN_A_HOLD);
    CHECK(menu()->level == MENU_ITEMS && model()->output == 6 && rom.output == 6 && rom.palette == 2);

    /* The others are applied as they are moved to, on from the host's value, and saved after. */
    menu_event(BTN_B_HOLD); menu_event(BTN_A_PRESS); menu_event(BTN_A_PRESS);
    menu_event(BTN_A_HOLD); menu_event(BTN_A_HOLD);
    CHECK(menu()->level == MENU_VALUES && menu_row() == M_PALETTE && menu()->value == 2);
    menu_event(BTN_B_PRESS); CHECK(model()->palette == 3 && rom.palette == 2);
    CHECK(run(FW_CMD_OP_SET, M_PALETTE, 9) == 0 && menu()->value == 9);
    menu_event(BTN_B_PRESS); CHECK(model()->palette == 0);
    menu_event(BTN_B_PRESS); menu_event(BTN_B_HOLD);
    CHECK(menu()->level == MENU_ITEMS && rom.palette == 1);

    /* Every row can be reached; the action; the time-out; and it opens again where it was. */
    uint32_t seen = 0;
    for (uint32_t g = 0; g < N_GROUPS; g++)
        for (uint32_t i = 0; i < MENU[g].n; i++)
            seen |= MENU[g].rows[i] == ROW_RUN_FFC ? 1u << 31 : 1u << MENU[g].rows[i];
    CHECK(seen == (1u << 31 | ((1u << N_MODEL) - 1)));
    menu_event(BTN_B_HOLD); menu_event(BTN_B_PRESS); menu_event(BTN_A_HOLD);
    for (int i = 0; i < 9; i++) menu_event(BTN_B_PRESS);
    CHECK(menu_row() == ROW_RUN_FFC);
    menu_event(BTN_A_HOLD);
    CHECK(ffcs == 1 && menu()->level == MENU_ITEMS);
    menu_poll(1000); menu_poll(20999); CHECK(menu()->level == MENU_ITEMS);
    CHECK(run(FW_CMD_OP_SET, M_PALETTE, 3) == 0);               /* (not a touch) */
    menu_poll(21000); CHECK(menu()->level == MENU_HIDDEN);
    menu_event(BTN_A_HOLD); CHECK(menu()->level == MENU_GROUPS && menu_row() == ROW_RUN_FFC);
    menu_event(BTN_B_HOLD); CHECK(menu()->level == MENU_HIDDEN);

    /* Hidden, hold B hands over the USB (in the menu it has only gone back); nothing is saved. */
    CHECK(usb_toggles == 0);
    uint32_t saves_was = saves;
    menu_event(BTN_B_HOLD); menu_event(BTN_B_HOLD);
    CHECK(usb_toggles == 2 && menu()->level == MENU_HIDDEN && saves == saves_was);

    /* Hidden, a press of B goes through the widgets, round; that alone is saved, once it is left
     * alone. */
    CHECK(run(FW_CMD_OP_SET, M_WIDGETS, 0) == 0 && run(FW_CMD_OP_SET, M_PALETTE, 5) == 0);
    uint32_t n_saves = saves;
    for (uint32_t i = 1; i <= N_WIDGETS + 2; i++) {
        menu_event(BTN_B_PRESS);
        CHECK(model()->widgets == i % N_WIDGETS && menu()->level == MENU_HIDDEN);
    }
    menu_poll(30000); menu_poll(31999); CHECK(saves == n_saves);
    menu_poll(32000); menu_poll(60000);
    CHECK(saves == n_saves + 1 && rom.widgets == 2 && rom.palette != 5 && model()->palette == 5);
    CHECK(run(FW_CMD_OP_SET, M_PALETTE, 3) == 0);

    /* Failures are reported; the host tools' hold on the video is respected. */
    eeprom_ok = 0;
    CHECK(run(FW_CMD_OP_SAVE, 0, 0) == -1);
    eeprom_ok = 1;
    CHECK(run(FW_CMD_OP_SAVE, 0, 0) == 0 && rom.palette == 3);
    CHECK(run(FW_CMD_OP_FFC, 0, 0) == 0 && ffcs == 2);
    camera_ok = 0;
    CHECK(run(FW_CMD_OP_FFC, 0, 0) == -1 && ffcs == 3);
    CHECK(run(FW_CMD_OP_BOARD, 0, 0) == 0);
    ctrl = 1;
    CHECK(run(FW_CMD_OP_SET, M_PALETTE, 1) == -1 && model()->palette == 3);
    CHECK(run(FW_CMD_OP_FFC, 0, 0) == -1 && ffcs == 3);
    CHECK(run(FW_CMD_OP_GET, M_PALETTE, 0) == 0 && reply == 3);
    cmd = 0; reply = 7; command_poll(); CHECK(reply == 7);      /* no command: nothing done */
    printf("model: %s\n", bad ? "FAILED" : "ok");
    return bad;
}
