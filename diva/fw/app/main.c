/* The application: the camera, the picture's contrast, and the on-screen display.
 *
 * At start the main loop runs at once, and in it the camera's start-up (camera.c), which opens
 * the video when the Boson is set up; then each frame
 * it sets the contrast from the frame's histogram (agc.c); the buttons drive the on-screen
 * menu (menu.c), drawn by view.c, and the host can change the same settings (command.c): both
 * through the model (model.c), which calls app_apply here. While the host tools have
 * FwCtrl.host set, it leaves the video and the camera to them; a button press takes them
 * back. */
#include "agc.h"
#include "app.h"
#include "board.h"
#include "boson.h"
#include "buttons.h"
#include "camera.h"
#include "clic.h"
#include "command.h"
#include "console.h"
#include "display.h"
#include "diva.h"
#include "font.h"
#include "gfx.h"
#include "menu.h"
#include "model.h"
#include "palettes.h"
#include "splash.h"
#include "timing.h"
#include "view.h"

#define TICK (SYNC_HZ / 100)          /* 100 Hz */

volatile uint32_t ticks;

/* The output modes: CEA-861 720p at 74.18 MHz (the lower rates by a longer front porch, so
 * one pixel clock serves all of them), and VESA 800x600 at 39.80 MHz. `div` is its
 * RasterPixelDiv: 4896 MHz / pclk. */
struct output {
    uint16_t h[4], v[4];        /* active, front porch, sync, back porch */
    uint32_t div;
};
/* The video PLL's reference has a period of so many half steps of 1 / 720 MHz.
 *   720p      66: 74.182 MHz pixels, 59.94 Hz, every period the same
 *   800x600  123: 39.805 MHz, 60.02 Hz, periods of 61 and 62 steps by turns, which the PLL filters
 * Both are within 0.5 % of the standards' clocks (800x600 only just), and under 60.06 Hz, the most a
 * Boson in external sync has been seen to follow without a frame repeated now and then. The rasters
 * are the standards' exactly, as some displays reject any other. */
#define DIV_720P    66u
#define DIV_800X600 123u
static const struct output OUTPUTS[N_MODES] = {
    { { 1280,  110, 40, 220 }, { 720, 5, 5, 20 }, DIV_720P },
    { { 1280,  440, 40, 220 }, { 720, 5, 5, 20 }, DIV_720P },
    { { 1280, 1760, 40, 220 }, { 720, 5, 5, 20 }, DIV_720P },
    { { 1280, 2420, 40, 220 }, { 720, 5, 5, 20 }, DIV_720P },
    { { 1280, 2585, 40, 220 }, { 720, 5, 5, 20 }, DIV_720P },
    { {  800,   40, 128, 88 }, { 600, 1, 4, 23 }, DIV_800X600 },
    { { 1920,   88, 44, 148 }, { 1080, 4, 5, 36 }, DIV_720P },      /* (the same clock) */
    { { 1920,  638, 44, 148 }, { 1080, 4, 5, 36 }, DIV_720P },
};
static const char *const AUTO_NAMES[N_MODES] = {
    "Auto: 720p 60", "Auto: 720p 50", "Auto: 720p 30", "Auto: 720p 25", "Auto: 720p 24",
    "Auto: 800x600 60", "Auto: 1080p 30", "Auto: 1080p 24",
};
static const char *const OUTPUT_NAMES[N_MODES] = {
    "720p 60", "720p 50", "720p 30", "720p 25", "720p 24", "800x600 60",
    "1080p 30", "1080p 24",
};
static uint8_t auto_mode = MODE_720P60;     /* the MODE_ that Auto stands for */
static int fallback;                        /* and used for the mode set, too (app.h) */

uint32_t app_output_count(void) { return 1u + N_MODES; }
const char *app_output_name(uint32_t v) { return v ? OUTPUT_NAMES[v - 1] : AUTO_NAMES[auto_mode]; }
int app_output_listed(uint32_t v)
{
    return !v || !display.present || edid_takes(&display.edid, (int)v - 1);
}
int app_output_fallback(void) { return fallback; }
/* The output in use: 0 if by Auto. */
static uint32_t output_used(void) { return fallback ? 0 : model()->output; }
static int mode_used(void) { return output_used() ? (int)output_used() - 1 : auto_mode; }
struct boson_info camera;
static int video_open;                  /* the camera is set up, or given up on */
int have_camera;

