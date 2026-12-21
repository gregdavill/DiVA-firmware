/* FLIR's framed protocol: 0x8E, channel 0, sequence, function and status words (big endian),
 * arguments, CRC-16 (0x1021, initial 0x1D0F, over the unescaped bytes from the channel on), 0xAE;
 * 0x8E/0xAE/0x9E within a frame are sent as 0x9E and the byte less 0x0D. */
#include "boson.h"
#include "console.h"
#include "diva.h"
#include "timing.h"

#define START 0x8Eu
#define END   0xAEu
#define ESC   0x9Eu
#define REPLY_MS 400u

static uint32_t seq;

static uint16_t crc16(uint16_t crc, const uint8_t *p, uint32_t n)
{
    while (n--) {
        crc ^= (uint16_t)(*p++ << 8);
        for (int i = 0; i < 8; i++)
            crc = (crc & 0x8000u) ? (uint16_t)(crc << 1 ^ 0x1021u) : (uint16_t)(crc << 1);
    }
    return crc;
}

static void tx(uint8_t b)
{
    while (boson_uart_tx_full_get()) {}
    BOSON_TX = b;
}

static void tx_body(uint8_t b)
{
    if (b == START || b == END || b == ESC) {
        tx(ESC);
        tx((uint8_t)(b - 0x0D));
    } else {
        tx(b);
    }
}

static int rx(uint32_t deadline)
{
    for (;;) {
        uint32_t v = BOSON_RX;                  /* a read takes the byte */
        if (v & BOSON_RX_VALID_MASK)
            return (int)(v & 0xFFu);
        if (time_after(deadline))
            return -1;
    }
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v;
}

static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

int boson_command(uint32_t fn, const uint8_t *args, uint32_t n_args,
                  uint8_t *reply, uint32_t reply_max, uint32_t *status)
{
    uint8_t body[96];
    if (n_args > sizeof body - 15)
        return -2;
    while (BOSON_RX & BOSON_RX_VALID_MASK) {}   /* drop stale bytes */
    seq++;
    body[0] = 0;
    put32(body + 1, seq);
    put32(body + 5, fn);
    put32(body + 9, 0xFFFFFFFFu);
    for (uint32_t i = 0; i < n_args; i++)
        body[13 + i] = args[i];
    uint32_t n = 13 + n_args;
    uint16_t crc = crc16(0x1D0F, body, n);
    body[n++] = (uint8_t)(crc >> 8);
    body[n++] = (uint8_t)crc;
    tx(START);
    for (uint32_t i = 0; i < n; i++)
        tx_body(body[i]);
    tx(END);

    uint32_t deadline = deadline_ms(REPLY_MS);
    for (;;) {                                  /* frames until ours */
        int c;
        do {
            c = rx(deadline);
            if (c < 0)
                return -1;
        } while (c != START);
        n = 0;
        for (;;) {
            c = rx(deadline);
            if (c < 0)
                return -1;
            if (c == END)
                break;
            if (c == ESC) {
                c = rx(deadline);
                if (c < 0)
                    return -1;
                c += 0x0D;
            }
            if (n < sizeof body)
                body[n++] = (uint8_t)c;
        }
        if (n < 15 || crc16(0x1D0F, body, n) != 0)
            return -2;
        if (get32(body + 1) != seq)
            continue;
        uint32_t st = get32(body + 9);
        if (status)
            *status = st;
        if (st)
            return -3;
        uint32_t len = n - 15;
        for (uint32_t i = 0; i < len && i < reply_max; i++)
            reply[i] = body[13 + i];
        return (int)len;
    }
}

int boson_set(uint32_t fn, uint32_t value)
{
    uint8_t a[4];
    put32(a, value);
    int r = boson_command(fn, a, 4, 0, 0, 0);
    return r < 0 ? r : 0;
}

int boson_run(uint32_t fn)
{
    int r = boson_command(fn, 0, 0, 0, 0, 0);
    return r < 0 ? r : 0;
}

/* Bytes sent to a Boson while it boots can keep it from finishing (no start-up FFC, and no
 * replies after): wait for its video, then let it settle, before the first command. */
#define BOOT_SETTLE_MS  5000

static uint32_t frames(void)
{
    return (BOSON_STATUS & BOSON_STATUS_FRAMES_MASK) >> BOSON_STATUS_FRAMES_SHIFT;
}

int boson_init(struct boson_info *info, uint32_t timeout_ms)
{
    uint32_t deadline = deadline_ms(timeout_ms);
    uint8_t buf[32];
    int r;
    uint32_t f0 = frames();
    while (frames() == f0) {
        if (time_after(deadline)) {
            LOG("boson: no video\n");
            return -1;
        }
        delay_ms(50);
    }
    LOG("boson: video; waiting %u ms before commands\n", BOOT_SETTLE_MS);
    delay_ms(BOOT_SETTLE_MS);
    deadline = deadline_ms(timeout_ms);
    while ((r = boson_command(BOSON_GETCAMERASN, 0, 0, buf, sizeof buf, 0)) < 4) {
        if (time_after(deadline)) {
            LOG("boson: no reply (%d)\n", r);
            return -1;
        }
        delay_ms(1000);
    }
    info->serial = get32(buf);
    r = boson_command(BOSON_GETCAMERAPN, 0, 0, buf, sizeof buf, 0);
    uint32_t i = 0;
    for (; r > 0 && i < 20 && i < (uint32_t)r && buf[i] >= 0x20 && buf[i] < 0x7F; i++)
        info->part[i] = (char)buf[i];
    info->part[i] = 0;
    /* Part numbers 20320... and 20640...: the sensor's width. */
    int big = i >= 5 && info->part[2] == '6' && info->part[3] == '4' && info->part[4] == '0';
    info->width = big ? 640 : 320;
    info->height = big ? 512 : 256;
    LOG("boson: serial %u, %ux%u\n", info->serial, info->width, info->height);

    int bad = 0;
    bad |= boson_set(DVO_SETDISPLAYMODE, 0);
    bad |= boson_set(TELEMETRY_SETSTATE, 1);   /* a row ahead of each frame (boson_telemetry) */
    bad |= boson_set(TELEMETRY_SETLOCATION, 0); /* ahead, not after: some ship set to bottom */
    TELEM_CTRL = TELEM_CTRL_ROWS(1);
    bad |= boson_set(DVO_SETANALOGVIDEOSTATE, 0);
    bad |= boson_set(DVO_SETTYPE, DVO_MONO16);
    bad |= boson_run(DVO_APPLYCUSTOMSETTINGS);
    if (bad)
        LOG("boson: setting up 16-bit output failed\n");
    return bad ? -2 : 0;
}

/* The telemetry row's words (big-endian 16-bit; 32-bit values high word first):
 * see boson.h. */
static uint32_t tw(uint32_t i)
{
    TELEM_INDEX = i;
    return TELEM_DATA;
}

static uint32_t tw32(uint32_t i)
{
    uint32_t hi, lo;
    do {                        /* the row is rewritten at each frame's start: a stable pair */
        hi = tw(i);
        lo = tw(i + 1);
    } while (tw(i) != hi);
    return hi << 16 | lo;
}

void boson_telemetry(struct boson_telem *t)
{
    t->frame = tw32(42);
    t->ffc_frame = tw32(44);
    t->ffc_state = tw(38);
    t->fpa_dk = tw(47);
    t->ffc_fpa_dk = tw(48);
}
