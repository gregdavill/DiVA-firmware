#include "view.h"
#include "agc.h"
#include "app.h"
#include "board.h"
#include "display.h"
#include "diva.h"
#include "font.h"
#include "gfx.h"
#include "histogram.h"
#include "menu.h"
#include "model.h"
#include "splash.h"
#include "timing.h"
#include "widgets.h"

static int dirty = 1;
static uint32_t seen_revision;
static const char *toast_msg;
static uint32_t toast_num, toast_until;
static int toast_on;
static uint32_t status_frame, debug_drawn, widgets_drawn;

void view_invalidate(void) { dirty = 1; }

void view_toast(const char *msg, uint32_t num, uint32_t ms)
{
    toast_msg = msg;
    toast_num = num;
    toast_until = deadline_ms(ms);
    toast_on = 1;
    dirty = 1;
}

/* ---- Drawing ---- */

#define GROUPS_W 124             /* the menu's columns: the groups, */
#define ITEMS_W  348             /* their settings, */
#define VALUES_W 196             /* and (a panel of its own) a setting's values */
#define MENU_W   (GROUPS_W + ITEMS_W)
#define MENU_GAP 8
#define MENU_ALL (MENU_W + MENU_GAP + VALUES_W)
#define STATUS_W 304
#define STATUS_RIGHT (16 + STATUS_W)     /* the status panel's right edge */
#define TITLE_H  40
#define ROW_H    30
#define FOOT_H   34
#define MENU_H   (TITLE_H + MAX_ROWS * ROW_H + 6 + FOOT_H)
#define PAD      16             /* text from a panel's edge */
#define TEXT_DY  5              /* text's top in a row */

/* The menu stays where it is on the display, whatever status readout is picked in it. Its left
 * edge: in the middle, or to the right of what the status readout has at the
 * left; if there is no room for both, the readout gives way (0 here for `beside`). */
static int menu_x(int *beside)
{
    int status = model()->status;
    int left = status == STATUS_PANEL || status == STATUS_DEBUG ? STATUS_RIGHT + 16
             : status == STATUS_LOG ? 16 + LOG_W + 16 : 0;
    int x = (gfx_w - MENU_ALL) / 2;
    if (gfx_w >= STATUS_RIGHT + 16 + MENU_ALL + 16 && x < STATUS_RIGHT + 16)
        x = STATUS_RIGHT + 16;      /* beside the panel, whether there is one or not */
    *beside = left + MENU_ALL + 16 <= gfx_w;
    return *beside && x < left ? left : x;
}

static int menu_y(void) { return (gfx_h - MENU_H) / 2; }

/* A row's background, for the open level's cursor or for the way there: a bar, or a mark at its
 * edge. Returns the ramp for its text, `plain` if it is neither. */
static uint8_t row_back(int x, int y, int w, int at, int open, uint8_t plain)
{
    if (at && open) {
        gfx_box(x + 6, y + 1, w - 12, ROW_H - 2, 5, C_BAR, R_BAR_EDGE);
        return R_BAR_TEXT;
    }
    if (at)
        gfx_fill(x + 6, y + 7, 3, ROW_H - 14, C_BAR);
    return at ? R_TEXT : plain;
}

static void text_right(int right, int y, const char *s, uint8_t ramp)
{
    gfx_text(right - gfx_text_width(s), y, s, ramp);
}

/* A setting's values, the one in use ticked, beside its row (`y`: the row's top). */
static void draw_values(int x, int y, uint32_t item)
{
    uint32_t n = model_count(item);
    int h = (int)n * ROW_H + 12;
    y -= 6;
    if (y + h > gfx_h - 16)
        y = gfx_h - 16 - h;
    gfx_panel(x, y, VALUES_W, h, 8);
    uint32_t used = item == M_OUTPUT && app_output_fallback() ? 0 : model_get(item);
    for (uint32_t v = 0; v < n; v++) {
        int ry = y + 6 + (int)v * ROW_H;
        uint8_t ramp = row_back(x, ry, VALUES_W, v == menu()->value, 1,
                                item == M_OUTPUT && !app_output_listed(v) ? R_DIM : R_TEXT);
        gfx_text(x + PAD, ry + TEXT_DY, model_name(item, v), ramp);
        if (v == used)
            text_right(x + VALUES_W - PAD, ry + TEXT_DY, SYM_CHECK, ramp == R_BAR_TEXT ? ramp : R_ACCENT);
    }
}