/* (inlined into the interrupt, which must not wait on the flash) */
__attribute__((always_inline)) static inline int usb_boson(void) { return USB_STATUS & USB_STATUS_BOSON_MASK ? 1 : 0; }
int app_usb_boson(void) { return usb_boson(); }

void app_usb_toggle(void)
{
    if (!(USB_STATUS & USB_STATUS_HAS_SWITCH_MASK)) {
        view_toast("This board has no USB switch", NO_NUM, 2000);
        return;
    }
    int boson = !(USB_CTRL & USB_CTRL_BOSON_MASK);
    EVENT("usb: to the %s", boson ? "Boson" : "FPGA");
    view_toast(boson ? "USB: Boson" : "USB: FPGA", NO_NUM, 2000);
    USB_CTRL = USB_CTRL_BOSON(boson);
}

#define FAST __attribute__((section(".fast")))

static FAST void tick_irq(void)
{
    TIMER_CMP = TIMER_CMP + TICK;
    uint32_t t = ++ticks;
    buttons_tick();
    boson_tick();
    /* Blue while the camera has the USB; else green, blinking. */
    SYS_LEDS = SYS_LEDS_MANUAL(1) | SYS_LEDS_RGB(usb_boson() ? 4 : (t / 50) & 1 ? 2 : 0);
    if ((int32_t)(TIMER_UPTIME - TIMER_CMP) > (int32_t)TICK)
        TIMER_CMP = TIMER_UPTIME + TICK;   /* far behind (a stall): no burst of catch-up ticks */
}

/* The handlers (mtvt), by the interrupts' numbers. */
typedef void (*handler)(void);
__attribute__((section(".fast.vectors"), aligned(128))) static const handler VECTORS[32] = {
    [CLIC_TIMER] = tick_irq,
    [CLIC_FRAME] = gfx_frame_irq,
    [CLIC_BLIT]  = gfx_blit_irq,
    [CLIC_BOSON] = boson_receive,
};

/* Every trap (mtvec, on 64 bytes). mnxti gives each interrupt waiting in turn, by priority, and
 * clears it if it came by an edge: one that comes while its handler runs is handled again. */
__attribute__((interrupt("machine"), section(".fast"), aligned(64)))
void trap(void)
{
    uint32_t cause = csr_read(mcause);
    if (!(cause & 0x80000000u)) {
        /* An exception: stopped here, for the debugger (which needs the USB), with the LED red. */
        LOG("trap: cause %u at %x (%x)", cause & 0xFFFu, csr_read(mepc), csr_read(mtval));
        SYS_LEDS = SYS_LEDS_MANUAL(1) | SYS_LEDS_RGB(1);
        USB_CTRL = 0;
        for (;;)
            ;
    }
    for (;;) {
        const handler *next;
        __asm__ volatile ("csrrci %0, " CSR_NAME(CSR_MNXTI) ", 8" : "=r"(next) :: "memory");
        if (!next)
            break;
        (*next)();
    }
}

/* The interrupts' triggers, and their priorities: the camera's UART has the least time. */
static void irq_setup(void)
{
    csr_write(mtvec, (uintptr_t)&trap);
    csr_write(CSR_MTVT, (uintptr_t)VECTORS);
    csr_write(CSR_MINTTHRESH, 0);
    clic_setup(CLIC_BOSON, CLIC_LEVEL, 3);
    clic_setup(CLIC_FRAME, CLIC_EDGE, 2);
    clic_setup(CLIC_BLIT, CLIC_EDGE, 1);
    clic_setup(CLIC_TIMER, CLIC_LEVEL, 0);
}

/* The raster of the output in use, taken at the end of the frame being sent. */
static void raster_setup(void)
{
    const struct output *o = &OUTPUTS[mode_used()];
    RASTER_H0 = RASTER_H0_ACTIVE(o->h[0]) | RASTER_H0_FRONT(o->h[1]);
    RASTER_H1 = RASTER_H1_SYNC(o->h[2]) | RASTER_H1_BACK(o->h[3]) | RASTER_H1_POSITIVE(1);
    RASTER_V0 = RASTER_V0_ACTIVE(o->v[0]) | RASTER_V0_FRONT(o->v[1]);
    RASTER_V1 = RASTER_V1_SYNC(o->v[2]) | RASTER_V1_BACK(o->v[3]) | RASTER_V1_POSITIVE(1);
    RASTER_PIXEL_DIV = o->div;
    RASTER_COMMIT = 1;
}

