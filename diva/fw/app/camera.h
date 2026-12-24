/* The camera's start-up, a step at a time from the main loop (nothing waits here, but for the
 * commands' own replies):
 *
 *   RESET      its reset line low for 50 ms, always: a known state, whatever was running before
 *   BOOT       its boot text goes to the log, until its video port sends frames
 *   SETTLE     nothing is sent to it until it has printed the last line of its boot: a command
 *              before that crashes it (its video runs on, but it never answers)
 *   ANSWER     asked for its serial number until it answers
 *   CONFIGURE  who it is; its output and telemetry set up
 *   OWN_FFC    it corrects itself once at the end of its boot: that over, its sync, then the
 *              settings (app_camera_setup). Changing those during it can stop the video
 *   FFC        a long flat field correction, at the rate it will run at
 *   RUN        the video open; a camera whose picture stops changing for 5 s (a live one's noise
 *              changes every frame) is started again, whatever it goes on sending
 *   NONE       no camera: the test pattern, until one sends video
 *   HELD       it needs starting again, but it has the USB: a PC may be updating it, which a
 *              reset would break. Once the FPGA has the USB again (a hung one is left alone, too)
 */
#pragma once
#include <stdint.h>

enum camera_state { CAM_RESET, CAM_BOOT, CAM_SETTLE, CAM_ANSWER, CAM_CONFIGURE, CAM_OWN_FFC, CAM_FFC, CAM_RUN, CAM_NONE,
                    CAM_HELD };
enum camera_state camera_state(void);
void camera_start(uint32_t now);        /* pulls the reset line low; `now` in ms */
void camera_poll(uint32_t now);
int camera_sending(uint32_t now);       /* its video port has sent a frame lately */

/* What main.c does at these points. */
void app_camera_setup(void);            /* it is set up: the settings that go to it */
int app_camera_ffc(void);               /* the start-up's correction, polled: 1 when it is over */
void app_camera_lost(void);             /* it has stopped, and is being started again */
void app_video_open(void);              /* RUN or NONE: show frames (or the pattern) */
