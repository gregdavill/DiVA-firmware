/* The application: the camera, the picture's contrast, and the on-screen display.
 *
 * At start it finds the Boson, sets it to 16-bit output and shows it, scaled to fit; each frame
 * it sets the contrast from the frame's histogram (agc.c); the buttons drive the on-screen
 * menu (ui.c). While the host tools have FwCtrl.host set, it leaves the video and the camera
 * to them; a button press takes them back. */
#include "agc.h"
#include "app.h"
#include "boson.h"
#include "buttons.h"
#include "console.h"
#include "display.h"
#include "diva.h"
#include "font.h"
#include "gfx.h"
#include "palettes.h"
#include "settings.h"
#include "timing.h"
#include "ui.h"

#define TICK (SYNC_HZ / 100)          /* 100 Hz */

volatile uint32_t ticks;

static const struct settings DEFAULTS = {
    .palette = 4, .agc = AGC_EQUALISE, .scaling = SCALE_FIT, .smooth = 1,
};

const char *const SCALE_NAMES[N_SCALE] = { "1:1", "Integer", "Fit", "Fill", "Stretch" };
const char *const STATUS_NAMES[N_STATUS] = { "Off", "Panel", "Top bar", "Bottom bar", "Debug" };
const char *const FFC_NAMES[N_FFC] = {
    "Camera", "Off", "Every 1 min", "Every 5 min", "Every 15 min",
    "At 0.5" SYM_DEGREE "C", "At 1" SYM_DEGREE "C", "At 2" SYM_DEGREE "C",
};

/* The output modes: CEA-861 720p at 74.25 MHz (the lower rates by a longer front porch, so
 * one pixel clock serves all of them), and VESA 800x600 at 40 MHz where the pixel clock is
 * the NCO's (Features.nco). `inc` is its NcoInc: pclk * 5 / 16 / 180 MHz * 2^32. */
struct output {
    uint16_t h[4], v[4];        /* active, front porch, sync, back porch */
    uint32_t inc;
};
#define INC_74M25 553648128u
static const struct output OUTPUTS[N_MODES] = {
    { { 1280,  110, 40, 220 }, { 720, 5, 5, 20 }, INC_74M25 },
    { { 1280,  440, 40, 220 }, { 720, 5, 5, 20 }, INC_74M25 },
    { { 1280, 1760, 40, 220 }, { 720, 5, 5, 20 }, INC_74M25 },
    { { 1280, 2420, 40, 220 }, { 720, 5, 5, 20 }, INC_74M25 },
    { { 1280, 2585, 40, 220 }, { 720, 5, 5, 20 }, INC_74M25 },
    { {  800,   40, 128, 88 }, { 600, 1, 4, 23 }, 298261618u },
};
static const char *const AUTO_NAMES[N_MODES] = {
    "Auto: 720p 60", "Auto: 720p 50", "Auto: 720p 30", "Auto: 720p 25", "Auto: 720p 24",
    "Auto: 800x600 60",
};
const char *OUTPUT_NAMES[] = {
    "Auto: 720p 60", "720p 60", "720p 50", "720p 30", "720p 25", "720p 24", "800x600 60",
};
static uint8_t auto_mode = MODE_720P60;     /* the MODE_ that Auto stands for */

/* The modes this build can make: 800x600 needs the NCO. */
static int n_modes(void) { return (FEATURES & FEATURES_NCO_MASK) ? N_MODES : N_MODES - 1; }
uint8_t app_output_count(void) { return (uint8_t)(1 + n_modes()); }
int app_output_listed(uint8_t v)
{
    return !v || !display.present || !display.edid.valid || (display.edid.listed >> (v - 1) & 1);
}
struct settings settings;
static struct settings saved;
struct boson_info camera;
int have_camera;

