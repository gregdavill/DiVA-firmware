/* FLIR's framed protocol: 0x8E, channel 0, sequence, function and status words (big endian),
 * arguments, CRC-16 (0x1021, initial 0x1D0F, over the unescaped bytes from the channel on), 0xAE;
 * 0x8E/0xAE/0x9E within a frame are sent as 0x9E and the byte less 0x0D. */
#include "boson.h"
#include "console.h"
#include "diva.h"
#include "splash.h"
#include "timing.h"

#define START 0x8Eu
#define END   0xAEu
#define ESC   0x9Eu
#define REPLY_MS 400u
#define LENT_TICKS 300u   /* the longest the host has the UART for: 3 s */
#define ASK_MS   50u      /* while it boots: a reply takes 5 ms */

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

/* The bytes received: moved here from the UART's FIFO (64 bytes, 0.7 ms) by its interrupt, at 16
 * waiting, and by the tick for the last few; while listening or in a command, and not while the
 * host has the UART. */
static volatile uint8_t rxq[8192];
static volatile uint32_t rxq_in;
static uint32_t rxq_out;
static volatile int receiving;
static volatile int busy;               /* a command is waiting for its reply */
static volatile int lent;               /* the host has the UART (FwUart) */

static uint32_t irq_off(void)
{
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus));
    return mstatus;
}

static void irq_restore(uint32_t mstatus)
{
    __asm__ volatile ("csrs mstatus, %0" :: "r"(mstatus & 8u));
}

/* What the camera says outside the protocol's frames, its boot text, found by a command instead
 * of its reply. */
static uint8_t text[1024];
static uint32_t text_in, text_out;
static int listening, ready;

static void text_put(uint8_t c)
{
    text[text_in++ % sizeof text] = c;
}

/* With interrupts off, or in one. */
void boson_receive(void)
{
    if (!receiving || lent)
        return;
    for (uint32_t v; (v = BOSON_RX) & BOSON_RX_VALID_MASK;) {
        rxq[rxq_in % sizeof rxq] = (uint8_t)v;
        rxq_in = rxq_in + 1;
    }
}

/* 100 Hz: the last few bytes, and the UART lent to the host between commands. Its interrupt is
 * off meanwhile, as bytes left waiting would keep it raised. */
void boson_tick(void)
{
    static uint32_t ticks;
    uint32_t v = FW_UART;
    boson_receive();
    if (lent) {
        /* Not granted: returned, though asked for again since. The next tick lends it, so a
         * command of ours gets its turn. */
        if (v & FW_UART_GRANTED_MASK) {
            if (++ticks < LENT_TICKS)
                return;
            FW_UART = 0;
        }
        lent = 0;
        irq_enable_boson_set((uint32_t)receiving);
    } else if ((v & FW_UART_REQUEST_MASK) && !busy) {
        ticks = 0;
        lent = 1;
        irq_enable_boson_set(0);
        FW_UART = FW_UART_REQUEST(1) | FW_UART_GRANTED(1);
    }
}

/* The next byte received, or -1. */
static int take(void)
{
    if (rxq_out == rxq_in) {            /* sooner than the interrupt, when it can */
        uint32_t s = irq_off();
        boson_receive();
        irq_restore(s);
        if (rxq_out == rxq_in)
            return -1;
    }
    if (rxq_in - rxq_out > sizeof rxq)
        rxq_out = rxq_in - sizeof rxq;
    return rxq[rxq_out++ % sizeof rxq];
}

static void receive(int on)
{
    uint32_t s = irq_off();
    receiving = on;
    irq_enable_boson_set(on && !lent);
    irq_restore(s);
}

/* The UART for a command, once the host is done with it. */
static void claim(void)
{
    for (;;) {
        uint32_t s = irq_off();
        busy = !lent;
        irq_restore(s);
        if (busy)
            break;
    }
    receive(1);
}

static void release(void)
{
    busy = 0;
    receive(listening);
}

void boson_listen(int on)
{
    ready = 0;
    text_out = text_in;
    rxq_out = rxq_in;
    listening = on;
    receive(on);
}

int boson_ready(void) { return ready; }