/* Output pixel (line) n samples the picture at start + n * step (16.16): sample centres lined
 * up, so the picture's edges are the window's. */
static uint32_t step_for(uint32_t size, uint32_t out) { return (size * 65536u + out / 2) / out; }

/* The picture into the raster, by the scaling setting: unscaled; the largest whole multiple that
 * fits; the largest size that fits (its aspect kept: bars at two sides, the inside edge); the
 * smallest that covers the raster (the outside edge, the rest cropped); or the raster's size. */
static void video_setup(void)
{
    if (!video_open)
        return;
    uint32_t w = have_camera ? camera.width : 640, h = have_camera ? camera.height : 512;
    uint32_t rw = raster_h0_active_get(), rh = raster_v0_active_get();
    uint32_t ow = w, oh = h;                 /* the picture's whole size on the output */
    switch (model()->scaling) {
    case SCALE_INTEGER: {
        uint32_t k = rw / w < rh / h ? rw / w : rh / h;
        ow = w * (k ? k : 1);
        oh = h * (k ? k : 1);
        break;
    }
    case SCALE_FIT:
    case SCALE_FILL:
        if ((rw * h <= rh * w) == (model()->scaling == SCALE_FIT)) {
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
    if (!model()->smooth) {                  /* the nearest pixel: round, not floor */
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
               | VIDEO_CTRL_PATTERN_MODE(1) | VIDEO_CTRL_SMOOTH(model()->smooth);
}

/* The raster changed (here or from the host): the overlay, the picture and the sync to suit. */
static uint32_t raster_seen;
static void apply_sync(void);
static void measure_reset(void);
static void raster_changed(void)
{
    raster_seen = RASTER_V1 ^ RASTER_H0 ^ RASTER_H1;
    gfx_resize(raster_h0_active_get(), raster_v0_active_get());
    if (!fw_ctrl_host_get())
        video_setup();
    apply_sync();
    measure_reset();
    view_reset_counts();
    view_invalidate();
}

static void apply_palette(void)
{
    palette_load(model()->palette);
    for (uint32_t i = 0; i < 64; i++)           /* the histogram's strip of it */
        gfx_picture(i, palette_colour(model()->palette, i * 4 + 2));
}
static void apply_agc(void) { agc_mode(model()->agc); }
static void apply_scaling(void) { video_setup(); view_reset_counts(); }
static void splash_output(void)
{
    if (fallback)
        splash_warn("output: %s is not listed by this display", app_output_name(model()->output));
    splash_print("output: %s", app_output_name(output_used()));
}

static void apply_output(void)
{
    raster_setup();
    splash_output();
    raster_changed();
}

/* A display's EDID was read: what Auto makes of it, and whether the mode set suits the display
 * (Auto's is used if not; the setting stays). Returns whether that changes the output. */
static int output_choose(void)
{
    int was = mode_used();
    auto_mode = (uint8_t)edid_choose(&display.edid, (1u << N_MODES) - 1);
    fallback = model()->output && !edid_takes(&display.edid, model()->output - 1);
    model_touch();
    return mode_used() != was;
}

/* ---- Flat field corrections ---- */

/* Milliseconds from the 100 Hz tick (TIMER_UPTIME wraps every 71 s; this, after 497 days). */
static uint32_t now_ms(void) { return ticks * 10u; }

static uint32_t ffc_seen_frame, ffc_seen_ms, ffc_asked_ms, ffc_poll_ms;
static int ffc_seen;
static uint32_t rate_frame, rate_ms, rate_hz = 60;   /* the camera core's frame rate */
static int rate_known;

static void apply_ffc(void)
{
    if (have_camera && boson_set(BOSON_SETFFCMODE, model()->ffc == FFC_CAMERA ? 1 : 0) != 0)
        view_toast("Camera did not answer", NO_NUM, 2000);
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
 * whatever the FFC setting says: the camera's correction only suits the rate it was made at. It
 * waits for the rate to settle, and for the menu to stop being stepped through. */
#define LONG_FFC_FRAMES 16u
#define LONG_FFC_SETTLE_MS 1500u
#define START_SETTLE_MS 300u            /* at the start-up nobody is stepping through a menu */
enum { LONG_IDLE, LONG_WAIT, LONG_RUNNING };
static int long_state;
static uint32_t long_ms, long_rate, long_frames_was, long_ffc_was;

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
    if (long_state == LONG_WAIT && now - long_ms >= (camera_state() == CAM_FFC ? START_SETTLE_MS : LONG_FFC_SETTLE_MS)
        && t->ffc_state != 2) {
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
        EVENT("ffc: long, for sync at %u mHz%s", ran_rate & 0x7FFFFFFFu, bad ? " refused" : "");
        if (camera_state() == CAM_RUN)
            view_toast(bad ? "Long FFC refused" : "Long flat field correction", NO_NUM, 2000);
        long_ffc_was = t->ffc_frame;
        long_state = LONG_RUNNING;
        long_ms = ffc_asked_ms = now_ms();
    } else if (long_state == LONG_RUNNING && t->ffc_state != 2
               && (now - long_ms >= 5000u || (camera.telemetry && t->ffc_frame != long_ffc_was))) {
        if (camera.telemetry && t->ffc_frame == long_ffc_was)
            EVENT_WARN("ffc: the camera shows none done");
        else
            EVENT("ffc: done in %u ms", now - long_ms);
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
    if (!have_camera || now - ffc_poll_ms < (camera_state() == CAM_FFC ? 50u : 250u))
        return;
    ffc_poll_ms = now;
    if (app_usb_boson() && !camera_sending(now))    /* a PC is restarting or updating it */
        return;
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
    if (long_ffc_poll(now, &t) || camera_state() != CAM_RUN)
        return;
    if (model()->ffc <= FFC_OFF || t.ffc_state == 2 || now - ffc_asked_ms < 10000)
        return;
    static const uint16_t MINUTES[] = { 1, 5, 15 }, DECI_C[] = { 5, 10, 20 };
    int due = 0;
    if (model()->ffc <= FFC_15MIN) {
        uint32_t last = ffc_seen && ffc_seen_ms > ffc_asked_ms ? ffc_seen_ms : ffc_asked_ms;
        due = now - last >= MINUTES[model()->ffc - FFC_1MIN] * 60000u;
    } else if (camera.telemetry && t.ffc_state) {
        int32_t d = (int32_t)t.fpa_dk - (int32_t)t.ffc_fpa_dk;
        due = (uint32_t)(d < 0 ? -d : d) >= DECI_C[model()->ffc - FFC_HALF_C];
    }
    if (due) {
        ffc_asked_ms = now;
        if (boson_run(BOSON_RUNFFC) != 0)
            EVENT_WARN("ffc: no answer");
    }
}

static void apply_averager(void)
{
    if (have_camera && boson_set(GAO_SETAVERAGERSTATE, model()->averager) != 0)
        view_toast("Camera did not answer", NO_NUM, 2000);
    apply_sync();
}

/* a / b in thousandths, without a 64-bit divide: b up to 4.29 million. */
static uint32_t milli(uint32_t a, uint32_t b) { return b ? a / b * 1000u + a % b * 1000u / b : 0; }

/* The video PLL's reference is 1440 MHz / RasterPixelDiv, and the pixel clock 17 / 5 of it. */
uint32_t app_ref_hz(void) { return 1440000000u / raster_pixel_div_div_get(); }
uint32_t app_pixel_hz(void) { return 2448000000u / raster_pixel_div_div_get() * 2; }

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

/* The output's frame rate measured: the frame interrupts of about a second against TIMER_UPTIME. */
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
static void apply_sync(void)
{
    if (!have_camera || !camera.ext_sync)
        return;
    int dbl = model()->averager && app_display_mhz() <= 30200u;
    BOSON_CTRL = (BOSON_CTRL & ~BOSON_CTRL_DOUBLE_RATE_MASK) | BOSON_CTRL_DOUBLE_RATE(dbl);
    long_ffc_rate(app_display_mhz() | (uint32_t)model()->averager << 31);
}

void app_apply(uint32_t item)
{
    switch (item) {
    case M_PALETTE:   apply_palette();  break;
    case M_CONTRAST:  apply_agc();      break;
    case M_SCALING:
    case M_SMOOTHING: apply_scaling();  break;
    case M_AVERAGER:  apply_averager(); break;
    case M_OUTPUT:    fallback = 0; apply_output(); break;     /* picked: used, listed or not */
    case M_FFC:       apply_ffc();      break;
    }                                   /* (M_STATUS, M_WIDGETS: the view's) */
}

int app_run_ffc(void)
{
    int ok = have_camera && boson_run(BOSON_RUNFFC) == 0;
    if (ok)
        view_toast("Flat field correction", NO_NUM, 1500);
    else
        view_toast(have_camera ? "Camera did not answer" : "No camera", NO_NUM, 2000);
    return ok ? 0 : -1;
}

void app_camera_setup(void)
{
    apply_ffc();
    apply_averager();                   /* and the sync's rate, which asks for the long FFC */
    long_state = LONG_WAIT;             /* (with no external sync too, or a camera reset at this rate) */
    long_ms = now_ms();
}

int app_camera_ffc(void)
{
    ffc_poll();
    return long_state == LONG_IDLE;
}

void app_camera_lost(void)
{
    view_toast("Camera stopped: restarting it", NO_NUM, 15000);
}

void app_video_open(void)
{
    video_open = 1;
    video_setup();
    view_reset_counts();
    splash_end(3);
}

static void splash_display(void)
{
    if (display.present)
        splash_print("display: %s, %s", display.edid.name[0] ? display.edid.name : "unnamed",
                     display.edid.valid ? "EDID read" : "bad EDID");
    else
        splash_print("display: no EDID");
}

int main(void)
{
    LOG("app: start\n");
    irq_setup();
    USB_CTRL = 0;                        /* (the CPU alone may have been restarted) */
    TIMER_CMP = TIMER_UPTIME + TICK;
    TIMER_CTRL = 1;
    clic_enable(CLIC_TIMER, 1);
    csr_set(mstatus, 1u << 3);           /* MIE */

    splash_print("DiVA gateware %08x, 60 MHz VexRiscv", SYS_GIT_REV);
    board_read();
    splash_print("board: %s", board_id);
    LOG("board: %x %x, UUID %u\n", (uint32_t)board_id[0], (uint32_t)board_short()[0], board_has_uuid);
    if (HR_TEST_ERRORS)                 /* (the boot program's test) */
        splash_warn("hyperram: %u bad words of %u, first at %08x", HR_TEST_ERRORS, HR_TEST_LENGTH,
                    HYPERRAM_BASE + HR_TEST_FIRST * 4);
    else
        splash_print("hyperram: %u KiB tested, 0 errors", HR_TEST_LENGTH / 256);

    /* The settings: saved ones, unless B is held at start (as the LiteX firmware did). */
    int reset = sys_buttons_b_get();
    model_load(reset);

    if (display_start(now_ms()))
        output_choose();
    raster_setup();
    gfx_init();
    gfx_resize(raster_h0_active_get(), raster_v0_active_get());
    apply_palette();
    apply_agc();
    if (reset)
        splash_print("settings: reset (button B held)");
    splash_display();
    splash_output();
    splash_start();
    camera_start(now_ms());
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
            view_reset_counts();
            apply_palette();
            apply_agc();
            view_toast("Local control", NO_NUM, 1500);
        }
        was_host = host;
        if (ev)
            menu_event(ev);
        if (!host) {
            camera_poll(now_ms());
            if (have_camera) {
                agc_frame();
                ffc_poll();
            }
        }
        int had_display = display.present;
        int new_edid = !host && display_poll(now_ms());
        if (had_display != display.present || new_edid)
            splash_display();
        if (new_edid) {
            if (output_choose()) {
                apply_output();
                view_toast(app_output_name(output_used()), NO_NUM, 3000);
            }
            model_touch();               /* the menu shows what the display lists */
        }
        command_poll();
        menu_poll(now_ms());
        measure_poll();
        view_poll();
    }
}
