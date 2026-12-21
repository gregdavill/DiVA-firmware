#include "ui.h"
#include "agc.h"
#include "app.h"
#include "buttons.h"
#include "diva.h"
#include "font.h"
#include "gfx.h"
#include "palettes.h"
#include "timing.h"

static const char *const OFF_ON[] = { "Off", "On" };
static const char *const ZOOM[] = { "1x", "2x" };

struct item {
    const char *label;
    const char *const *names;   /* the values' names; none: an action */
    uint8_t count;
    uint8_t *value;
    void (*apply)(void);
};

static const struct item ITEMS[] = {
    { "Colour palette", PALETTE_NAMES, N_PALETTES, &settings.palette, app_apply_palette },
    { "Contrast",       AGC_NAMES,     N_AGC,      &settings.agc,     app_apply_agc },
    { "Zoom",           ZOOM,          2,          &settings.zoom,    app_apply_zoom },
    { "Averager",       OFF_ON,        2,          &settings.averager, app_apply_averager },
    { "Flat field correction", 0,      0,          0,                 app_run_ffc },
    { "Status panel",   OFF_ON,        2,          &settings.debug,   app_apply_debug },
};
#define N_ITEMS (sizeof ITEMS / sizeof ITEMS[0])

enum { HIDDEN, BROWSE, EDIT };
static int state = HIDDEN;
static unsigned sel;
static int dirty = 1;
static uint32_t menu_deadline;
static const char *toast_msg;
static uint32_t toast_num, toast_until;
static int toast_on;
static uint32_t status_frame;

#define MENU_IDLE_MS 20000u

void ui_init(void) { dirty = 1; }

void ui_toast(const char *msg, uint32_t num, uint32_t ms)
{
    toast_msg = msg;
    toast_num = num;
    toast_until = deadline_ms(ms);
    toast_on = 1;
    dirty = 1;
}

static void step(const struct item *it, int dir)
{
    if (!it->count)
        return;
    uint8_t v = *it->value;
    v = dir > 0 ? (uint8_t)((v + 1) % it->count) : (uint8_t)((v + it->count - 1) % it->count);
    *it->value = v;
    it->apply();
}

void ui_event(uint32_t ev)
{
    menu_deadline = deadline_ms(MENU_IDLE_MS);
    dirty = 1;
    const struct item *it = &ITEMS[sel];
    switch (state) {
    case HIDDEN:
        if (ev & BTN_A_HOLD)
            state = BROWSE;
        else if (ev & BTN_B_HOLD) {
            settings.debug ^= 1;
            app_apply_debug();
        }
        break;
    case BROWSE:
        if ((ev & BTN_A_PRESS) && sel > 0)
            sel--;
        if ((ev & BTN_B_PRESS) && sel + 1 < N_ITEMS)
            sel++;
        if (ev & BTN_A_HOLD) {
            if (ITEMS[sel].count)
                state = EDIT;
            else
                ITEMS[sel].apply();
        }
        if (ev & BTN_B_HOLD)
            state = HIDDEN;
        break;
    case EDIT:
        if (ev & BTN_A_PRESS)
            step(it, +1);
        if (ev & BTN_B_PRESS)
            step(it, -1);
        if (ev & (BTN_B_HOLD | BTN_A_HOLD)) {
            state = BROWSE;
            app_settings_done();
        }
        break;
    }
}

/* ---- Drawing ---- */

#define MENU_W   440
#define TITLE_H  48
#define ROW_H    32
#define FOOT_H   38

static void draw_menu(void)
{
    int h = TITLE_H + (int)N_ITEMS * ROW_H + FOOT_H;
    int x = (GFX_W - MENU_W) / 2, y = (GFX_H - h) / 2;
    gfx_panel(x, y, MENU_W, h, 12);
    gfx_text(x + 22, y + 16, "Settings", R_TEXT);
    const char *brand = "DiVA";
    gfx_text(x + MENU_W - 22 - gfx_text_width(brand), y + 16, brand, R_DIM);
    gfx_fill(x + 16, y + TITLE_H - 4, MENU_W - 32, 1, C_RULE);

    for (unsigned i = 0; i < N_ITEMS; i++) {
        const struct item *it = &ITEMS[i];
        int ry = y + TITLE_H + (int)i * ROW_H;
        int on = i == sel;
        if (on)
            gfx_box(x + 10, ry + 1, MENU_W - 20, ROW_H - 2, 7, C_BAR, R_BAR_EDGE);
        gfx_text(x + 22, ry + 8, it->label, on ? R_BAR_TEXT : R_TEXT);
        const char *v = it->count ? it->names[*it->value] : SYM_RIGHT;
        int vw = gfx_text_width(v);
        int vx = x + MENU_W - 22 - vw;
        if (on && state == EDIT) {
            int aw = gfx_text_width(SYM_LEFT);
            int cw = vw + 2 * aw + 24;
            int cx = x + MENU_W - 16 - cw;
            gfx_box(cx, ry + 4, cw, ROW_H - 8, 6, C_CHIP, R_CHIP_EDGE);
            gfx_text(cx + 6, ry + 8, SYM_LEFT, R_CHIP_TEXT);
            gfx_text(cx + 12 + aw, ry + 8, v, R_CHIP_TEXT);
            gfx_text(cx + cw - 6 - aw, ry + 8, SYM_RIGHT, R_CHIP_TEXT);
        } else {
            gfx_text(vx, ry + 8, v, on ? R_BAR_TEXT : (it->count ? R_ACCENT : R_DIM));
        }
    }
    int fy = y + h - FOOT_H;
    gfx_fill(x + 16, fy + 4, MENU_W - 32, 1, C_RULE);
    const char *help = state == EDIT ? "A / B  change      hold B  done"
                                     : "A / B  move      hold A  change      hold B  close";
    gfx_text(x + (MENU_W - gfx_text_width(help)) / 2, fy + 13, help, R_DIM);
}

