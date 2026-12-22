#include "ui.h"
#include "agc.h"
#include "app.h"
#include "buttons.h"
#include "display.h"
#include "diva.h"
#include "font.h"
#include "gfx.h"
#include "palettes.h"
#include "timing.h"

static const char *const OFF_ON[] = { "Off", "On" };

struct item {
    const char *label;
    const char *const *names;   /* the values' names; none: an action */
    uint8_t count;
    uint8_t *value;
    void (*apply)(void);
};

static struct item ITEMS[] = {
    { "Colour palette", PALETTE_NAMES, N_PALETTES, &settings.palette, app_apply_palette },
    { "Contrast",       AGC_NAMES,     N_AGC,      &settings.agc,     app_apply_agc },
    { "Scaling",        SCALE_NAMES,   N_SCALE,    &settings.scaling, app_apply_scaling },
    { "Smoothing",      OFF_ON,        2,          &settings.smooth,  app_apply_scaling },
    { "Output",         OUTPUT_NAMES,  0,          &settings.output,  app_apply_output },
    { "Averager",       OFF_ON,        2,          &settings.averager, app_apply_averager },
    { "Auto FFC",       FFC_NAMES,     N_FFC,      &settings.ffc,     app_apply_ffc },
    { "Run FFC now",    0,             0,          0,                 app_run_ffc },
    { "Status",         STATUS_NAMES,  N_STATUS,   &settings.status,  app_apply_debug },
};
#define OUTPUT_ITEM 4
#define N_ITEMS (sizeof ITEMS / sizeof ITEMS[0])

enum { HIDDEN, BROWSE, EDIT };
static int state = HIDDEN;
static unsigned sel;
static int dirty = 1;
static uint32_t menu_deadline;
static const char *toast_msg;
static uint32_t toast_num, toast_until;
static int toast_on;
static uint32_t status_frame, debug_drawn;

#define MENU_IDLE_MS 20000u

void ui_init(void)
{
    ITEMS[OUTPUT_ITEM].count = app_output_count();
    dirty = 1;
}

