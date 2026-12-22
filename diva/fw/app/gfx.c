#include "gfx.h"
#include "console.h"
#include "diva.h"
#include "font.h"
#include "timing.h"

#define MAX_PANELS 8
#define MAX_R 12
#define MAX_DESC 3072        /* the debug panel with the menu is ~550, a full log ~2600 at most */

/* The blitter's descriptor (blocks/video/blitter.py): byte offsets in the HyperRAM. */
struct blit { uint32_t next, ctrl, dst, src, size, strides, value, unused; };
#define OP_FILL     0u
#define OP_EXPAND4  1u
#define OP_COPY8    2u
#define OPAQUE      (1u << 4)
#define LAST        (1u << 31)

struct rect { int16_t x, y, w, h; };

static struct rect drawn[2][MAX_PANELS];   /* each plane's panels */
static int n_drawn[2];
static struct rect scene[MAX_PANELS];
static int n_scene;
static int back;                           /* the plane being drawn */
static int shown_plane;                    /* the plane last flipped to (when enabled) */

/* Two descriptor lists, one being run while the next is built; the clears of a scene's
 * dropped panels go first, in their own short list ahead of it. */
static struct blit list[2][MAX_DESC];
static struct blit clears[2][MAX_PANELS];
static int n_desc, cur;
static int overflow;

/* Resources for the blitter: the font's coverage and the corners', in 4-bit rows. */
int gfx_w = GFX_MAX_W, gfx_h = GFX_MAX_H;
static int raster_w = GFX_MAX_W, raster_h = GFX_MAX_H;
static int pos_x, pos_y;                   /* gfx_place's */
static uint8_t font_ram[8192];
static uint8_t mono_ram[8192];
static uint8_t corner_ram[4][1024];        /* [orientation]: TL, TR, BL, BR */
static uint16_t corner_off[MAX_R + 1];

/* The flip, done when the chain has finished (from the interrupt). */
static volatile int blit_running;
static volatile uint32_t flip_ctrl;
static volatile int flip_pending;
static volatile uint32_t frame_events, frame_at, flip_event = ~0u;
/* The place goes with the plane: the display takes the plane at a frame's start (the frame
 * interrupt) but the place at once, so it is written there, in the blanking after. */
#define POS_OFF OVERLAY_POS_Y0(4095)        /* below any raster: not drawn */
#define TAKEN_CYCLES 6000u                  /* 100 us: a flip older than this at a frame's start
                                             * was before it, and has been taken */
static uint32_t flip_pos, flip_at;
static volatile int pos_wait;

/* The last scene's times, in CPU cycles: laid out (gfx_begin to gfx_end), and drawn (the
 * blitter's run); with its descriptors. For host tools, by symbol. */
volatile uint32_t gfx_layout_cycles, gfx_blit_cycles, gfx_blits;
static uint32_t t_begin, t_run;

static uint32_t hr(const volatile void *p)       /* a CPU address → HyperRAM offset */
{
    return (uint32_t)p - HYPERRAM_BASE;
}

static uint32_t plane_off(int n)
{
    return OVERLAY_PLANE_BASE - HYPERRAM_BASE + (uint32_t)n * OVERLAY_PLANE_STRIDE;
}

static uint32_t lerp(uint32_t a, uint32_t b, uint32_t t)    /* ARGB, t 0..15 */
{
    uint32_t out = 0;
    for (int s = 0; s < 32; s += 8) {
        uint32_t ca = (a >> s) & 255u, cb = (b >> s) & 255u;
        out |= ((ca * (15u - t) + cb * t + 7u) / 15u) << s;
    }
    return out;
}

static void pal(uint32_t i, uint32_t argb)
{
    OVERLAY_PAL_ADDR = i;
    OVERLAY_PAL_DATA = argb;
}

static void ramp(uint32_t base, uint32_t from, uint32_t to)
{
    OVERLAY_PAL_ADDR = base;
    for (uint32_t t = 0; t < 16; t++)
        OVERLAY_PAL_DATA = lerp(from, to, t);      /* the address moves on by itself */
}

