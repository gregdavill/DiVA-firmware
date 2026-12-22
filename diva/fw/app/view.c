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

static int dirty = 1;
static uint32_t seen_revision;
static const char *toast_msg;
static uint32_t toast_num, toast_until;
static int toast_on;
static uint32_t status_frame, debug_drawn, histo_drawn;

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
    int l, t, r, b;
    gfx_shared(&l, &t, &r, &b);
    int x = (l + r - MENU_ALL) / 2;
    if (gfx_w >= STATUS_RIGHT + 16 + MENU_ALL + 16 && x < l + STATUS_RIGHT + 16)
        x = l + STATUS_RIGHT + 16;      /* beside the panel, whether there is one or not */
    *beside = left + MENU_ALL + 16 <= gfx_w;
    return *beside && x < left ? left : x;
}

static int menu_y(void)
{
    int l, t, r, b;
    gfx_shared(&l, &t, &r, &b);
    return (t + b - MENU_H) / 2;
}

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
    int l, t, r, b;
    gfx_shared(&l, &t, &r, &b);
    if (y + h > b - 16)
        y = b - 16 - h;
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
        ADD(bar ? "Sync" : "Synced to", fmt_sync(bufs[6]), 0, R_TEXT);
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
    if (!bar && have_camera) {
        ADD("Camera serial", 0, camera.serial, R_TEXT);
        ADD("Sensor serial", 0, camera.sensor_serial, R_TEXT);
    }
    if (!bar)
        ADD("Camera frames", 0, boson_status_frames_get(), R_TEXT);
    ADD("Shown", 0, video_show_shown_get(), R_TEXT);
    uint32_t late = count_since(C_LATE), dropped = count_since(C_DROPPED);
    bufs[2][0] = 0;
    put(put(gfx_fmt_num(bufs[2], late), " / "), gfx_fmt_num(bufs[3], dropped));
    ADD(bar ? "Late/drop" : "Late / dropped", bufs[2], 0, late | dropped ? R_WARN : R_TEXT);
    uint32_t skipped = count_since(C_SKIPPED), repeated = count_since(C_REPEATED);
    bufs[4][0] = 0;
    put(put(gfx_fmt_num(bufs[4], skipped), " / "), gfx_fmt_num(bufs[5], repeated));
    ADD(bar ? "Skip/rep" : "Skipped / repeated", bufs[4], 0,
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
#define BAR_GAP   20
#define BAR_EDGE  12
static int draw_bar(int bottom)         /* returns its height */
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
    return h;
}

/* The histogram, at the top right: the camera's raw values over the range shown (bars; dimmer
 * outside it), the level each is shown as (the line: the tone curve), and under them the colour
 * that makes. The range's ends are under theirs. */
#define HISTO_BAR  2            /* a column's width */
#define HISTO_H    80
#define HISTO_PW   (HISTO_COLS * HISTO_BAR)
#define HISTO_W    (HISTO_PW + 2 * PAD)
#define HISTO_ALL  (34 + 6 + HISTO_H + 3 + 8 + 3 + LINE_H + 4)

static int histo_on(void)       /* (the host tools have the camera: nothing new to show) */
{
    struct agc_histogram a;
    return model()->histogram && have_camera && !fw_ctrl_host_get() && agc_histogram(&a);
}

/* `bar`: a bar's height along the top (or, negative, the bottom), to keep clear of. Drawn last:
 * where there is no room beside the rest, it gives way. */