static void draw_menu(void)
{
    const struct menu *m = menu();
    const struct menu_group *g = &MENU[m->group];
    int beside, x = menu_x(&beside), h = MENU_H, y = menu_y();
    int ix = x + GROUPS_W, top = y + TITLE_H;
    gfx_panel(x, y, MENU_W, h, 8);
    gfx_text(x + PAD, y + 11, "Settings", R_TEXT);
    text_right(x + MENU_W - PAD, y + 11, "DiVA", R_DIM);
    gfx_fill(x + 8, top - 3, MENU_W - 16, 1, C_RULE);
    gfx_fill(ix, top + 3, 1, MAX_ROWS * ROW_H - 2, C_RULE);

    for (uint32_t i = 0; i < N_GROUPS; i++) {
        int ry = top + 1 + (int)i * ROW_H;
        gfx_text(x + PAD, ry + TEXT_DY, MENU[i].name,
                 row_back(x, ry, GROUPS_W, i == m->group, m->level == MENU_GROUPS, R_DIM));
    }
    /* The group's settings: seen, but dim, while still among the groups. */
    int in = m->level != MENU_GROUPS, row_y = top;
    for (uint32_t i = 0; i < g->n; i++) {
        uint32_t item = g->rows[i];
        int action = item == ROW_RUN_FFC, ry = top + 1 + (int)i * ROW_H;
        int at = in && i == m->row[m->group];
        if (at)
            row_y = ry;
        uint8_t ramp = row_back(ix, ry, ITEMS_W, at, m->level == MENU_ITEMS, in ? R_TEXT : R_DIM);
        gfx_text(ix + PAD, ry + TEXT_DY, action ? "Run FFC now" : model_label(item), ramp);
        /* The output in use, if the one set does not suit the display. */
        uint32_t v = item == M_OUTPUT && app_output_fallback() ? 0 : model_get(item);
        int plain = !action && in && !(item == M_OUTPUT && !app_output_listed(v));
        text_right(ix + ITEMS_W - PAD, ry + TEXT_DY, action ? SYM_RIGHT : model_name(item, v),
                   ramp == R_BAR_TEXT ? ramp : plain ? R_ACCENT : R_DIM);
    }

    int fy = y + h - FOOT_H;
    gfx_fill(x + 8, fy, MENU_W - 16, 1, C_RULE);
    const char *help = m->level == MENU_GROUPS ? "A / B  move     hold A  open     hold B  close"
        : m->level == MENU_VALUES ? (menu_row() == M_OUTPUT ? "A / B  move     hold A  use     hold B  back"
                                                            : "A / B  change     hold B  done")
        : menu_row() == ROW_RUN_FFC ? "A / B  move     hold A  run     hold B  back"
        : "A / B  move     hold A  change     hold B  back";
    gfx_text(x + (MENU_W - gfx_text_width(help)) / 2, fy + 8, help, R_DIM);
    if (m->level == MENU_VALUES)
        draw_values(x + MENU_W + MENU_GAP, row_y, menu_row());
}

#define LINE_H 22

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
/* Frame counts (16-bit, wrapping) since view_reset_counts, plus its settling time. */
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

void view_reset_counts(void)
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

/* "0x", and that many digits: 4 for a pixel's raw value, 8 for a frame counter. */
static char *fmt_hex(char *buf, uint32_t v, int digits)
{
    buf[0] = '0';
    buf[1] = 'x';
    for (int i = 0; i < digits; i++)
        buf[2 + i] = "0123456789ABCDEF"[(v >> (4 * (digits - 1 - i))) & 15u];
    buf[2 + digits] = 0;
    return buf;
}

/* The gateware's 16-bit frame counters, carried on to 32 bits (from view_poll: often enough
 * that they do not go round unseen). */
enum { W_CAMERA, W_SHOWN, N_WIDE };
static uint32_t wide[N_WIDE];