#define PANEL  0xF40C0E12u      /* near-opaque charcoal: the picture barely shows through */
#define BAR    0xFF2563EBu      /* blue */
#define TEXT   0xFFFFFFFFu
#define DIM    0xFFB4BCC8u
#define ACCENT 0xFFFFC04Du
#define GOOD   0xFF4ADE80u
#define WARN   0xFFFF5A5Au

void gfx_picture(uint32_t i, uint32_t rgb) { pal(R_PICTURE + i, 0xFF000000u | rgb); }

static void nib(uint8_t *img, int stride, int x, int y, uint8_t v)
{
    uint8_t *b = &img[y * stride + x / 2];
    *b = (x & 1) ? (uint8_t)((*b & 0x0F) | v << 4) : (uint8_t)((*b & 0xF0) | v);
}

static void corners(void)
{
    /* Coverage of each pixel of a radius-r corner (the circle centred at (r, r) in the
     * top-left r x r square), from 4 x 4 samples; stored for each orientation. */
    uint16_t off = 0;
    for (int r = 1; r <= MAX_R; r++) {
        int stride = (r + 1) / 2;
        corner_off[r] = off;
        for (int dy = 0; dy < r; dy++)
            for (int dx = 0; dx < r; dx++) {
                int in = 0;
                for (int sy = 0; sy < 4; sy++)
                    for (int sx = 0; sx < 4; sx++) {
                        int px = dx * 8 + sx * 2 + 1 - r * 8;   /* x 8 */
                        int py = dy * 8 + sy * 2 + 1 - r * 8;
                        in += px * px + py * py <= r * r * 64;
                    }
                uint8_t c = (uint8_t)(in == 16 ? 15 : in * 15 / 16);
                nib(corner_ram[0] + off, stride, dx, dy, c);
                nib(corner_ram[1] + off, stride, r - 1 - dx, dy, c);
                nib(corner_ram[2] + off, stride, dx, r - 1 - dy, c);
                nib(corner_ram[3] + off, stride, r - 1 - dx, r - 1 - dy, c);
            }
        off = (uint16_t)(off + r * stride);
    }
}

static struct blit *next_desc(void)
{
    if (n_desc == MAX_DESC) {
        overflow = 1;
        return 0;
    }
    struct blit *d = &list[cur][n_desc++];
    d->next = hr(&list[cur][n_desc]);
    return d;
}

static void blit_fill(struct blit *d, int x, int y, int w, int h, uint8_t c)
{
    d->ctrl = OP_FILL;
    d->dst = plane_off(back) + (uint32_t)(y * gfx_w + x);
    d->src = 0;
    d->size = (uint32_t)w | (uint32_t)h << 16;
    d->strides = gfx_w;
    d->value = c;
}

static int clip(int *x, int *y, int *w, int *h)
{
    if (*x < 0) { *w += *x; *x = 0; }
    if (*y < 0) { *h += *y; *y = 0; }
    if (*x + *w > gfx_w) *w = gfx_w - *x;
    if (*y + *h > gfx_h) *h = gfx_h - *y;
    return *w > 0 && *h > 0;
}

void gfx_fill(int x, int y, int w, int h, uint8_t c)
{
    if (!clip(&x, &y, &w, &h))
        return;
    struct blit *d = next_desc();
    if (d)
        blit_fill(d, x, y, w, h, c);
}

/* A 4-bit image at `src` (rows `stride` bytes) drawn at x, y as `base + n`. */
static void expand(int x, int y, int w, int h, uint32_t src, int stride, uint8_t base,
                   uint32_t flags)
{
    if (x < 0 || y < 0 || x + w > gfx_w || y + h > gfx_h || w <= 0 || h <= 0)
        return;                                  /* (text and corners are not clipped) */
    struct blit *d = next_desc();
    if (!d)
        return;
    d->ctrl = OP_EXPAND4 | flags;
    d->dst = plane_off(back) + (uint32_t)(y * gfx_w + x);
    d->src = src;
    d->size = (uint32_t)w | (uint32_t)h << 16;
    d->strides = gfx_w | (uint32_t)stride << 16;
    d->value = base;
}