__attribute__((interrupt("machine"), section(".fast")))
void trap(void)
{
    uint32_t cause;
    __asm__ volatile ("csrr %0, mcause" : "=r"(cause));
    if (cause == 0x80000007u) {          /* machine timer */
        TIMER_CMP = TIMER_CMP + TICK;
        uint32_t t = ++ticks;
        buttons_tick();
        LEDS = LEDS_MANUAL(1) | LEDS_RGB((t / 50) & 1 ? 2 : 0);
        if ((int32_t)(UPTIME - TIMER_CMP) > (int32_t)TICK)
            TIMER_CMP = UPTIME + TICK;   /* far behind (a stall): no burst of catch-up ticks */
    } else if (cause == 0x8000000Bu) {   /* machine external: the SoC's IrqPending */
        uint32_t p = IRQ_PENDING;
        IRQ_CLEAR = p;
        gfx_irq(p);
    } else if (!(cause & 0x80000000u)) {
        /* An exception: stopped here, for the debugger, with the LED red. */
        uint32_t epc, tval;
        __asm__ volatile ("csrr %0, mepc" : "=r"(epc));
        __asm__ volatile ("csrr %0, mtval" : "=r"(tval));
        LOG("trap: cause %u at %x (%x)", cause, epc, tval);
        LEDS = LEDS_MANUAL(1) | LEDS_RGB(1);
        for (;;)
            ;
    }
}

/* The output's raster from settings.output (or Auto's choice), taken at the end of the frame being sent. */
static void raster_setup(void)
{
    if (settings.output >= app_output_count())
        settings.output = 0;
    const struct output *o = &OUTPUTS[settings.output ? settings.output - 1 : auto_mode];
    RASTER_H0 = RASTER_H0_ACTIVE(o->h[0]) | RASTER_H0_FRONT(o->h[1]);
    RASTER_H1 = RASTER_H1_SYNC(o->h[2]) | RASTER_H1_BACK(o->h[3]) | RASTER_H1_POSITIVE(1);
    RASTER_V0 = RASTER_V0_ACTIVE(o->v[0]) | RASTER_V0_FRONT(o->v[1]);
    RASTER_V1 = RASTER_V1_SYNC(o->v[2]) | RASTER_V1_BACK(o->v[3]) | RASTER_V1_POSITIVE(1);
    NCO_INC = o->inc;
    RASTER_COMMIT = 1;
}

/* Output pixel (line) n samples the picture at start + n * step (16.16): sample centres lined
 * up, so the picture's edges are the window's. */
static uint32_t step_for(uint32_t size, uint32_t out) { return (size * 65536u + out / 2) / out; }

/* The picture into the raster, by settings.scaling: unscaled; the largest whole multiple that
 * fits; the largest size that fits (its aspect kept: bars at two sides, the inside edge); the
 * smallest that covers the raster (the outside edge, the rest cropped); or the raster's size. */
