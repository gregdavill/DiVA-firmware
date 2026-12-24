/* The camera's start-up (app/camera.c) against cameras that do and do not do as they should. */
#include <stdio.h>
#include <string.h>
#include "app.h"
#include "boson.h"
#include "camera.h"
#include "splash.h"

static int bad;
#define CHECK(c) do { if (!(c)) { printf("%s, line %d: %s\n", name, __LINE__, #c); bad = 1; } } while (0)

static const char *name;
/* The camera: ms from a reset's end to video and to answers (0: never), and which boot is the
 * first to answer; and what the firmware has done with it. */
static int crashed, stopped, stops;      /* its video, by settings during its own correction */
static uint32_t ready_at, video_at, answer_at, now, booted, reset_from, reset_ms;
static int good_boot, resets, in_reset, setup_fails, plugged_at;
static int opened_on_it, listening, asked_early, setups, applied, opened, ffc_polls, order_bad, ffc_never;
int have_camera;
struct boson_info camera;

static uint32_t up(void) 
{
    uint32_t from = booted > (uint32_t)plugged_at ? booted : (uint32_t)plugged_at;
    return in_reset || now < from ? 0 : now - from;
}
void boson_reset(int on)
{
    if (on) { in_reset = 1; reset_from = now; resets++; opened_on_it = 0; }
    else { in_reset = crashed = stopped = 0; reset_ms = now - reset_from; booted = now; }
}
uint32_t boson_frames(void) { return stopped ? 5u : 0xFFF0u + (video_at && up() > video_at ? (up() - video_at) / 16 : 0); }
/* `hang_at`: from then on (ms after its first boot) it sends the same picture. */
static uint32_t hang_at;
static int lost;
uint32_t boson_fresh(void)
{
    uint32_t t = hang_at && resets == 1 && up() > hang_at ? hang_at : up();
    return video_at && t > video_at && !stopped ? (t - video_at) / 16 : 0;
}
uint32_t boson_hash(void) { return 0x1234; }
void app_camera_lost(void) { lost++; }
/* The camera has the USB between these times (ms after the run's start). */
static uint32_t t0, usb_from, usb_to;
int app_usb_boson(void) { return now - t0 >= usb_from && now - t0 < usb_to; }
int boson_answers(void)
{
    if (up() < (ready_at ? ready_at : video_at + 5000)) crashed = asked_early = 1;
    if (crashed) return 0;
    return answer_at && resets >= good_boot && up() >= answer_at;
}
int boson_setup(struct boson_info *i) { setups++; i->width = 640; i->telemetry = 1; return setup_fails-- > 0 ? -2 : 0; }
void boson_telemetry(struct boson_telem *t)
{
    uint32_t f = up() / 16;
    *t = (struct boson_telem){ .frame = f, .ffc_state = up() < 15500 ? 0 : up() < 16000 ? 2 : 3 };
}
int boson_sync(struct boson_info *i)
{
    if (up() < 16000 && i->telemetry) order_bad = 1;
    if (stops > 0) { stops--; stopped = 1; }
    return 0;
}
void boson_listen(int on) { listening = on; }
void boson_text_poll(void) {}
int boson_ready(void) { return listening && ready_at && up() >= ready_at; }
void app_camera_setup(void) { applied++; if (!have_camera || opened_on_it) order_bad = 1; }
int app_camera_ffc(void) { if (!applied) order_bad = 1; return ++ffc_polls >= 100 && !ffc_never; }
void app_video_open(void) { opened++; opened_on_it |= have_camera; }
void splash_print(const char *f, ...) { (void)f; }
void splash_warn(const char *f, ...) { (void)f; }

static uint32_t run(const char *n, uint32_t video, uint32_t answer, int boot, int fails, int plug, uint32_t ms)
{
    name = n; video_at = video; answer_at = answer; good_boot = boot; setup_fails = fails; plugged_at = plug;
    resets = opened_on_it = listening = asked_early = setups = applied = opened = ffc_polls = order_bad = 0;
    now += 1000;
    uint32_t t_open = 0;
    t0 = now;
    if (plug) plugged_at += (int)now;
    booted = now;
    camera_start(now);
    for (; now - t0 < ms; now += 10) {
        camera_poll(now);
        if (opened && !t_open) t_open = now - t0;
    }
    CHECK(!asked_early && !order_bad && reset_ms >= 50 && reset_ms <= 80);
    return t_open;
}

int main(void)
{
    ready_at = 15260;
    uint32_t t = run("good", 14120, 15300, 1, 0, 0, 60000);
    CHECK(camera_state() == CAM_RUN && have_camera && resets == 1 && opened == 1 && t < 17600);
    CHECK(setups == 1 && applied == 1 && listening);
    t = run("absent", 0, 0, 1, 0, 0, 60000);
    CHECK(camera_state() == CAM_NONE && !have_camera && opened == 1 && resets == 1 && t < 20200);
    t = run("mute", 14120, 0, 1, 0, 0, 120000);         /* video, never an answer: not for ever */
    CHECK(camera_state() == CAM_NONE && !have_camera && opened == 1 && resets == 2);
    t = run("second boot", 14120, 15300, 2, 0, 0, 60000);
    CHECK(camera_state() == CAM_RUN && have_camera && resets == 2 && opened == 1);
    t = run("setup fails once", 14120, 15300, 1, 1, 0, 60000);
    CHECK(camera_state() == CAM_RUN && resets == 2 && opened == 1 && setups == 2);
    t = run("late", 14120, 15300, 1, 0, 30000, 90000);  /* the pattern, then the camera */
    CHECK(camera_state() == CAM_RUN && have_camera && opened == 2 && t < 20200);
    stops = 1;                                          /* not opened on nothing */
    t = run("video stops", 14120, 15300, 1, 0, 0, 60000);
    CHECK(camera_state() == CAM_RUN && resets == 2 && opened == 1);
    ready_at = 0;
    t = run("no text", 14120, 15300, 1, 0, 0, 60000);
    CHECK(camera_state() == CAM_RUN && resets == 1 && t > 19100 && t < 21000);
    ready_at = 15260;
    ffc_never = 1;
    t = run("no ffc", 14120, 15300, 1, 0, 0, 60000);    /* the video opens all the same */
    CHECK(camera_state() == CAM_RUN && opened == 1 && t < 24500);
    ffc_never = 0;
    CHECK(!lost);                                       /* nobody restarted a camera that ran */
    hang_at = 40000;
    t = run("hangs", 14120, 15300, 1, 0, 0, 90000);     /* its frames still coming */
    CHECK(camera_state() == CAM_RUN && have_camera && resets == 2 && opened == 2 && lost == 1);
    /* Not while a PC has its USB: 5 s after it is back. */
    usb_from = 30000; usb_to = 80000; lost = 0;
    t = run("hangs, USB", 14120, 15300, 1, 0, 0, 84000);
    CHECK(camera_state() == CAM_RUN && resets == 1 && !lost);
    t = run("hangs, USB back", 14120, 15300, 1, 0, 0, 110000);
    CHECK(camera_state() == CAM_RUN && resets == 2 && opened == 2 && lost == 1);
    hang_at = 0;
    usb_from = 1000; usb_to = 40000;                    /* nor if its start-up goes wrong */
    t = run("mute, USB", 14120, 15300, 2, 0, 0, 39000);
    CHECK(camera_state() == CAM_HELD && resets == 1 && !opened);
    t = run("mute, USB back", 14120, 15300, 2, 0, 0, 70000);
    CHECK(camera_state() == CAM_RUN && have_camera && resets == 2 && opened == 1);
    if (!bad)
        printf("camera: ok\n");
    return bad;
}