static uint8_t last_status = STATUS_PANEL;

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
        else if (ev & BTN_B_HOLD) {          /* the status readout on and off */
            if (settings.status)
                last_status = settings.status;
            settings.status = settings.status ? STATUS_OFF : last_status;
            app_apply_debug();
        }
        break;
    case BROWSE:
        if ((ev & BTN_A_PRESS) && sel > 0)
            sel--;
        if ((ev & BTN_B_PRESS) && sel + 1 < N_ITEMS)
            sel++;
        if (ev & BTN_A_HOLD) {
            if (ITEMS[sel].names)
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

#define MENU_W   400
#define STATUS_RIGHT (16 + 264)  /* the status panel's right edge */
#define TITLE_H  40
#define ROW_H    30
#define FOOT_H   32
#define PAD      16             /* text from a panel's edge */
#define TEXT_DY  6              /* text's top in a row */

static void draw_menu(void)
{
    int h = TITLE_H + (int)N_ITEMS * ROW_H + FOOT_H;
    int x = (gfx_w - MENU_W) / 2, y = (gfx_h - h) / 2;
    if ((settings.status == STATUS_PANEL || settings.status == STATUS_DEBUG) && x < STATUS_RIGHT + 16)
        x = STATUS_RIGHT + 16;                /* beside the status panel (panels never overlap) */
    gfx_panel(x, y, MENU_W, h, 8);
    gfx_text(x + PAD, y + 11, "Settings", R_TEXT);
    const char *brand = "DiVA";
    gfx_text(x + MENU_W - PAD - gfx_text_width(brand), y + 11, brand, R_DIM);
    gfx_fill(x + 8, y + TITLE_H - 3, MENU_W - 16, 1, C_RULE);

    for (unsigned i = 0; i < N_ITEMS; i++) {
        const struct item *it = &ITEMS[i];
        int ry = y + TITLE_H + (int)i * ROW_H;
        int on = i == sel;
        if (on)
            gfx_box(x + 6, ry + 1, MENU_W - 12, ROW_H - 2, 5, C_BAR, R_BAR_EDGE);
        gfx_text(x + PAD, ry + TEXT_DY, it->label, on ? R_BAR_TEXT : R_TEXT);
        const char *v = it->names ? it->names[*it->value] : SYM_RIGHT;
        int unlisted = i == OUTPUT_ITEM && !app_output_listed(settings.output);   /* dimmed */
        int vw = gfx_text_width(v);
        int vx = x + MENU_W - PAD - vw;
        if (on && state == EDIT) {
            int aw = gfx_text_width(SYM_LEFT);
            int cw = vw + 2 * aw + 20;
            int cx = x + MENU_W - 9 - cw;
            gfx_box(cx, ry + 3, cw, ROW_H - 6, 4, C_CHIP, R_CHIP_EDGE);
            gfx_text(cx + 5, ry + TEXT_DY, SYM_LEFT, R_CHIP_TEXT);
            gfx_text(cx + 10 + aw, ry + TEXT_DY, v, unlisted ? R_DIM : R_CHIP_TEXT);
            gfx_text(cx + cw - 5 - aw, ry + TEXT_DY, SYM_RIGHT, R_CHIP_TEXT);
        } else {
            gfx_text(vx, ry + TEXT_DY, v, unlisted ? R_DIM : on ? R_BAR_TEXT
                                          : it->names ? R_ACCENT : R_DIM);
        }
    }
    int fy = y + h - FOOT_H;
    gfx_fill(x + 8, fy + 2, MENU_W - 16, 1, C_RULE);
    const char *help = state == EDIT ? "A / B  change     hold B  done"
                                     : "A / B  move     hold A  change     hold B  close";
    gfx_text(x + (MENU_W - gfx_text_width(help)) / 2, fy + 9, help, R_DIM);
}

#define LINE_H 21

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

/* `v` with `places` decimals (its last digits), then `unit`: 74250 as "74.250 MHz". */
static char *fmt_fixed(char *buf, uint32_t v, int places, const char *unit)
{
    uint32_t one = 1;
    for (int i = 0; i < places; i++)
        one *= 10;
    char frac[12];
    uint32_t f = v % one;
    frac[0] = '.';
    for (int i = places; i > 0; i--, f /= 10)
        frac[i] = (char)('0' + f % 10);
    frac[places ? places + 1 : 0] = 0;
    put(put(gfx_fmt_num(buf, v / one), frac), unit);
    return buf;
}

/* Numbers with `sep` between: "110 / 40 / 220". */
static char *fmt_list(char *buf, const char *sep, const uint32_t *v, int n)
{
    char num[12];
    buf[0] = 0;
    for (int i = 0; i < n; i++) {
        if (i)
            put(buf, sep);
        put(buf, gfx_fmt_num(num, v[i]));
    }
    return buf;
}

static char *fmt_hex(char *buf, uint32_t v)
{
    buf[0] = '0';
    buf[1] = 'x';
    for (int i = 0; i < 8; i++)
        buf[2 + i] = "0123456789abcdef"[(v >> (28 - 4 * i)) & 15u];
    buf[10] = 0;
    return buf;
}

static const char *camera_name(void)
{
    return !have_camera ? "none" : camera.width == 640 ? "Boson 640"
         : camera.width == 320 ? "Boson 320" : "bad size";
}

static uint8_t camera_ramp(void)
{
    return have_camera && (camera.width == 640 || camera.width == 320) ? R_GOOD : R_WARN;
}

/* The external sync's rate: a pulse a frame, or two (the averager's, app_apply_sync). */
static const char *fmt_sync(char *buf)
{
    if (!have_camera || !camera.ext_sync)
        return "off";
    return fmt_fixed(buf, app_display_mhz() * (boson_ctrl_double_rate_get() ? 2 : 1), 3, " Hz");
}

/* The readouts: a label, and a value (text, or a number) in a ramp. */
struct readout {
    const char *label, *text;
    uint32_t num;
    uint8_t ramp;
};
#define MAX_READOUTS 21      /* what fits above a notice at 800x600 */
#define N_BUFS 20
#define ADD(l, t, v, c) (r[n] = (struct readout){ (l), (t), (v), (c) }, n++)

static int readouts(struct readout *r, char bufs[][28], int bar)
{
    int n = 0;
    int telem = have_camera && camera.telemetry;
    if (!bar || !have_camera)
        ADD("Camera", camera_name(), 0, camera_ramp());
    if (have_camera)
        ADD("Synced to", fmt_sync(bufs[6]), 0, R_TEXT);
    ADD(bar ? "Display" : "Display frame", 0, gfx_frames(), R_TEXT);
    if (telem) {
        struct boson_telem t;
        boson_telemetry(&t);
        ADD(bar ? "Camera" : "Camera frame", 0, t.frame, R_TEXT);
        ADD("Sensor", fmt_dk(bufs[0], t.fpa_dk), 0, R_TEXT);
        int32_t age = app_ffc_age_s();
        if (t.ffc_state == 2)
            ADD("Last FFC", "now", 0, R_ACCENT);
        else if (age < 0)
            ADD("Last FFC", "never", 0, R_TEXT);
        else {
            uint32_t sec = (uint32_t)age;
            bufs[1][0] = 0;
            gfx_fmt_num(bufs[1], sec < 120 ? sec : sec / 60);
            put(bufs[1], sec < 120 ? " s ago" : " min ago");
            ADD("Last FFC", bufs[1], 0, R_TEXT);
        }
    }
    if (!bar)
        ADD("Camera frames", 0, boson_status_frames_get(), R_TEXT);
    ADD("Shown", 0, video_show_shown_get(), R_TEXT);
    uint32_t late = count_since(C_LATE), dropped = count_since(C_DROPPED);
    bufs[2][0] = 0;
    put(put(gfx_fmt_num(bufs[2], late), " / "), gfx_fmt_num(bufs[3], dropped));
    ADD("Late / dropped", bufs[2], 0, late | dropped ? R_WARN : R_TEXT);
    uint32_t skipped = count_since(C_SKIPPED), repeated = count_since(C_REPEATED);
    bufs[4][0] = 0;
    put(put(gfx_fmt_num(bufs[4], skipped), " / "), gfx_fmt_num(bufs[5], repeated));
    ADD(bar ? "Skipped / rep." : "Skipped / repeated", bufs[4], 0,
        skipped | repeated ? R_WARN : R_TEXT);
    if (!bar) {
        const struct agc_stats *a = agc_stats();
        ADD("Range low", 0, a->lo, R_TEXT);
        ADD("Range high", 0, a->hi, R_TEXT);
    }
    return n;
}

/* The output's frame, its clocks, and what the camera is synced to: "set" from the registers,
 * "measured" from the frame interrupts and the camera's telemetry. */
static int debug_readouts(struct readout *r, char bufs[][28])
{
    int n = 0, b = 0;
    uint32_t h[] = { raster_h0_active_get(), raster_h0_front_get(), raster_h1_sync_get(),
                     raster_h1_back_get() };
    uint32_t v[] = { raster_v0_active_get(), raster_v0_front_get(), raster_v1_sync_get(),
                     raster_v1_back_get() };
    uint32_t active[] = { h[0], v[0] };
    uint32_t total[] = { h[0] + h[1] + h[2] + h[3], v[0] + v[1] + v[2] + v[3] };
    uint32_t drawn[] = { scale_out_out_w_get(), scale_out_out_h_get() };
    uint32_t at[] = { video_window_x0_get(), video_window_y0_get() };
    ADD("Active", fmt_list(bufs[b++], " x ", active, 2), 0, R_TEXT);
    ADD("Total", fmt_list(bufs[b++], " x ", total, 2), 0, R_TEXT);
    ADD("H front/sync/back", fmt_list(bufs[b++], "/", h + 1, 3), 0, R_TEXT);
    ADD("V front/sync/back", fmt_list(bufs[b++], "/", v + 1, 3), 0, R_TEXT);
    bufs[b][0] = 0;
    put(put(bufs[b], raster_h1_positive_get() ? "+H " : "-H "),
        raster_v1_positive_get() ? "+V" : "-V");
    ADD("Sync polarity", bufs[b++], 0, R_TEXT);
    ADD("Picture size", fmt_list(bufs[b++], " x ", drawn, 2), 0, R_TEXT);
    ADD("Picture at", fmt_list(bufs[b++], ", ", at, 2), 0, R_TEXT);
    ADD("Pixel clock", fmt_fixed(bufs[b++], app_pixel_hz(), 6, " MHz"), 0, R_TEXT);
    uint32_t nco = app_nco_hz();
    ADD("NCO", nco ? fmt_fixed(bufs[b++], nco, 6, " MHz") : "none", 0, R_TEXT);
    if (nco)
        ADD("NCO word", fmt_hex(bufs[b++], NCO_INC), 0, R_TEXT);
    ADD("Line rate", fmt_fixed(bufs[b++], app_line_hz(), 3, " kHz"), 0, R_TEXT);
    ADD("Frame rate, set", fmt_fixed(bufs[b++], app_display_mhz(), 3, " Hz"), 0, R_TEXT);
    uint32_t m = app_measured_mhz();
    ADD("Measured", m ? fmt_fixed(bufs[b++], m, 3, " Hz") : "...", 0, R_ACCENT);
    ADD("Camera", camera_name(), 0, camera_ramp());
    if (have_camera) {
        uint32_t hz = app_camera_hz();
        ADD("Synced to", fmt_sync(bufs[b++]), 0, R_TEXT);
        ADD("Camera core", hz ? fmt_fixed(bufs[b++], hz, 0, " Hz") : "...", 0, R_ACCENT);
        ADD("Port repeats", 0, boson_repeats_repeats_get(), R_TEXT);
    }
    const struct edid *e = &display.edid;
    ADD("Monitor", !display.present ? "none" : e->name[0] ? e->name : "unnamed", 0, R_TEXT);
    if (display.present && e->valid) {
        uint32_t modes = 0;
        for (int m = 0; m < N_MODES; m++)
            modes += e->listed >> m & 1;
        put(gfx_fmt_num(bufs[b], modes), " of our modes");
        ADD("EDID", bufs[b++], 0, R_TEXT);
    } else {
        ADD("EDID", display.present ? "bad" : "none", 0, display.present ? R_WARN : R_TEXT);
    }
    uint32_t late[] = { count_since(C_LATE), count_since(C_DROPPED) };
    uint32_t skip[] = { count_since(C_SKIPPED), count_since(C_REPEATED) };
    ADD("Late / dropped", fmt_list(bufs[b++], " / ", late, 2), 0,
        late[0] | late[1] ? R_WARN : R_TEXT);
    ADD("Skipped / repeated", fmt_list(bufs[b++], " / ", skip, 2), 0,
        skip[0] | skip[1] ? R_WARN : R_TEXT);
    return n;
}
#undef ADD

static void draw_status(void)
{
    struct readout r[MAX_READOUTS];
    char bufs[N_BUFS][28];
    int debug = settings.status == STATUS_DEBUG;
    int n = debug ? debug_readouts(r, bufs) : readouts(r, bufs, 0);
    int x = 16, y = 16, w = 264, h = 34 + n * LINE_H + 8;
    gfx_panel(x, y, w, h, 8);
    gfx_text(x + 12, y + 8, debug ? "Output" : "Status", R_TEXT);
    gfx_fill(x + 8, y + 31, w - 16, 1, C_RULE);
    int ly = y + 37, lx = x + 12, lw = w - 24;
    for (int i = 0; i < n; i++)
        ly = line(lx, ly, lw, r[i].label, r[i].text, r[i].num, r[i].ramp);
}

/* The frame counters along the top or the bottom of the screen: as many rows as they need,
 * each readout "label value", the value in the monospaced font. */
#define BAR_GAP   28
#define BAR_EDGE  12
static void draw_bar(int bottom)
{
    struct readout r[MAX_READOUTS];
    char bufs[N_BUFS][28], nums[MAX_READOUTS][12];
    int n = readouts(r, bufs, 1);
    int rx[MAX_READOUTS], row[MAX_READOUTS], rows = 1, cx = BAR_EDGE;
    for (int i = 0; i < n; i++) {
        if (!r[i].text)
            r[i].text = gfx_fmt_num(nums[i], r[i].num);
        int w = gfx_text_width(r[i].label) + 8 + gfx_mono_width(r[i].text);
        if (cx > BAR_EDGE && cx + w > gfx_w - BAR_EDGE) {
            rows++;
            cx = BAR_EDGE;
        }
        rx[i] = cx;
        row[i] = rows - 1;
        cx += w + BAR_GAP;
    }
    int h = rows * LINE_H + 10, y = bottom ? gfx_h - h : 0;
    gfx_panel(0, y, gfx_w, h, 0);
    for (int i = 0; i < n; i++) {
        int ty = y + 5 + row[i] * LINE_H;
        int lw = gfx_text(rx[i], ty, r[i].label, R_DIM);
        gfx_mono(rx[i] + lw + 8, ty, r[i].text, r[i].ramp);
    }
}

static void draw_toast(void)
{
    char num[12];
    const char *n = toast_num != NO_NUM ? gfx_fmt_num(num, toast_num) : "";
    int tw = gfx_text_width(toast_msg) + (*n ? 6 + gfx_mono_width(n) : 0);
    int w = tw + 2 * PAD, h = 34, x = (gfx_w - w) / 2, y = gfx_h - 90;
    gfx_panel(x, y, w, h, 8);
    int tx = x + PAD + gfx_text(x + PAD, y + 8, toast_msg, R_TEXT);
    if (*n)
        gfx_mono(tx + 6, y + 8, n, R_ACCENT);
}

void ui_redraw(void)
{
    gfx_begin();
    if (settings.status == STATUS_PANEL || settings.status == STATUS_DEBUG)
        draw_status();
    else if (settings.status == STATUS_TOP || settings.status == STATUS_BOTTOM)
        draw_bar(settings.status == STATUS_BOTTOM);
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
    if (settings.status == STATUS_DEBUG) {         /* a longer scene, slower values */
        if (UPTIME - debug_drawn >= 250u * CYCLES_MS) {   /* right however old, unlike a deadline */
            debug_drawn = UPTIME;
            dirty = 1;
        }
    } else if (settings.status && gfx_frames() != status_frame) {
        status_frame = gfx_frames();
        dirty = 1;
    }
    if (dirty)
        ui_redraw();
}