static void video_setup(void)
{
    uint32_t w = have_camera ? camera.width : 640, h = have_camera ? camera.height : 512;
    uint32_t rw = raster_h0_active_get(), rh = raster_v0_active_get();
    uint32_t ow = w, oh = h;                 /* the picture's whole size on the output */
    switch (settings.scaling) {
    case SCALE_INTEGER: {
        uint32_t k = rw / w < rh / h ? rw / w : rh / h;
        ow = w * (k ? k : 1);
        oh = h * (k ? k : 1);
        break;
    }
    case SCALE_FIT:
    case SCALE_FILL:
        if ((rw * h <= rh * w) == (settings.scaling == SCALE_FIT)) {
            ow = rw;
            oh = (h * rw + w / 2) / w;
        } else {
            oh = rh;
            ow = (w * rh + h / 2) / h;
        }
        break;
    case SCALE_STRETCH:
        ow = rw;
        oh = rh;
        break;
    }
    uint32_t vw = ow < rw ? ow : rw, vh = oh < rh ? oh : rh;      /* what is shown of it */
    uint32_t hs = step_for(w, ow), vs = step_for(h, oh);
    int32_t h0 = ((int32_t)hs - 65536) / 2 + (int32_t)((ow - vw) / 2 * hs);
    int32_t v0 = ((int32_t)vs - 65536) / 2 + (int32_t)((oh - vh) / 2 * vs);
    if (!settings.smooth) {                  /* the nearest pixel: round, not floor */
        h0 += 32768;
        v0 += 32768;
    }
    VIDEO_CTRL = 0;                          /* sizes change with the pipeline stopped */
    VIDEO_SIZE = VIDEO_SIZE_WIDTH(w) | VIDEO_SIZE_HEIGHT(h);
    VIDEO_WINDOW = VIDEO_WINDOW_X0((rw - vw) / 2) | VIDEO_WINDOW_Y0((rh - vh) / 2);
    SCALE_OUT = SCALE_OUT_OUT_W(vw) | SCALE_OUT_OUT_H(vh);
    SCALE_H_STEP = SCALE_H_STEP_STEP(hs);
    SCALE_V_STEP = SCALE_V_STEP_STEP(vs);
    SCALE_H_START = SCALE_H_START_START((uint32_t)h0);
    SCALE_V_START = SCALE_V_START_START((uint32_t)v0);
    int32_t top = (v0 >> 16) - 1;            /* the first line the picture shown uses */
    SCALE_SKIP = SCALE_SKIP_LINES(top > 0 ? (uint32_t)top : 0);
    VIDEO_CTRL = VIDEO_CTRL_ENABLE(1) | VIDEO_CTRL_SOURCE(have_camera ? 1 : 0)
               | VIDEO_CTRL_PATTERN_MODE(1) | VIDEO_CTRL_SMOOTH(settings.smooth);
}

/* The raster changed (here or from the host): the overlay, the picture and the sync to suit. */
static uint32_t raster_seen;
static void measure_reset(void);
static void raster_changed(void)
{
    raster_seen = RASTER_V1 ^ RASTER_H0 ^ RASTER_H1;
    gfx_resize(raster_h0_active_get(), raster_v0_active_get());
    if (!fw_ctrl_host_get())
        video_setup();
    app_apply_sync();
    measure_reset();
    ui_reset_counts();
    ui_init();
}

void app_apply_palette(void) { palette_load(settings.palette); }
void app_apply_agc(void) { agc_mode(settings.agc); }
void app_apply_scaling(void) { video_setup(); ui_reset_counts(); }
void app_apply_output(void)
{
    raster_setup();
    raster_changed();
}

/* A display's EDID was read: what Auto makes of it. Returns whether that changes the output. */
static int auto_choose(void)
{
    int mode = edid_choose(&display.edid, (1u << n_modes()) - 1);
    if (mode == auto_mode)
        return 0;
    auto_mode = (uint8_t)mode;
    OUTPUT_NAMES[0] = AUTO_NAMES[mode];
    return settings.output == 0;
}

/* ---- Flat field corrections ---- */

/* Milliseconds from the 100 Hz tick (UPTIME wraps every 71 s; this, after 497 days). */
static uint32_t now_ms(void) { return ticks * 10u; }

static uint32_t ffc_seen_frame, ffc_seen_ms, ffc_asked_ms, ffc_poll_ms;
static int ffc_seen;
static uint32_t rate_frame, rate_ms, rate_hz = 60;   /* the camera core's frame rate */
static int rate_known;

void app_apply_ffc(void)
{
    if (have_camera && boson_set(BOSON_SETFFCMODE, settings.ffc == FFC_CAMERA ? 1 : 0) != 0)
        ui_toast("Camera did not answer", NO_NUM, 2000);
    ffc_asked_ms = now_ms();
}

int32_t app_ffc_age_s(void)
{
    if (!have_camera || !camera.telemetry)
        return -1;
    struct boson_telem t;
    boson_telemetry(&t);
    if (!t.ffc_state)
        return -1;
    return (int32_t)((t.frame - t.ffc_frame) / rate_hz);
}