void gfx_box(int x, int y, int w, int h, int r, uint8_t fill, uint8_t edge_ramp)
{
    if (r > MAX_R) r = MAX_R;
    if (r > w / 2) r = w / 2;
    if (r > h / 2) r = h / 2;
    gfx_fill(x + r, y, w - 2 * r, h, fill);              /* the middle, full height */
    gfx_fill(x, y + r, r, h - 2 * r, fill);              /* the sides */
    gfx_fill(x + w - r, y + r, r, h - 2 * r, fill);
    if (r == 0)
        return;
    /* The corners, opaque: coverage 0 the ramp's start (what is under), 15 its end (`fill`). */
    int stride = (r + 1) / 2;
    const int cx[4] = { x, x + w - r, x, x + w - r }, cy[4] = { y, y, y + h - r, y + h - r };
    for (int o = 0; o < 4; o++)
        expand(cx[o], cy[o], r, r, hr(corner_ram[o] + corner_off[r]), stride, edge_ramp, OPAQUE);
}

void gfx_panel(int x, int y, int w, int h, int r)
{
    if (n_scene < MAX_PANELS)
        scene[n_scene++] = (struct rect){ (int16_t)x, (int16_t)y, (int16_t)w, (int16_t)h };
    gfx_box(x, y, w, h, r, C_PANEL, R_PANEL_EDGE);
}

int gfx_free(int x, int y, int w, int h)
{
    int ok = x >= 0 && y >= 0 && x + w <= gfx_w && y + h <= gfx_h;
    for (int i = 0; i < n_scene; i++) {
        const struct rect *p = &scene[i];
        ok &= x + w <= p->x || p->x + p->w <= x || y + h <= p->y || p->y + p->h <= y;
    }
    return ok;
}

static int width(const struct font *f, const char *s)
{
    int w = 0;
    for (; *s; s++)
        w += f->glyphs[(uint8_t)*s & 127].advance;
    return w;
}

/* `ram`: the font's glyph data, copied to the HyperRAM for the blitter. */
static int text(const struct font *f, const uint8_t *ram, int x, int y, const char *s,
                uint8_t ramp_base)
{
    int x0 = x;
    for (; *s; s++) {
        const struct glyph *g = &f->glyphs[(uint8_t)*s & 127];
        if (g->w && g->h)
            expand(x + g->x, y + g->y, g->w, g->h, hr(ram + g->offset), (g->w + 1) / 2,
                   ramp_base, 0);
        x += g->advance;
    }
    return x - x0;
}

int gfx_text_width(const char *s) { return width(&FONT, s); }
int gfx_text(int x, int y, const char *s, uint8_t ramp) { return text(&FONT, font_ram, x, y, s, ramp); }
int gfx_mono_width(const char *s) { return width(&MONO, s); }
int gfx_mono(int x, int y, const char *s, uint8_t ramp) { return text(&MONO, mono_ram, x, y, s, ramp); }