static void draw_histogram(int bar)
{
    static uint32_t peak;
    int x = gfx_w - 16 - HISTO_W, y = bar < 0 ? gfx_h + bar - 8 - HISTO_ALL : bar ? bar + 8 : 16;
    if (!gfx_free(x, y, HISTO_W, HISTO_ALL))
        return;
    const struct agc_stats *s = agc_stats();
    struct agc_histogram a;
    uint32_t cols[HISTO_COLS];
    uint8_t height[HISTO_COLS], level[HISTO_COLS];
    agc_histogram(&a);
    histogram_columns(a.bins, a.lo, a.shift, s->lo, s->hi, cols);
    histogram_heights(cols, HISTO_H, &peak, height);
    for (int i = 0; i < HISTO_COLS; i++) {
        int32_t raw = (histogram_raw(s->lo, s->hi, i) + histogram_raw(s->lo, s->hi, i + 1)) / 512;
        level[i] = (uint8_t)agc_level(raw < 0 ? 0 : (uint32_t)raw);
    }

    gfx_panel(x, y, HISTO_W, HISTO_ALL, 8);
    gfx_text(x + 12, y + 8, "Histogram", R_TEXT);
    text_right(x + HISTO_W - 12, y + 8, model_name(M_CONTRAST, model()->agc), R_DIM);
    gfx_fill(x + 8, y + 31, HISTO_W - 16, 1, C_RULE);

    int px = x + PAD, base = y + 40 + HISTO_H;
    /* Neighbours alike are one fill: a scene's time goes by their number. */
#define IN_RANGE(i) ((i) >= HISTO_EDGE && (i) < HISTO_COLS - HISTO_EDGE)
    for (int i = 0, j; i < HISTO_COLS; i = j) {
        for (j = i + 1; j < HISTO_COLS && height[j] == height[i] && IN_RANGE(j) == IN_RANGE(i);)
            j++;
        gfx_fill(px + i * HISTO_BAR, base - height[i], (j - i) * HISTO_BAR, height[i],
                 IN_RANGE(i) ? R_DIM + 10 : R_DIM + 5);
    }
#undef IN_RANGE
    for (int i = 0, j; i < HISTO_COLS; i = j) {
        for (j = i + 1; j < HISTO_COLS && level[j] >> 2 == level[i] >> 2;)
            j++;
        gfx_fill(px + i * HISTO_BAR, base + 3, (j - i) * HISTO_BAR, 8,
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
            gfx_fill(px + i * HISTO_BAR, top, HISTO_BAR, bottom - top + 2, R_ACCENT + 15);
        gfx_fill(px + i * HISTO_BAR, at, (j - i) * HISTO_BAR, 2, R_ACCENT + 15);
        was = at;
    }
#undef CURVE_Y

    char num[12];
    int ly = base + 3 + 8 + 3, in = HISTO_EDGE * HISTO_BAR;
    gfx_mono(px + in, ly, gfx_fmt_num(num, s->lo), R_TEXT);
    gfx_fmt_num(num, s->hi);
    gfx_mono(px + HISTO_PW - in - gfx_mono_width(num), ly, num, R_TEXT);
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
        gfx_place(GFX_MIDDLE);
        splash_draw();
        gfx_end();
        dirty = 0;
        return;
    }
    static const uint8_t PLACE[N_STATUS] = {
        [STATUS_PANEL] = GFX_CORNER, [STATUS_DEBUG] = GFX_CORNER,
        [STATUS_TOP] = GFX_TOP, [STATUS_BOTTOM] = GFX_BOTTOM,
    };
    gfx_place(PLACE[model()->status]);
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
    if (open)
        draw_menu();
    if (toast_on)
        draw_toast();
    if (histo_on())
        draw_histogram(bar);
    gfx_end();
    dirty = 0;
}

void view_poll(void)
{
    gfx_poll();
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
    static int histo_was;
    int histo = histo_on();
    if (histo != histo_was) {
        histo_was = histo;
        dirty = 1;
    }
    if (histo) {
        /* The histogram, with any status readout: 33 times a second at most, and in at most a
         * third of the CPU's time, by what the last scene took; and not before there is a
         * plane for it. Any more, or waiting for one, and the AGC misses histograms. */
        uint32_t every = 3 * gfx_layout_cycles;
        if (every < 30u * CYCLES_MS)
            every = 30u * CYCLES_MS;
        if (UPTIME - histo_drawn >= every && gfx_ready()) {
            histo_drawn = UPTIME;
            dirty = 1;
        }
    } else if (model()->status == STATUS_DEBUG) {   /* a longer scene, slower values */
        if (UPTIME - debug_drawn >= 250u * CYCLES_MS) {   /* right however old, unlike a deadline */
            debug_drawn = UPTIME;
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