/* A long correction (16 frames averaged, the camera's most) whenever the sync's rate changes,
 * whatever settings.ffc says: the camera's correction only suits the rate it was made at. It
 * waits for the rate to settle, and for the menu to stop being stepped through. */
#define LONG_FFC_FRAMES 16u
#define LONG_FFC_SETTLE_MS 1500u
enum { LONG_IDLE, LONG_WAIT, LONG_RUNNING };
static int long_state;
static uint32_t long_ms, long_rate, long_frames_was;

static void long_ffc_rate(uint32_t rate)
{
    if (rate == long_rate)
        return;
    long_rate = rate;
    if (long_state != LONG_RUNNING)
        long_state = LONG_WAIT;
    long_ms = now_ms();
}

/* Returns whether it is busy: no other correction then. */
static int long_ffc_poll(uint32_t now, const struct boson_telem *t)
{
    static uint32_t ran_rate;
    if (long_state == LONG_WAIT && now - long_ms >= LONG_FFC_SETTLE_MS && t->ffc_state != 2) {
        uint8_t b[4];
        long_frames_was = 8;             /* the camera's default, if it does not say */
        if (boson_command(GAO_GETNUMFFCFRAMES, 0, 0, b, sizeof b, 0) >= 2) {
            uint32_t n = (uint32_t)b[0] << 8 | b[1];
            if (n == 2 || n == 4 || n == 8 || n == 16)
                long_frames_was = n;
        }
        ran_rate = long_rate;
        uint8_t n16[2] = { 0, LONG_FFC_FRAMES };
        int bad = boson_command(GAO_SETNUMFFCFRAMES, n16, 2, 0, 0, 0) < 0;
        bad |= boson_run(BOSON_RUNFFC) != 0;
        LOG("ffc: long, for sync at %u mHz%s\n", ran_rate & 0x7FFFFFFFu, bad ? " refused" : "");
        ui_toast(bad ? "Long FFC refused" : "Long flat field correction", NO_NUM, 2000);
        long_state = LONG_RUNNING;
        long_ms = ffc_asked_ms = now_ms();
    } else if (long_state == LONG_RUNNING && now - long_ms >= (camera.telemetry ? 1000u : 5000u)
               && t->ffc_state != 2) {
        uint8_t was[2] = { 0, (uint8_t)long_frames_was };
        boson_command(GAO_SETNUMFFCFRAMES, was, 2, 0, 0, 0);
        long_state = long_rate != ran_rate ? LONG_WAIT : LONG_IDLE;   /* changed meanwhile */
        long_ms = now;
    }
    return long_state != LONG_IDLE;
}

/* A few times a second: the camera's rate, and our own corrections when they are due. */
static void ffc_poll(void)
{
    uint32_t now = now_ms();
    if (!have_camera || now - ffc_poll_ms < 250)
        return;
    ffc_poll_ms = now;
    struct boson_telem t = { 0 };
    if (camera.telemetry) {
        boson_telemetry(&t);
        if (now - rate_ms >= 2000) {
            uint32_t df = t.frame - rate_frame;
            if (rate_ms && df > 10 && df < 1000) {
                rate_hz = (df * 1000 + (now - rate_ms) / 2) / (now - rate_ms);
                rate_known = 1;
            }
            rate_frame = t.frame;
            rate_ms = now;
        }
        if (!ffc_seen || t.ffc_frame != ffc_seen_frame) {
            ffc_seen = 1;
            ffc_seen_frame = t.ffc_frame;
            ffc_seen_ms = now;
        }
    }
    if (long_ffc_poll(now, &t))
        return;
    if (settings.ffc <= FFC_OFF || t.ffc_state == 2 || now - ffc_asked_ms < 10000)
        return;
    static const uint16_t MINUTES[] = { 1, 5, 15 }, DECI_C[] = { 5, 10, 20 };
    int due = 0;
    if (settings.ffc <= FFC_15MIN) {
        uint32_t last = ffc_seen && ffc_seen_ms > ffc_asked_ms ? ffc_seen_ms : ffc_asked_ms;
        due = now - last >= MINUTES[settings.ffc - FFC_1MIN] * 60000u;
    } else if (camera.telemetry && t.ffc_state) {
        int32_t d = (int32_t)t.fpa_dk - (int32_t)t.ffc_fpa_dk;
        due = (uint32_t)(d < 0 ? -d : d) >= DECI_C[settings.ffc - FFC_HALF_C];
    }
    if (due) {
        ffc_asked_ms = now;
        if (boson_run(BOSON_RUNFFC) != 0)
            LOG("ffc: no answer");
    }
}
void app_apply_debug(void) {}

