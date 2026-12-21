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

#define MENU_W   360
#define TITLE_H  34
#define ROW_H    26
#define FOOT_H   28
#define PAD      14             /* text from a panel's edge */

static void draw_menu(void)
{
    int h = TITLE_H + (int)N_ITEMS * ROW_H + FOOT_H;
    int x = (GFX_W - MENU_W) / 2, y = (GFX_H - h) / 2;
    gfx_panel(x, y, MENU_W, h, 8);
    gfx_text(x + PAD, y + 10, "Settings", R_TEXT);
    const char *brand = "DiVA";
    gfx_text(x + MENU_W - PAD - gfx_text_width(brand), y + 10, brand, R_DIM);
    gfx_fill(x + 8, y + TITLE_H - 3, MENU_W - 16, 1, C_RULE);

    for (unsigned i = 0; i < N_ITEMS; i++) {
        const struct item *it = &ITEMS[i];
        int ry = y + TITLE_H + (int)i * ROW_H;
        int on = i == sel;
        if (on)
            gfx_box(x + 6, ry + 1, MENU_W - 12, ROW_H - 2, 5, C_BAR, R_BAR_EDGE);
        gfx_text(x + PAD, ry + 5, it->label, on ? R_BAR_TEXT : R_TEXT);
        const char *v = it->count ? it->names[*it->value] : SYM_RIGHT;
        int vw = gfx_text_width(v);
        int vx = x + MENU_W - PAD - vw;
        if (on && state == EDIT) {
            int aw = gfx_text_width(SYM_LEFT);
            int cw = vw + 2 * aw + 20;
            int cx = x + MENU_W - 9 - cw;
            gfx_box(cx, ry + 3, cw, ROW_H - 6, 4, C_CHIP, R_CHIP_EDGE);
            gfx_text(cx + 5, ry + 5, SYM_LEFT, R_CHIP_TEXT);
            gfx_text(cx + 10 + aw, ry + 5, v, R_CHIP_TEXT);
            gfx_text(cx + cw - 5 - aw, ry + 5, SYM_RIGHT, R_CHIP_TEXT);
        } else {
            gfx_text(vx, ry + 5, v, on ? R_BAR_TEXT : (it->count ? R_ACCENT : R_DIM));
        }
    }
    int fy = y + h - FOOT_H;
    gfx_fill(x + 8, fy + 2, MENU_W - 16, 1, C_RULE);
    const char *help = state == EDIT ? "A / B  change     hold B  done"
                                     : "A / B  move     hold A  change     hold B  close";
    gfx_text(x + (MENU_W - gfx_text_width(help)) / 2, fy + 8, help, R_DIM);
}

#define LINE_H 18

/* A label and a value (text, or a number) on a status line, the value right-aligned in the
 * monospaced font so that it keeps its place as it changes. */
static int line(int x, int y, int w, const char *label, const char *text, uint32_t num,
                uint8_t ramp)
{
    gfx_text(x, y, label, R_DIM);
    char buf[12];
    const char *v = text ? text : gfx_fmt_num(buf, num);
    gfx_mono(x + w - gfx_mono_width(v), y, v, ramp);
    return y + LINE_H;
}

/* `s` onto the end of the string at `p`; returns its new end. */
/* Frame counts (16-bit, wrapping) since ui_reset_counts, plus its settling time. */
enum { C_LATE, C_DROPPED, C_SKIPPED, C_REPEATED, N_COUNTS };
static uint16_t count_base[N_COUNTS];
static uint32_t count_settle;
static int count_settling;

static void counts_now(uint16_t *c)
{
    c[C_LATE] = video_show_late_get();
    c[C_DROPPED] = video_write_dropped_get();
    c[C_SKIPPED] = video_cadence_skipped_get();
    c[C_REPEATED] = video_cadence_repeated_get();
}

void ui_reset_counts(void)
{
    counts_now(count_base);
    count_settle = deadline_ms(2000);
    count_settling = 1;
}