/* A label and a number (or text) on a status line. */
static int line(int x, int y, int w, const char *label, const char *text, uint32_t num,
                uint8_t ramp)
{
    gfx_text(x, y, label, R_DIM);
    char buf[12];
    const char *v = text ? text : gfx_fmt_num(buf, num);
    gfx_text(x + w - gfx_text_width(v), y, v, ramp);
    return y + 22;
}

/* `s` onto the end of the string at `p`; returns its new end. */
static char *put(char *p, const char *s)
{
    while (*p)
        p++;
    while ((*p = *s++))
        p++;
    return p;
}

/* 0.1 K as "49.1 °C". */
static char *fmt_dk(char *buf, uint32_t dk)
{
    int32_t dc = (int32_t)dk - 2732;
    char num[12];
    buf[0] = 0;
    if (dc < 0) {
        put(buf, "-");
        dc = -dc;
    }
    put(buf, gfx_fmt_num(num, (uint32_t)dc / 10));
    char frac[3] = { '.', (char)('0' + dc % 10), 0 };
    put(buf, frac);
    put(buf, " " SYM_DEGREE "C");
    return buf;
}

static void draw_status(void)
{
    int rows = have_camera ? 10 : 7;
    int x = 24, y = 24, w = 280, h = 12 + rows * 22 + 34;
    gfx_panel(x, y, w, h, 10);
    gfx_text(x + 16, y + 12, "Status", R_TEXT);
    int ly = y + 40, lx = x + 16, lw = w - 32;
    ly = line(lx, ly, lw, "Camera", have_camera ? (camera.width == 640 ? "Boson 640" : "Boson 320")
                                                : "none", 0, have_camera ? R_GOOD : R_WARN);
    ly = line(lx, ly, lw, "Display frame", 0, gfx_frames(), R_TEXT);
    if (have_camera) {
        struct boson_telem t;
        char buf[24];
        boson_telemetry(&t);
        ly = line(lx, ly, lw, "Camera frame", 0, t.frame, R_TEXT);
        ly = line(lx, ly, lw, "Sensor", fmt_dk(buf, t.fpa_dk), 0, R_TEXT);
        if (t.ffc_state == 2)
            ly = line(lx, ly, lw, "Last FFC", "now", 0, R_ACCENT);
        else {
            /* seconds since, at 60 frames a second */
            gfx_fmt_num(buf, (t.frame - t.ffc_frame) / 60);
            put(buf, " s ago");
            ly = line(lx, ly, lw, "Last FFC", t.ffc_state ? buf : "never", 0, R_TEXT);
        }
    }
    ly = line(lx, ly, lw, "Camera frames", 0, boson_status_frames_get(), R_TEXT);
    ly = line(lx, ly, lw, "Shown", 0, video_show_shown_get(), R_TEXT);
    uint32_t bad = video_show_late_get() + video_write_dropped_get();
    ly = line(lx, ly, lw, "Late / dropped", 0, bad, bad ? R_WARN : R_TEXT);
    const struct agc_stats *a = agc_stats();
    ly = line(lx, ly, lw, "Range low", 0, a->lo, R_TEXT);
    line(lx, ly, lw, "Range high", 0, a->hi, R_TEXT);
}

static void draw_toast(void)
{
    char num[12];
    const char *n = toast_num != NO_NUM ? gfx_fmt_num(num, toast_num) : "";
    int tw = gfx_text_width(toast_msg) + (*n ? 8 + gfx_text_width(n) : 0);
    int w = tw + 40, h = 40, x = (GFX_W - w) / 2, y = GFX_H - 96;
    gfx_panel(x, y, w, h, 12);
    int tx = x + 20 + gfx_text(x + 20, y + 12, toast_msg, R_TEXT);
    if (*n)
        gfx_text(tx + 8, y + 12, n, R_ACCENT);
}

void ui_redraw(void)
{
    gfx_begin();
    if (settings.debug)
        draw_status();
    if (state != HIDDEN)
        draw_menu();
    if (toast_on)
        draw_toast();
    gfx_end();
    dirty = 0;
}

void ui_poll(void)
{
    if (state != HIDDEN && time_after(menu_deadline)) {
        state = HIDDEN;
        dirty = 1;
    }
    if (toast_on && time_after(toast_until)) {
        toast_on = 0;
        dirty = 1;
    }
    /* The status panel, every frame: drawn for each frame start (the scene takes a few ms). */
    if (settings.debug && gfx_frames() != status_frame) {
        status_frame = gfx_frames();
        dirty = 1;
    }
    if (dirty)
        ui_redraw();
}