void app_apply_averager(void)
{
    if (have_camera && boson_set(GAO_SETAVERAGERSTATE, settings.averager) != 0)
        ui_toast("Camera did not answer", NO_NUM, 2000);
    app_apply_sync();
}

/* a / b in thousandths, without a 64-bit divide: b up to 4.29 million. */
static uint32_t milli(uint32_t a, uint32_t b) { return b ? a / b * 1000u + a % b * 1000u / b : 0; }

/* inc / 2^32 of `hz`, rounded. */
static uint32_t nco_of(uint32_t hz)
{
    return (uint32_t)(((uint64_t)NCO_INC * hz + 0x80000000u) >> 32);
}

/* The NCO runs from 180 MHz; the video PLL makes the pixel clock 16 / 5 of it. Without one the
 * pixel clock is the built 74.25 MHz. */
uint32_t app_nco_hz(void) { return (FEATURES & FEATURES_NCO_MASK) ? nco_of(180000000u) : 0; }
uint32_t app_pixel_hz(void)
{
    return (FEATURES & FEATURES_NCO_MASK) ? nco_of(576000000u) : 74250000u;
}

static uint32_t h_total(void)
{
    return raster_h0_active_get() + raster_h0_front_get() + raster_h1_sync_get()
           + raster_h1_back_get();
}

static uint32_t v_total(void)
{
    return raster_v0_active_get() + raster_v0_front_get() + raster_v1_sync_get()
           + raster_v1_back_get();
}

uint32_t app_line_hz(void) { uint32_t h = h_total(); return h ? app_pixel_hz() / h : 0; }
uint32_t app_display_mhz(void) { return milli(app_pixel_hz(), h_total() * v_total()); }

/* The output's frame rate measured: the frame interrupts of about a second against UPTIME. */
static uint32_t meas_frame, meas_at, meas_mhz;
static int meas_on;

static void measure_reset(void) { meas_on = 0; meas_mhz = 0; }

static void measure_poll(void)
{
    uint32_t at, n = gfx_frame_time(&at);
    if (!meas_on) {
        meas_on = 1;
    } else {
        uint32_t dt = at - meas_at, df = n - meas_frame;
        if (dt < SYNC_HZ || !df)
            return;
        meas_mhz = milli(SYNC_HZ, (dt + df / 2) / df);
    }
    meas_frame = n;
    meas_at = at;
}

uint32_t app_measured_mhz(void) { return meas_mhz; }
uint32_t app_camera_hz(void) { return rate_known ? rate_hz : 0; }

/* The averaging core takes every other sync pulse: two a frame keep it at our rate, where
 * that stays within the camera's limit (60.4 Hz; closer pulses are ignored). */
void app_apply_sync(void)
{
    if (!have_camera || !camera.ext_sync)
        return;
    int dbl = settings.averager && app_display_mhz() <= 30200u;
    BOSON_CTRL = (BOSON_CTRL & ~BOSON_CTRL_DOUBLE_RATE_MASK) | BOSON_CTRL_DOUBLE_RATE(dbl);
    long_ffc_rate(app_display_mhz() | (uint32_t)settings.averager << 31);
}

