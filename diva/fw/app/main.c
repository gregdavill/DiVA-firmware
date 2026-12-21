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
#include "diva.h"
#include "gfx.h"
#include "palettes.h"
#include "settings.h"
#include "timing.h"
#include "ui.h"

#define TICK (SYNC_HZ / 100)          /* 100 Hz */

volatile uint32_t ticks;

static const struct settings DEFAULTS = { .palette = 4, .agc = AGC_EQUALISE, .zoom = 1 };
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

static void video_setup(void)
{
    uint32_t w = have_camera ? camera.width : 640, h = have_camera ? camera.height : 512;
    uint32_t scale = (w <= 320 && settings.zoom) ? 2 : 1;
    VIDEO_CTRL = 0;                      /* sizes change with the pipeline stopped */
    VIDEO_SIZE = VIDEO_SIZE_WIDTH(w) | VIDEO_SIZE_HEIGHT(h);
    VIDEO_WINDOW = VIDEO_WINDOW_X0((1280 - w * scale) / 2) | VIDEO_WINDOW_Y0((720 - h * scale) / 2);
    SCALE_OUT = SCALE_OUT_OUT_W(w * scale) | SCALE_OUT_OUT_H(h * scale);
    SCALE_H_STEP = SCALE_V_STEP = 0x10000u / scale;
    VIDEO_CTRL = VIDEO_CTRL_ENABLE(1) | VIDEO_CTRL_SOURCE(have_camera ? 1 : 0)
               | VIDEO_CTRL_PATTERN_MODE(1);
}

void app_apply_palette(void) { palette_load(settings.palette); }
void app_apply_agc(void) { agc_mode(settings.agc); }
void app_apply_zoom(void) { video_setup(); ui_reset_counts(); }
void app_apply_debug(void) {}

void app_apply_averager(void)
{
    if (have_camera && boson_set(GAO_SETAVERAGERSTATE, settings.averager) != 0)
        ui_toast("Camera did not answer", NO_NUM, 2000);
    app_apply_sync();
}

/* The output's frame rate in mHz, from the raster registers (at the built pixel clock). */
#define PIXEL_HZ 74250000u
uint32_t app_display_mhz(void)
{
    uint32_t h = raster_h0_active_get() + raster_h0_front_get() + raster_h1_sync_get()
                 + raster_h1_back_get();
    uint32_t v = raster_v0_active_get() + raster_v0_front_get() + raster_v1_sync_get()
                 + raster_v1_back_get();
    return PIXEL_HZ / h * 1000u / v;    /* the line rate first: 32-bit, no 64-bit divide */
}

/* The averaging core takes every other sync pulse: two a frame keep it at our rate, where
 * that stays within the camera's limit (60.4 Hz; closer pulses are ignored). */
void app_apply_sync(void)
{
    if (!have_camera || !camera.ext_sync)
        return;
    int dbl = settings.averager && app_display_mhz() <= 30200u;
    BOSON_CTRL = (BOSON_CTRL & ~BOSON_CTRL_DOUBLE_RATE_MASK) | BOSON_CTRL_DOUBLE_RATE(dbl);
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

    gfx_init();
    app_apply_palette();
    app_apply_agc();
    ui_init();
    ui_toast(reset ? "Settings reset. Looking for the camera" : "DiVA: looking for the camera",
             NO_NUM, 30000);
    ui_redraw();

    have_camera = boson_init(&camera, 10000) == 0;
    if (have_camera) {
        app_apply_averager();
        ui_toast("Boson found, serial", camera.serial, 3000);
    } else {
        ui_toast("No camera: showing a test pattern", NO_NUM, 5000);
    }
    video_setup();
    ui_reset_counts();

    int was_host = 0;
    uint32_t raster_seen = RASTER_V1 ^ RASTER_H0;
    for (;;) {
        uint32_t raster_now = RASTER_V1 ^ RASTER_H0;
        if (raster_now != raster_seen) {           /* the output's rate may have changed */
            raster_seen = raster_now;
            app_apply_sync();
        }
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
        if (!host && have_camera)
            agc_frame();
        ui_poll();
    }
}