static void wide_poll(void)
{
    const uint16_t c[N_WIDE] = { (uint16_t)boson_status_frames_get(),
                                 (uint16_t)video_show_shown_get() };
    for (int i = 0; i < N_WIDE; i++)
        wide[i] += (uint16_t)(c[i] - (uint16_t)wide[i]);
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
        ADD(bar ? "Sync" : "Synced to", fmt_sync(bufs[6]), 0, R_TEXT);
    ADD(bar ? "Display" : "Display frame", fmt_hex(bufs[7], gfx_frames(), 8), 0, R_TEXT);
    if (telem) {
        struct boson_telem t;
        boson_telemetry(&t);
        ADD(bar ? "Camera" : "Camera frame", fmt_hex(bufs[8], t.frame, 8), 0, R_TEXT);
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
    if (!bar && have_camera) {
        ADD("Camera serial", 0, camera.serial, R_TEXT);
        ADD("Sensor serial", 0, camera.sensor_serial, R_TEXT);
    }
    if (!bar)
        ADD("Camera frames", fmt_hex(bufs[9], wide[W_CAMERA], 8), 0, R_TEXT);
    ADD("Shown", fmt_hex(bufs[10], wide[W_SHOWN], 8), 0, R_TEXT);
    uint32_t late = count_since(C_LATE), dropped = count_since(C_DROPPED);
    bufs[2][0] = 0;
    put(put(gfx_fmt_num(bufs[2], late), bar ? "/" : " / "), gfx_fmt_num(bufs[3], dropped));
    ADD(bar ? "Late/drop" : "Late / dropped", bufs[2], 0, late | dropped ? R_WARN : R_TEXT);
    uint32_t skipped = count_since(C_SKIPPED), repeated = count_since(C_REPEATED);
    bufs[4][0] = 0;
    put(put(gfx_fmt_num(bufs[4], skipped), bar ? "/" : " / "), gfx_fmt_num(bufs[5], repeated));
    ADD(bar ? "Skip/rep" : "Skipped / repeated", bufs[4], 0,
        skipped | repeated ? R_WARN : R_TEXT);
    if (!bar) {
        const struct agc_stats *a = agc_stats();
        ADD("Range low", fmt_hex(bufs[11], a->lo, 4), 0, R_TEXT);
        ADD("Range high", fmt_hex(bufs[12], a->hi, 4), 0, R_TEXT);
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
    ADD("PLL reference", fmt_fixed(bufs[b++], app_ref_hz(), 6, " MHz"), 0, R_TEXT);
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
    /* (static: too large for the stack) */
    static struct readout r[MAX_READOUTS];
    static char bufs[N_BUFS][28];
    int debug = model()->status == STATUS_DEBUG;
    int n = debug ? debug_readouts(r, bufs) : readouts(r, bufs, 0);
    int x = 16, y = 16, w = STATUS_W, h = 34 + n * LINE_H + 8;
    gfx_panel(x, y, w, h, 8);
    gfx_text(x + 12, y + 8, debug ? "Output" : "Status", R_TEXT);
    if (debug) {                    /* the board, by the end of its ID (a row more would not fit) */
        const char *id = board_short();
        int ix = x + w - 12 - gfx_mono_width(id);
        gfx_mono(ix, y + 8, id, R_ACCENT);
        gfx_text(ix - 8 - gfx_text_width("Board"), y + 8, "Board", R_DIM);
    }
    gfx_fill(x + 8, y + 31, w - 16, 1, C_RULE);
    int ly = y + 37, lx = x + 12, lw = w - 24;
    for (int i = 0; i < n; i++)
        ly = line(lx, ly, lw, r[i].label, r[i].text, r[i].num, r[i].ramp);
}

/* The frame counters along the top or the bottom of the screen: as many rows as they need,
 * each readout "label value", the value in the monospaced font. */
#define BAR_GAP   14
#define BAR_EDGE  12
static int draw_bar(int bottom)         /* returns its height */
{
    /* (static: too large for the stack) */
    static struct readout r[MAX_READOUTS];
    static char bufs[N_BUFS][28], nums[MAX_READOUTS][12];
    int n = readouts(r, bufs, 1);
    static int rx[MAX_READOUTS], row[MAX_READOUTS];
    int rows = 1, cx = BAR_EDGE;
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
    return h;
}

/* ---- The widgets ---- */

static int widgets_on(void)     /* (the host tools have the camera: nothing new to show) */
{
    struct agc_histogram a;
    return model()->widgets && have_camera && !fw_ctrl_host_get() && agc_histogram(&a);
}

/* The histogram: the camera's raw values over the range shown (bars; dimmer outside it), the
 * level each is shown as (the line: the tone curve), and under them the colour that makes. The
 * range's ends are under theirs. */
#define HISTO_H    80
#define HISTO_PAD  8
#define HISTO_W(bar) (HISTO_COLS * (bar) + 2 * HISTO_PAD)       /* a column's width: 1 or 2 */
#define HISTO_ALL  (34 + 6 + HISTO_H + 3 + 8 + 3 + LINE_H + 4)

/* Its place, clear of the status readout alone (`bar`: a bar's height along the top, or,
 * negative, the bottom): what comes and goes, the menu and the notices, does not move it.
 * 0 if there is none. */
static int histogram_place(int left, int bar, struct place *p, int *y)
{
    int pic_x = (int)video_window_x0_get(), pic_w = (int)scale_out_out_w_get();
    for (int n = 0; widget_place(n, left, gfx_w, pic_x, pic_w, HISTO_W(2), HISTO_W(1), p); n++) {
        *y = p->bottom ? gfx_h - 16 - HISTO_ALL + (bar < 0 ? bar : 0) : 16 + (bar > 0 ? bar : 0);
        if (gfx_free(p->x, *y, p->w, HISTO_ALL))
            return 1;
    }
    return 0;
}

static void draw_histogram(int x, int y, int w)
{
    static uint32_t peak;
    int bar = w == HISTO_W(2) ? 2 : 1;
    const struct agc_stats *s = agc_stats();
    struct agc_histogram a;
    /* (static: too large for the stack) */
    static uint32_t cols[HISTO_COLS];
    static uint8_t height[HISTO_COLS], level[HISTO_COLS];
    agc_histogram(&a);
    histogram_columns(a.bins, a.lo, a.shift, s->lo, s->hi, cols);
    histogram_heights(cols, HISTO_H, &peak, height);
    for (int i = 0; i < HISTO_COLS; i++) {
        int32_t raw = (histogram_raw(s->lo, s->hi, i) + histogram_raw(s->lo, s->hi, i + 1)) / 512;
        level[i] = (uint8_t)agc_level(raw < 0 ? 0 : (uint32_t)raw);
    }

    gfx_panel(x, y, w, HISTO_ALL, 8);
    gfx_text(x + 12, y + 8, "Histogram", R_TEXT);
    if (bar == 2)
        text_right(x + w - 12, y + 8, model_name(M_CONTRAST, model()->agc), R_DIM);
    gfx_fill(x + 8, y + 31, w - 16, 1, C_RULE);

    int px = x + HISTO_PAD, base = y + 40 + HISTO_H;
    /* Neighbours alike are one fill: a scene's time goes by their number. */
#define IN_RANGE(i) ((i) >= HISTO_EDGE && (i) < HISTO_COLS - HISTO_EDGE)
    for (int i = 0, j; i < HISTO_COLS; i = j) {
        for (j = i + 1; j < HISTO_COLS && height[j] == height[i] && IN_RANGE(j) == IN_RANGE(i);)
            j++;
        gfx_fill(px + i * bar, base - height[i], (j - i) * bar, height[i],
                 IN_RANGE(i) ? R_DIM + 10 : R_DIM + 5);
    }
#undef IN_RANGE
    for (int i = 0, j; i < HISTO_COLS; i = j) {
        for (j = i + 1; j < HISTO_COLS && level[j] >> 2 == level[i] >> 2;)
            j++;
        gfx_fill(px + i * bar, base + 3, (j - i) * bar, 8,
                 (uint8_t)(R_PICTURE + (level[i] >> 2)));
    }
    /* The curve: at each column a line from the last one's height to its own. */
#define CURVE_Y(i) (base - 2 - level[i] * (HISTO_H - 2) / 255)     /* (2 thick) */
    for (int i = 0, j, was = CURVE_Y(0); i < HISTO_COLS; i = j) {
        int at = CURVE_Y(i);
        for (j = i + 1; j < HISTO_COLS && CURVE_Y(j) == at;)
            j++;
        int top = at < was ? at : was, bottom = at < was ? was : at;
        if (bottom - top > 2)                   /* joined to it, in the first column */
            gfx_fill(px + i * bar, top, bar, bottom - top + 2, R_ACCENT + 15);
        gfx_fill(px + i * bar, at, (j - i) * bar, 2, R_ACCENT + 15);
        was = at;
    }
#undef CURVE_Y

    char num[12];
    int ly = base + 3 + 8 + 3, in = bar == 2 ? HISTO_EDGE * bar : 0;
    gfx_mono(px + in, ly, fmt_hex(num, s->lo, 4), R_TEXT);
    fmt_hex(num, s->hi, 4);
    gfx_mono(px + HISTO_COLS * bar - in - gfx_mono_width(num), ly, num, R_TEXT);
}

/* The spot meter: a cross where it is in the picture, its raw value beside it. */
static void draw_spot(int mode)
{
    static struct spot s;
    static int was;
    uint32_t w = video_size_width_get(), h = video_size_height_get();
    const volatile uint16_t *frame = (const volatile uint16_t *)(uintptr_t)
        (VIDEO_FRAME_BASE + hist_peak_buffer_get() * VIDEO_FRAME_STRIDE);
    /* The data cache does not see the camera's writes: emptied (VexRiscv's own instruction; it
     * writes through, so nothing is lost). */
    __asm__ volatile (".word 0x0000500F" ::: "memory");
    if (mode != was)
        s.valid = 0;
    was = mode;
    if (mode == SPOT_CENTRE) {
        spot_centre(&s, frame, w, h);
    } else {
        const struct agc_stats *a = agc_stats();
        spot_hottest(&s, frame, w, h, hist_peak_index_get(), (a->hi - a->lo) / 16 + 1);
    }
    /* Where that is on the screen (or, the picture cropped there, is not). */
    int smooth = (int)video_ctrl_smooth_get();
    int32_t h0 = (int32_t)(SCALE_H_START << 4) >> 4, v0 = (int32_t)(SCALE_V_START << 4) >> 4;
    int32_t cx = widget_screen(s.x, h0, scale_h_step_step_get(), smooth);
    int32_t cy = widget_screen(s.y, v0, scale_v_step_step_get(), smooth);
    if (cx < 0 || cy < 0 || cx >= (int32_t)scale_out_out_w_get()
        || cy >= (int32_t)scale_out_out_h_get())
        return;
    cx += (int32_t)video_window_x0_get();
    cy += (int32_t)video_window_y0_get();
#define ARM 14                  /* the cross: from its middle, */
#define GAP 4                   /* open this far */
    int x0 = cx - ARM, y0 = cy - ARM, x1 = cx + ARM, y1 = cy + ARM;
    x0 = x0 < 0 ? 0 : x0;
    y0 = y0 < 0 ? 0 : y0;
    x1 = x1 > gfx_w ? gfx_w : x1;
    y1 = y1 > gfx_h ? gfx_h : y1;
    if (!gfx_free(x0, y0, x1 - x0, y1 - y0))
        return;
    gfx_area(x0, y0, x1 - x0, y1 - y0);
    for (int side = -1; side <= 1; side += 2) {         /* white, edged in black */
        int from = side < 0 ? -ARM : GAP;
        gfx_fill(cx + from, cy - 2, ARM - GAP, 4, C_MARK_EDGE);
        gfx_fill(cx - 2, cy + from, 4, ARM - GAP, C_MARK_EDGE);
        gfx_fill(cx + from + 1, cy - 1, ARM - GAP - 2, 2, C_MARK);
        gfx_fill(cx - 1, cy + from + 1, 2, ARM - GAP - 2, C_MARK);
    }
    char num[12];
    fmt_hex(num, s.value / 16, 4);
    int lw = gfx_mono_width(num) + 12, lh = 24;
    const int at[4][2] = { { cx + ARM + 4, cy - lh / 2 }, { cx - ARM - 4 - lw, cy - lh / 2 },
                           { cx - lw / 2, cy + ARM + 4 }, { cx - lw / 2, cy - ARM - 4 - lh } };
    for (int i = 0; i < 4; i++)
        if (gfx_free(at[i][0], at[i][1], lw, lh)) {
            gfx_panel(at[i][0], at[i][1], lw, lh, 5);
            gfx_mono(at[i][0] + 6, at[i][1] + 2, num, mode == SPOT_HOTTEST ? R_ACCENT : R_TEXT);
            break;
        }
}

static void draw_toast(void)
{
    char num[12];
    const char *n = toast_num != NO_NUM ? gfx_fmt_num(num, toast_num) : "";
    int tw = gfx_text_width(toast_msg) + (*n ? 6 + gfx_mono_width(n) : 0);
    int w = tw + 2 * PAD, h = 34, x = (gfx_w - w) / 2, y = gfx_h - 90;
    if (menu()->level != MENU_HIDDEN) {     /* under the menu, clear of the values */
        int beside, under = menu_y() + MENU_H + 8;
        x = menu_x(&beside) + (MENU_W - w) / 2;
        y = y > under ? y : under;
    }
    gfx_panel(x, y, w, h, 8);
    int tx = x + PAD + gfx_text(x + PAD, y + 7, toast_msg, R_TEXT);
    if (*n)
        gfx_mono(tx + 6, y + 7, n, R_ACCENT);
}

void view_redraw(void)
{
    gfx_begin();
    if (splash_showing()) {
        splash_draw();
        gfx_end();
        dirty = 0;
        return;
    }
    int open = menu()->level != MENU_HIDDEN, beside = 1, bar = 0;
    if (open)
        menu_x(&beside);
    if ((model()->status == STATUS_PANEL || model()->status == STATUS_DEBUG) && beside)
        draw_status();
    else if (model()->status == STATUS_TOP)
        bar = draw_bar(0);
    else if (model()->status == STATUS_BOTTOM)
        bar = -draw_bar(1);
    else if (model()->status == STATUS_LOG && beside)
        splash_draw_log();
    /* The widgets give way to the menu and the notices, but stay where they are for them. */
    struct place hp;
    int hy, on = widgets_on(), placed = 0;
    const struct widgets *w = &WIDGETS[model()->widgets];
    if (on && w->histogram)
        placed = histogram_place(w->histogram == HISTO_LEFT, bar, &hp, &hy);
    if (open)
        draw_menu();
    if (toast_on)
        draw_toast();
    if (placed && gfx_free(hp.x, hy, hp.w, HISTO_ALL))
        draw_histogram(hp.x, hy, hp.w);
    if (on && w->spot)
        draw_spot(w->spot);
    gfx_end();
    dirty = 0;
}

void view_poll(void)
{
    gfx_poll();
    wide_poll();
    if (model_revision() != seen_revision) {
        seen_revision = model_revision();
        dirty = 1;
    }
    if (menu()->level != MENU_HIDDEN)
        splash_end(0);
    dirty |= splash_poll();
    if (splash_showing()) {
        if (dirty)
            view_redraw();
        return;
    }
    if (toast_on && time_after(toast_until)) {
        toast_on = 0;
        dirty = 1;
    }
    static int widgets_was;
    int widgets = widgets_on();
    if (widgets != widgets_was) {
        widgets_was = widgets;
        dirty = 1;
    }
    if (widgets) {
        /* The widgets, with any status readout: 33 times a second at most, and in at most a
         * third of the CPU's time, by what the last scene took; and not before there is a
         * plane for it. Any more, or waiting for one, and the AGC misses histograms. */
        uint32_t every = 3 * gfx_layout_cycles;
        if (every < 30u * CYCLES_MS)
            every = 30u * CYCLES_MS;
        if (TIMER_UPTIME - widgets_drawn >= every && gfx_ready()) {
            widgets_drawn = TIMER_UPTIME;
            dirty = 1;
        }
    } else if (model()->status == STATUS_DEBUG) {   /* a longer scene, slower values */
        if (TIMER_UPTIME - debug_drawn >= 250u * CYCLES_MS) {   /* right however old, unlike a deadline */
            debug_drawn = TIMER_UPTIME;
            dirty = 1;
        }
    /* The status panel, every frame: drawn for each frame start (the scene takes a few ms). */
    } else if (model()->status && model()->status != STATUS_LOG && gfx_frames() != status_frame) {
        status_frame = gfx_frames();
        dirty = 1;
    }
    if (dirty)
        view_redraw();
}