static int same(const struct settings *a, const struct settings *b)
{
    const uint8_t *p = (const uint8_t *)a, *q = (const uint8_t *)b;
    for (uint32_t i = 0; i < sizeof *a; i++)
        if (p[i] != q[i])
            return 0;
    return 1;
}

void app_settings_done(void)
{
    if (same(&settings, &saved))
        return;
    if (settings_save(&settings) == 0)
        saved = settings;
    else
        ui_toast("Settings not saved", NO_NUM, 2000);
}

void app_run_ffc(void)
{
    if (!have_camera)
        ui_toast("No camera", NO_NUM, 2000);
    else if (boson_run(BOSON_RUNFFC) == 0)
        ui_toast("Flat field correction", NO_NUM, 1500);
    else
        ui_toast("Camera did not answer", NO_NUM, 2000);
}

int main(void)
{
    LOG("app: start\n");
    __asm__ volatile ("csrw mtvec, %0" :: "r"(&trap));
    TIMER_CMP = UPTIME + TICK;
    TIMER_CTRL = 1;
    __asm__ volatile ("csrs mie, %0" :: "r"(1u << 7));     /* MTIE */
    __asm__ volatile ("csrw 0xBC0, %0" :: "r"(1u));         /* VexRiscv's external mask: 0 */
    __asm__ volatile ("csrs mie, %0" :: "r"(1u << 11));    /* MEIE */
    __asm__ volatile ("csrs mstatus, %0" :: "r"(1u << 3)); /* MIE */

    /* The settings: saved ones, unless B is held at start (as the LiteX firmware did). */
    settings = DEFAULTS;
    int reset = buttons_b_get();
    if (reset || settings_load(&settings) != 0) {
        settings = DEFAULTS;
        if (reset)
            settings_save(&settings);
    }
    saved = settings;
    if (settings.status >= N_STATUS)
        settings.status = STATUS_OFF;

    if (display_start(now_ms()))
        auto_choose();
    raster_setup();
    gfx_init();
    gfx_resize(raster_h0_active_get(), raster_v0_active_get());
    app_apply_palette();
    app_apply_agc();
    ui_init();
    ui_toast(reset ? "Settings reset. Looking for the camera" : "DiVA: looking for the camera",
             NO_NUM, 30000);
    ui_redraw();

    have_camera = boson_init(&camera, 10000) == 0;
    if (have_camera) {
        app_apply_averager();
        app_apply_ffc();
        ui_toast("Boson found, serial", camera.serial, 3000);
    } else {
        ui_toast("No camera: showing a test pattern", NO_NUM, 5000);
    }
    video_setup();
    ui_reset_counts();
    raster_seen = RASTER_V1 ^ RASTER_H0 ^ RASTER_H1;

    int was_host = 0;
    for (;;) {
        if ((RASTER_V1 ^ RASTER_H0 ^ RASTER_H1) != raster_seen)   /* by the host */
            raster_changed();
        uint32_t ev = buttons_take();
        uint32_t injected = fw_ctrl_buttons_get();     /* from the host, for testing */
        if (injected) {
            fw_ctrl_buttons_set(0);
            ev |= injected;
        }
        int host = fw_ctrl_host_get();
        if (ev && host) {                /* a press takes the video back from the host */
            fw_ctrl_host_set(0);
            host = 0;
            ev = 0;
        }
        if (was_host && !host) {         /* back from the host (a press, or it let go) */
            video_setup();
            ui_reset_counts();
            app_apply_palette();
            app_apply_agc();
            ui_toast("Local control", NO_NUM, 1500);
        }
        was_host = host;
        if (ev)
            ui_event(ev);
        if (!host && have_camera) {
            agc_frame();
            ffc_poll();
        }
        if (!host && display_poll(now_ms())) {
            if (auto_choose()) {
                app_apply_output();
                ui_toast(OUTPUT_NAMES[0], NO_NUM, 3000);
            }
            ui_init();                   /* the menu shows what the display lists */
        }
        measure_poll();
        ui_poll();
    }
}