void boson_text_poll(void)
{
    static char line[72];
    static uint32_t n;
    static uint32_t in_frame;           /* bytes of it, so that a broken one ends */
    static int word;
    if (text_in - text_out > sizeof text)
        text_out = text_in - sizeof text;
    for (;;) {
        int next = text_out != text_in ? text[text_out++ % sizeof text] : take();
        if (next < 0)
            break;
        uint8_t c = (uint8_t)next;
        if (c == START || in_frame) {           /* a reply nobody waited for */
            in_frame = c != END && in_frame < 256 ? in_frame + 1 : 0;
        } else if (c == '\n' || c == '\r') {
            line[n] = 0;
            if (word)                           /* not the blank lines and rules */
                splash_text(line);
            for (uint32_t i = 0; i + 7 <= n; i++)       /* the last line of its boot */
                ready |= line[i] == 'U' && line[i + 1] == 's' && line[i + 2] == 'b' && line[i + 3] == 'P'
                         && line[i + 4] == 'u' && line[i + 5] == 'm' && line[i + 6] == 'p';
            n = 0;
            word = 0;
        } else if (n < sizeof line - 1) {
            line[n++] = c >= 0x20 && c < 0x7F ? (char)c : '.';
            word |= (c | 0x20) >= 'a' && (c | 0x20) <= 'z';
        }
    }
}