static uint32_t count_since(int i)
{
    uint16_t c[N_COUNTS];
    counts_now(c);
    if (count_settling) {
        if (time_after(count_settle))
            count_settling = 0;
        for (int k = 0; k < N_COUNTS; k++)
            count_base[k] = c[k];
    }
    return (uint16_t)(c[i] - count_base[i]);
}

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
    put(buf, SYM_DEGREE "C");
    return buf;
}

static void draw_status(void)
{
    int telem = have_camera && camera.telemetry;
    int rows = telem ? 11 : 8;
    int x = 16, y = 16, w = 224, h = 30 + rows * LINE_H + 8;
    gfx_panel(x, y, w, h, 8);
    gfx_text(x + 12, y + 8, "Status", R_TEXT);
    gfx_fill(x + 8, y + 28, w - 16, 1, C_RULE);
    int ly = y + 33, lx = x + 12, lw = w - 24;
    ly = line(lx, ly, lw, "Camera", have_camera ? (camera.width == 640 ? (camera.ext_sync ? "Boson 640, synced" : "Boson 640")
                                                                   : (camera.ext_sync ? "Boson 320, synced" : "Boson 320"))
                                                : "none", 0, have_camera ? R_GOOD : R_WARN);
    ly = line(lx, ly, lw, "Display frame", 0, gfx_frames(), R_TEXT);
    if (telem) {
        struct boson_telem t;
        char buf[24];
        boson_telemetry(&t);
        ly = line(lx, ly, lw, "Camera frame", 0, t.frame, R_TEXT);
        ly = line(lx, ly, lw, "Sensor", fmt_dk(buf, t.fpa_dk), 0, R_TEXT);
        if (t.ffc_state == 2)
            ly = line(lx, ly, lw, "Last FFC", "now", 0, R_ACCENT);
        else {
            /* the time since, at 60 frames a second */
            uint32_t sec = (t.frame - t.ffc_frame) / 60;
            gfx_fmt_num(buf, sec < 120 ? sec : sec / 60);
            put(buf, sec < 120 ? " s ago" : " min ago");
            ly = line(lx, ly, lw, "Last FFC", t.ffc_state ? buf : "never", 0, R_TEXT);
        }
    }
    ly = line(lx, ly, lw, "Camera frames", 0, boson_status_frames_get(), R_TEXT);
    ly = line(lx, ly, lw, "Shown", 0, video_show_shown_get(), R_TEXT);
    char pair[28];
    uint32_t late = count_since(C_LATE), dropped = count_since(C_DROPPED);
    pair[0] = 0;
    put(put(gfx_fmt_num(pair, late), " / "), gfx_fmt_num(pair + 20, dropped));
    ly = line(lx, ly, lw, "Late / dropped", pair, 0, late | dropped ? R_WARN : R_TEXT);
    uint32_t skipped = count_since(C_SKIPPED), repeated = count_since(C_REPEATED);
    put(put(gfx_fmt_num(pair, skipped), " / "), gfx_fmt_num(pair + 20, repeated));
    ly = line(lx, ly, lw, "Skipped / repeated",
              pair, 0, skipped | repeated ? R_WARN : R_TEXT);
    const struct agc_stats *a = agc_stats();
    ly = line(lx, ly, lw, "Range low", 0, a->lo, R_TEXT);
    line(lx, ly, lw, "Range high", 0, a->hi, R_TEXT);
}

static void draw_toast(void)
{
    char num[12];
    const char *n = toast_num != NO_NUM ? gfx_fmt_num(num, toast_num) : "";
    int tw = gfx_text_width(toast_msg) + (*n ? 6 + gfx_mono_width(n) : 0);
    int w = tw + 2 * PAD, h = 30, x = (GFX_W - w) / 2, y = GFX_H - 80;
    gfx_panel(x, y, w, h, 8);
    int tx = x + PAD + gfx_text(x + PAD, y + 7, toast_msg, R_TEXT);
    if (*n)
        gfx_mono(tx + 6, y + 7, n, R_ACCENT);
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
