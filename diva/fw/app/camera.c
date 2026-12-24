#include "camera.h"
#include "app.h"
#include "boson.h"
#include "splash.h"

/* From the end of its reset the camera sends nothing for 13 s, then its boot text. Its video starts
 * about 14 s in, and the text's last line follows up to 1.2 s later. A command sent before that
 * line crashes it. */
#define RESET_MS    60u         /* 50, and a tick */
#define VIDEO_MS    20000u
#define ANSWER_MS   6000u
#define OWN_FFC_MS  3000u       /* over 1.9 s after the first video (640) */
#define FFC_MS      6000u
#define STOPPED_MS  500u
#define HUNG_MS     5000u       /* well over a correction (0.6 s), or a change of output */
#define ASK_EVERY   250u
#define SETTLE_MS   5000u       /* for a camera that does not print that line: long enough before */
#define READY_MS    100u        /* and a little after the line, for one that does */
#define TRIES       2           /* boots, before giving up on a camera that sends video */

static enum camera_state state;
static uint32_t since, asked, frames0, booted, telem0;
static uint32_t frames_was, moved;      /* the last frame, and when */
static uint32_t fresh_was, fresh_at;    /* the last picture that was new, and when */
static int tries, deaf, ready;

enum camera_state camera_state(void) { return state; }

static void enter(enum camera_state s, uint32_t now) { state = s; since = now; }

int camera_sending(uint32_t now) { return now - moved < STOPPED_MS; }

static uint32_t new_frames(void) { return (boson_frames() - frames0) & 0xFFFFu; }

static void reset(uint32_t now)
{
    boson_listen(0);
    boson_reset(1);
    tries++;
    enter(CAM_RESET, now);
}

void camera_start(uint32_t now)
{
    tries = deaf = 0;
    have_camera = 0;
    reset(now);
}

static void none(uint32_t now)
{
    splash_warn("no camera: showing a test pattern");
    deaf = new_frames() >= 3;           /* its video works: it is not one yet to arrive */
    frames0 = boson_frames();
    have_camera = 0;
    enter(CAM_NONE, now);
    app_video_open();
}

/* It sends video but does not do as it is told. */
static void failed(uint32_t now)
{
    if (app_usb_boson())
        enter(CAM_HELD, now);
    else if (tries < TRIES)
        reset(now);
    else
        none(now);
}

void camera_poll(uint32_t now)
{
    uint32_t t = now - since;
    boson_text_poll();
    if (boson_frames() != frames_was) {
        frames_was = boson_frames();
        moved = now;
    }
    if (boson_fresh() != fresh_was) {
        fresh_was = boson_fresh();
        fresh_at = now;
    }
    switch (state) {
    case CAM_RESET:
        if (t < RESET_MS)
            break;
        boson_reset(0);
        boson_listen(1);
        frames0 = boson_frames();
        booted = now;
        EVENT("boson: reset, booting");
        enter(CAM_BOOT, now);
        break;
    case CAM_BOOT:
        if (new_frames() >= 3) {
            EVENT("boson: video after %u ms", now - booted);
            ready = 0;
            enter(CAM_SETTLE, now);
        } else if (t >= VIDEO_MS) {
            EVENT_WARN("boson: no video in %u s", VIDEO_MS / 1000u);
            none(now);
        }
        break;
    case CAM_SETTLE:
        if (!ready && boson_ready()) {
            ready = 1;
            asked = now;                        /* (when the line was seen) */
        }
        if (ready ? now - asked >= READY_MS : t >= SETTLE_MS) {
            asked = now - ASK_EVERY;
            enter(CAM_ANSWER, now);
        }
        break;
    case CAM_ANSWER:
        if (now - asked < ASK_EVERY)
            break;
        asked = now;
        if (boson_answers()) {
            EVENT("boson: answers after %u ms", now - booted);
            enter(CAM_CONFIGURE, now);
        } else if (t >= ANSWER_MS) {
            EVENT_WARN("boson: no answer in %u s", ANSWER_MS / 1000u);
            failed(now);
        }
        break;
    case CAM_CONFIGURE:
        if (boson_setup(&camera) != 0) {
            EVENT_WARN("boson: setting it up failed");
            failed(now);
            break;
        }
        if (camera.telemetry) {
            struct boson_telem tm;
            boson_telemetry(&tm);
            telem0 = tm.frame;                  /* (may be from before the reset) */
        }
        enter(CAM_OWN_FFC, now);
        break;
    case CAM_OWN_FFC: {
        struct boson_telem tm = { 0 };
        if (camera.telemetry)
            boson_telemetry(&tm);
        if (!(tm.ffc_state == 3 && tm.frame != telem0) && t < OWN_FFC_MS)
            break;
        boson_sync(&camera);
        have_camera = 1;
        app_camera_setup();
        enter(CAM_FFC, now);
        break;
    }
    case CAM_FFC:
        if (!app_camera_ffc()) {
            if (t < FFC_MS)
                break;
            EVENT_WARN("ffc: not seen to finish");
        }
        if (!camera_sending(now)) {
            EVENT_WARN("boson: its video has stopped");
            have_camera = 0;
            failed(now);
            break;
        }
        EVENT("video: open");
        enter(CAM_RUN, now);
        fresh_at = now;
        app_video_open();
        break;
    case CAM_NONE:
        if (!deaf && new_frames() >= 3) {       /* one was plugged in */
            tries = 1;
            booted = now;
            ready = 0;
            EVENT("boson: video");
            enter(CAM_SETTLE, now);
        }
        break;
    case CAM_HELD:
        if (!app_usb_boson())
            failed(now);
        break;
    case CAM_RUN: {
        if (app_usb_boson())
            fresh_at = now;
        if (now - fresh_at < HUNG_MS)
            break;
        /* What it was still doing, for the log. */
        struct boson_telem tm = { 0 };
        if (camera.telemetry)
            boson_telemetry(&tm);
        EVENT_WARN("boson: hung: no new picture in %u s", HUNG_MS / 1000u);
        EVENT_WARN("  frames %s, telemetry frame %u, ffc %u, hash %08x", camera_sending(now) ? "coming" : "stopped",
                   tm.frame, tm.ffc_state, boson_hash());
        EVENT_WARN("  commands %s", boson_answers() ? "answered" : "not answered");
        app_camera_lost();
        camera_start(now);
        break;
    }
    }
}