char *gfx_fmt_num(char *buf, uint32_t v)
{
    char tmp[11];
    int n = 0;
    do {
        tmp[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    char *p = buf;
    while (n)
        *p++ = tmp[--n];
    *p = 0;
    return buf;
}

int gfx_num(int x, int y, uint32_t v, uint8_t ramp_base)
{
    char buf[12];
    return gfx_text(x, y, gfx_fmt_num(buf, v), ramp_base);
}

static void load_font(const struct font *f, uint8_t *ram, uint32_t room)
{
    uint32_t n = 0;
    for (int c = 0; c < 128; c++) {
        const struct glyph *g = &f->glyphs[c];
        uint32_t end = g->offset + (uint32_t)g->h * ((g->w + 1u) / 2u);
        if (end > n)
            n = end;
    }
    if (n > room)
        LOG("gfx: font %u bytes, room for %u", n, room);
    for (uint32_t i = 0; i < n && i < room; i++)
        ram[i] = f->data[i];
}

/* Run the list being built (closed here), after `first` clears. */
static void run(int first)
{
    struct blit *head;
    if (first) {
        for (int i = 0; i < first - 1; i++)
            clears[cur][i].next = hr(&clears[cur][i + 1]);
        clears[cur][first - 1].next = hr(&list[cur][0]);
        head = &clears[cur][0];
        if (!n_desc)
            clears[cur][first - 1].ctrl |= LAST;
    } else {
        head = &list[cur][0];
    }
    if (n_desc)
        list[cur][n_desc - 1].ctrl |= LAST;
    __asm__ volatile ("" ::: "memory");           /* the descriptors written first */
    blit_running = 1;
    gfx_blits = (uint32_t)(first + n_desc);
    t_run = UPTIME;
    BLIT_HEAD = BLIT_HEAD_ADDR(hr(head));
    cur ^= 1;
    n_desc = 0;
}

void gfx_init(void)
{
    corners();
    load_font(&FONT, font_ram, sizeof font_ram);
    load_font(&MONO, mono_ram, sizeof mono_ram);
    OVERLAY_CTRL = 0;
    pal(C_CLEAR, 0);
    pal(C_PANEL, PANEL);
    pal(C_BAR, BAR);
    pal(C_RULE, lerp(PANEL, DIM, 5));
    ramp(R_PANEL_EDGE, 0, PANEL);
    ramp(R_TEXT, PANEL, TEXT);
    ramp(R_DIM, PANEL, DIM);
    ramp(R_ACCENT, PANEL, ACCENT);
    ramp(R_BAR_EDGE, PANEL, BAR);
    ramp(R_BAR_TEXT, BAR, TEXT);
    ramp(R_GOOD, PANEL, GOOD);
    ramp(R_WARN, PANEL, WARN);
    OVERLAY_POS = 0;
    IRQ_CLEAR = IRQ_CLEAR_FRAME(1) | IRQ_CLEAR_BLIT(1);
    IRQ_ENABLE = IRQ_ENABLE_FRAME(1) | IRQ_ENABLE_BLIT(1);
    gfx_resize(gfx_w, gfx_h);
}

void gfx_place(int where)
{
    int x = (raster_w - gfx_w) / 2, y = raster_h - gfx_h;
    if (where == GFX_CORNER)
        x = 0;
    if (where == GFX_CORNER || where == GFX_TOP)
        y = 0;
    else if (where == GFX_MIDDLE)
        y /= 2;
    pos_x = x;
    pos_y = y;
}

void gfx_shared(int *left, int *top, int *right, int *bottom)
{
    *left = (raster_w - gfx_w) / 2 - pos_x;
    *top = raster_h - gfx_h - pos_y;
    *right = gfx_w - pos_x;
    *bottom = gfx_h - pos_y;
}

void gfx_resize(int w, int h)
{
    /* The last chain done, and the overlay off while the planes change shape. */
    uint32_t end = deadline_ms(100);
    while ((blit_running || flip_pending) && !time_after(end)) {}
    OVERLAY_CTRL = 0;
    pos_wait = 0;
    raster_w = w;
    raster_h = h;
    gfx_w = w < GFX_MAX_W ? w : GFX_MAX_W;
    gfx_h = h < GFX_MAX_H ? h : GFX_MAX_H;
    OVERLAY_SIZE = OVERLAY_SIZE_WIDTH(gfx_w) | OVERLAY_SIZE_HEIGHT(gfx_h);
    /* Both planes cleared, by the blitter. */
    n_desc = 0;
    for (back = 0; back < 2; back++) {
        gfx_fill(0, 0, gfx_w, gfx_h, C_CLEAR);
        n_drawn[back] = 0;
    }
    run(0);
    end = deadline_ms(100);
    while (blit_running && !time_after(end)) {}
    if (blit_running)
        LOG("gfx: blitter not done: status %x pending %x enable %x", BLIT_STATUS, IRQ_PENDING, IRQ_ENABLE);
    blit_running = 0;
    flip_pending = 0;
    back = 1;
    shown_plane = 0;
}

/* The plane just drawn to the display, from its next frame. */
static void flip(void)
{
    int on = (flip_ctrl & OVERLAY_CTRL_ENABLE_MASK) != 0;
    if (on && !overlay_ctrl_enable_get())
        OVERLAY_POS = POS_OFF;          /* the rest of this frame: nothing has been read for it */
    pos_wait = on;
    flip_at = UPTIME;
    flip_event = frame_events;
    OVERLAY_CTRL = flip_ctrl;
}

void gfx_irq(uint32_t pending)
{
    if (pending & IRQ_PENDING_FRAME_MASK) {
        frame_at = UPTIME;
        frame_events++;
        /* (A flip just before this may or may not have been in time; if not, the next.) */
        if (pos_wait && (UPTIME - flip_at > TAKEN_CYCLES
                         || (OVERLAY_POS != POS_OFF
                             && overlay_shown_buffer_get() == (uint32_t)shown_plane))) {
            OVERLAY_POS = flip_pos;
            pos_wait = 0;
        }
    }
    if (pending & IRQ_PENDING_BLIT_MASK) {
        blit_running = 0;
        gfx_blit_cycles = UPTIME - t_run;
        if (flip_pending) {
            flip();
            flip_pending = 0;
        }
    }
}

void gfx_poll(void)
{
    /* No frame interrupts while the picture is off (the boot screen), but the display takes the
     * overlay's planes all the same: long since, so any moment will do. */
    if (pos_wait && UPTIME - flip_at > 100u * CYCLES_MS) {
        OVERLAY_POS = flip_pos;
        pos_wait = 0;
    }
}

uint32_t gfx_frames(void) { return frame_events; }

uint32_t gfx_frame_time(uint32_t *at)
{
    uint32_t n;
    do {
        n = frame_events;
        *at = frame_at;
    } while (n != frame_events);
    return n;
}

/* The plane to draw is free once the last chain has run, its flip written, and the
 * display has taken the plane flipped to (if shown; if not, a frame start since). */
int gfx_ready(void)
{
    if (blit_running || flip_pending)
        return 0;
    return overlay_ctrl_enable_get() ? overlay_shown_buffer_get() == (uint32_t)shown_plane
                                     : frame_events != flip_event;
}

void gfx_begin(void)
{
    uint32_t end = deadline_ms(60);
    gfx_poll();
    while (!gfx_ready() && !time_after(end)) {}
    n_scene = 0;
    overflow = 0;
    t_begin = UPTIME;
}

static int same(const struct rect *a, const struct rect *b)
{
    return a->x == b->x && a->y == b->y && a->w == b->w && a->h == b->h;
}

void gfx_end(void)
{
    /* The panels the plane had and this scene has not, cleared first. */
    int first = 0;
    for (int i = 0; i < n_drawn[back]; i++) {
        int kept = 0;
        for (int j = 0; j < n_scene; j++)
            kept |= same(&drawn[back][i], &scene[j]);
        if (!kept) {
            int x = drawn[back][i].x, y = drawn[back][i].y;
            int w = drawn[back][i].w, h = drawn[back][i].h;
            if (clip(&x, &y, &w, &h))
                blit_fill(&clears[cur][first++], x, y, w, h, C_CLEAR);
        }
    }
    for (int j = 0; j < n_scene; j++)
        drawn[back][j] = scene[j];
    n_drawn[back] = n_scene;
    if (overflow)
        LOG("gfx: more than %u blits in a scene", (uint32_t)MAX_DESC);
    /* Show it when drawn (nothing at all: the overlay off, its memory bandwidth saved). */
    int shown = n_scene != 0;
    gfx_layout_cycles = UPTIME - t_begin;
    flip_ctrl = OVERLAY_CTRL_ENABLE(shown) | OVERLAY_CTRL_BUFFER(back);
    flip_pos = OVERLAY_POS_X0(pos_x) | OVERLAY_POS_Y0(pos_y);
    if (shown)
        shown_plane = back;
    if (first || n_desc) {
        flip_pending = 1;
        run(first);
    } else {
        flip();
    }
    back ^= 1;
}