static int rx(uint32_t deadline)
{
    for (;;) {
        int c = take();
        if (c >= 0)
            return c;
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

static int command(uint32_t fn, const uint8_t *args, uint32_t n_args,
                   uint8_t *reply, uint32_t reply_max, uint32_t *status, uint32_t wait_ms)
{
    uint8_t body[96];
    if (n_args > sizeof body - 15)
        return -2;
    for (int c; (c = take()) >= 0;)
        text_put((uint8_t)c);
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

    uint32_t deadline = deadline_ms(wait_ms);
    for (;;) {                                  /* frames until ours */
        int c;
        do {
            c = rx(deadline);
            if (c < 0)
                return -1;
            if (c != START)
                text_put((uint8_t)c);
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
        if (get32(body + 1) != seq || get32(body + 5) != fn)
            continue;               /* a late reply to an earlier command */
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

int boson_command(uint32_t fn, const uint8_t *args, uint32_t n_args,
                  uint8_t *reply, uint32_t reply_max, uint32_t *status)
{
    claim();
    int r = command(fn, args, n_args, reply, reply_max, status, REPLY_MS);
    release();
    return r;
}

int boson_answers(void)
{
    uint8_t b[4];
    claim();
    int r = command(BOSON_GETCAMERASN, 0, 0, b, sizeof b, 0, ASK_MS);
    release();
    return r >= 4;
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

uint32_t boson_frames(void)
{
    return (BOSON_STATUS & BOSON_STATUS_FRAMES_MASK) >> BOSON_STATUS_FRAMES_SHIFT;
}

uint32_t boson_fresh(void)
{
    uint32_t a, b;
    do {                        /* (it crosses a clock: a stable pair) */
        a = BOSON_FRESH;
        b = BOSON_FRESH;
    } while (a != b);
    return a;
}

uint32_t boson_hash(void) { return BOSON_HASH; }

void boson_reset(int on)
{
    BOSON_CTRL = BOSON_CTRL_RESET(on ? 1 : 0);  /* (external sync off: master mode after) */
}

/* A part number: 20 characters, NUL-padded. Returns its length. */
static uint32_t get_part(uint32_t fn, char *out)
{
    uint8_t buf[32];
    int r = boson_command(fn, 0, 0, buf, sizeof buf, 0);
    uint32_t i = 0;
    for (; r > 0 && i < 20 && i < (uint32_t)r && buf[i] >= 0x20 && buf[i] < 0x7F; i++)
        out[i] = (char)buf[i];
    out[i] = 0;
    return i;
}

int boson_setup(struct boson_info *info)
{
    uint8_t buf[32];
    int r = boson_command(BOSON_GETCAMERASN, 0, 0, buf, sizeof buf, 0);
    if (r < 4)
        return -1;
    info->serial = get32(buf);
    uint32_t i = get_part(BOSON_GETCAMERAPN, info->part);
    get_part(BOSON_GETSENSORPN, info->sensor_part);
    r = boson_command(BOSON_GETSENSORSN, 0, 0, buf, sizeof buf, 0);
    info->sensor_serial = r >= 4 ? get32(buf) : 0;
    /* Part numbers 20320... and 20640...: the sensor's width. */
    int big = i >= 5 && info->part[2] == '6' && info->part[3] == '4' && info->part[4] == '0';
    info->width = big ? 640 : 320;
    info->height = big ? 512 : 256;
    EVENT("boson: serial %u, %ux%u", info->serial, info->width, info->height);
    /* The camera port counts frames of another size as short or long, so it is told now, not when
     * the video opens. Sizes change with the pipeline stopped (it may be showing the pattern). */
    uint32_t size = VIDEO_SIZE_WIDTH(info->width) | VIDEO_SIZE_HEIGHT(info->height);
    if (VIDEO_SIZE != size) {
        VIDEO_CTRL = 0;
        VIDEO_SIZE = size;
    }
    splash_print("boson: part number %s", info->part[0] ? info->part : "not given");
    EVENT("boson: sensor serial %u", info->sensor_serial);
    splash_print("boson: sensor part number %s", info->sensor_part[0] ? info->sensor_part : "not given");

    /* Nothing of the camera's is taken as telemetry, nor repeats dropped (by the frame
     * number in it), until the camera says its telemetry is on and at the top. */
    TELEM_CTRL = TELEM_CTRL_ROWS(0);
    BOSON_CTRL = 0;
    int bad = 0;
    bad |= boson_set(DVO_SETDISPLAYMODE, 0);
    bad |= boson_set(TELEMETRY_SETSTATE, 1);   /* a row ahead of each frame (boson_telemetry) */
    bad |= boson_set(TELEMETRY_SETLOCATION, 0); /* ahead, not after: some ship set to bottom */
    bad |= boson_set(DVO_SETANALOGVIDEOSTATE, 0);
    bad |= boson_set(DVO_SETTYPE, DVO_MONO16);
    bad |= boson_run(DVO_APPLYCUSTOMSETTINGS);
    if (bad)
        EVENT_WARN("boson: setting up 16-bit output failed");
    int telem_on = boson_command(TELEMETRY_GETSTATE, 0, 0, buf, sizeof buf, 0) >= 4
                   && get32(buf) == 1
                   && boson_command(TELEMETRY_GETLOCATION, 0, 0, buf, sizeof buf, 0) >= 4
                   && get32(buf) == 0;
    if (telem_on) {
        delay_ms(50);           /* a few frames in the new layout first */
        TELEM_CTRL = TELEM_CTRL_ROWS(1);
    } else {
        EVENT_WARN("boson: no telemetry row");
    }
    info->telemetry = telem_on;
    info->ext_sync = 0;
    return bad ? -2 : 0;
}

int boson_sync(struct boson_info *info)
{
    uint8_t buf[8];
    int telem_on = info->telemetry;
    /* External sync: the camera's core takes a frame at each of the display's frame pulses,
     * so no frame is skipped or shown twice (were its port left at a steady 60 Hz, the
     * gateware would drop the repeats). In master mode the camera drives the line: take
     * it out of master mode first, then drive the pulses, then make it a slave (it falls
     * back without pulses present). */
    int r = boson_command(BOSON_GETEXTSYNCMODE, 0, 0, buf, sizeof buf, 0);
    uint32_t was = r >= 4 ? get32(buf) : 0xFFFFFFFFu;
    BOSON_CTRL = BOSON_CTRL_DROP_REPEATS(telem_on);
    if (was == 1 && boson_set(BOSON_SETEXTSYNCMODE, 0) != 0) {
        EVENT_WARN("boson: can't leave master sync mode");
    } else {
        BOSON_CTRL = BOSON_CTRL_EXT_SYNC(1) | BOSON_CTRL_DROP_REPEATS(telem_on);
        delay_ms(100);
        if (boson_set(BOSON_SETEXTSYNCMODE, 2) == 0) {
            /* One-shot output: a frame from the port at each pulse, rather than a steady
             * 60 Hz that repeats or drops frames to fill (FLIR's external sync app note). */
            if (boson_set(DVO_SETDISPLAYMODE, 1) != 0 || boson_run(DVO_APPLYCUSTOMSETTINGS) != 0)
                EVENT_WARN("boson: one-shot output refused");
            info->ext_sync = 1;
            EVENT("boson: external sync (was mode %d)", (int)was);
        } else {
            BOSON_CTRL = BOSON_CTRL_DROP_REPEATS(telem_on);
            EVENT_WARN("boson: no external sync (mode %d)", (int)was);
        }
    }
    return info->ext_sync ? 0 : -1;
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
