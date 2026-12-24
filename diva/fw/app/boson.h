/* The FLIR Boson's control port: its framed command protocol over the UART. */
#pragma once
#include <stdint.h>

#define BOSON_GETCAMERASN          0x00050002u
#define BOSON_GETCAMERAPN          0x00050004u
#define BOSON_GETSENSORSN          0x00050006u
#define BOSON_GETSENSORPN          0x0005003Fu
#define BOSON_RUNFFC               0x00050007u
#define BOSON_SETFFCMODE           0x00050012u   /* 0: manual (on command), 1: automatic */
#define BOSON_GETSOFTWAREREV       0x00050022u
#define TELEMETRY_SETSTATE         0x00040001u
#define BOSON_SETEXTSYNCMODE       0x00050098u   /* 0: off, 1: master, 2: slave */
#define BOSON_GETEXTSYNCMODE       0x00050099u
#define TELEMETRY_GETSTATE         0x00040002u
#define TELEMETRY_SETLOCATION      0x00040003u   /* 0: top, 1: bottom */
#define TELEMETRY_GETLOCATION      0x00040004u
#define DVO_SETANALOGVIDEOSTATE    0x00060004u
#define DVO_APPLYCUSTOMSETTINGS    0x0006000Cu
#define DVO_SETDISPLAYMODE         0x0006000Du
#define DVO_SETTYPE                0x0006000Fu
#define GAO_SETAVERAGERSTATE       0x0000000Bu
#define GAO_SETNUMFFCFRAMES        0x0000000Du   /* frames an FFC averages: 2, 4, 8 or 16 */
#define GAO_GETNUMFFCFRAMES        0x0000000Eu

#define DVO_MONO16 0u

/* A command and its reply. Returns the reply's data length, or a negative error: -1 no reply,
 * -2 a bad reply, -3 the camera's status (not 0) in *status. */
int boson_command(uint32_t fn, const uint8_t *args, uint32_t n_args,
                  uint8_t *reply, uint32_t reply_max, uint32_t *status);
int boson_set(uint32_t fn, uint32_t value);          /* one u32 argument; 0 or an error */
int boson_run(uint32_t fn);                          /* no arguments */

/* From the telemetry row (TelemCtrl.rows 1; word offsets on a Boson 320, revision 2):
 * 38 FFC state, 42-43 frame counter, 44-45 the frame of the last FFC, 47 the FPA's
 * temperature and 48 its temperature at the last FFC (both in 0.1 K). */
struct boson_telem {
    uint32_t frame, ffc_frame;
    uint32_t ffc_state;         /* 2 in progress, 3 done (0 never) */
    uint32_t fpa_dk, ffc_fpa_dk;
};
void boson_telemetry(struct boson_telem *t);

struct boson_info {
    uint32_t serial;
    char part[21];
    uint32_t sensor_serial;     /* 0 and "" if it does not say */
    char sensor_part[21];
    uint16_t width, height;
    uint8_t ext_sync;           /* running from the display's frame pulses */
    uint8_t telemetry;          /* a telemetry row at the top of each frame (TelemCtrl set) */
};

/* The start-up's steps (camera.c). */
void boson_reset(int on);               /* its reset line low, or let go */
uint32_t boson_frames(void);            /* complete frames from its video port (16 bits) */
uint32_t boson_fresh(void);             /* of them, those not the same picture as the one before */
uint32_t boson_hash(void);              /* the last one's hash */
int boson_answers(void);                /* whether it replies to a command (50 ms at most) */
int boson_setup(struct boson_info *info);  /* who it is, 16-bit output, telemetry; 0 if done */
int boson_sync(struct boson_info *info);   /* its frames from the display's pulses; 0 if so */

/* Its text on the UART: listened for from its reset on, and put in the log a line at a time. The
 * host tools borrow the UART for their commands (FwUart). */
void boson_listen(int on);
void boson_receive(void);               /* for the UART's interrupt */
void boson_tick(void);                  /* 100 Hz */
void boson_text_poll(void);
int boson_ready(void);                  /* its text has reached the end of its boot */
