#include "splash.h"
#include "app.h"
#include "diva.h"
#include "gfx.h"
#include "timing.h"
#include "view.h"

/* The LiteX firmware's banner. */
static const char *const BANNER[] = {
    " ______    ___   __   __   _______ ",
    "|      |  |___| |  | |  | |   _   |",
    "|  _    |  ___  |  |_|  | |  |_|  |",
    "| | |   | |   | |       | |       |",
    "| |_|   | |   | |       | |       |",
    "|       | |   |  |     |  |   _   |",
    "|______|  |___|   |___|   |__| |__|",
};
#define N_BANNER ((int)(sizeof BANNER / sizeof *BANNER))
#define X       32
#define Y       20
#define ART_H   16
#define LINE_H  20
#define TIME_W  90
#define LOG_CHARS 65            /* of a line, in the log's panel */
#define MAX_LINES 256           /* kept; the last of them are shown, as many as fit */

enum { LINE_US, LINE_WARN, LINE_CAMERA };
static const uint8_t RAMP[] = { R_TEXT, R_WARN, R_DIM };
struct line {
    uint32_t at;                /* 10 ms ticks */
    int kind;                   /* LINE_ */
    char text[68];              /* LOG_CHARS of it used */
};
static struct line lines[MAX_LINES];
static uint32_t n_lines;        /* ever */
static int showing, ending, cursor;
static uint32_t end_at, blink_at, left;  /* `left`: the seconds the countdown shows */

static void add(int kind, const char *fmt, va_list ap)
{
    struct line *l = &lines[n_lines++ % MAX_LINES];
    l->at = ticks;
    l->kind = kind;
    splash_format(l->text, LOG_CHARS + 1, fmt, ap);
    view_invalidate();
}

void splash_print(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    add(0, fmt, ap);
    va_end(ap);
}

void splash_warn(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    add(1, fmt, ap);
    va_end(ap);
}

static void print(int kind, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    add(kind, fmt, ap);
    va_end(ap);
}

void splash_text(const char *s) { print(LINE_CAMERA, "| %s", s); }

void splash_start(void)
{
    showing = 1;
    ending = 0;
    view_redraw();
}

void splash_end(uint32_t s)
{
    end_at = deadline_ms(s * 1000u);
    left = s;
    ending = 1;
}

int splash_showing(void) { return showing; }

int splash_poll(void)
{
    if (!showing)
        return 0;
    if (ending && time_after(end_at)) {
        showing = 0;
        return 1;
    }
    if (ending) {
        uint32_t s = (end_at - TIMER_UPTIME) / (1000u * CYCLES_MS) + 1;
        if (s >= left)
            return 0;
        left = s;
        return 1;
    }
    if (ticks - blink_at < 50)
        return 0;
    blink_at = ticks;
    cursor = !cursor;
    return 1;
}

/* How many lines fit below y, `below` left under them. */
static uint32_t rows_from(int y, int below)
{
    int n = (gfx_h - y - below) / LINE_H;
    return n < 1 ? 1 : n > MAX_LINES ? MAX_LINES : (uint32_t)n;
}

/* The last `rows` lines at x, y; returns where the next would be. */
static int draw_lines(int x, int y, uint32_t rows)
{
    for (uint32_t i = n_lines > rows ? n_lines - rows : 0; i < n_lines; i++) {
        const struct line *l = &lines[i % MAX_LINES];
        /* The time as Linux's log has it: seconds since the application started. */
        char t[16] = "[", *p = t + 1, num[12];
        gfx_fmt_num(num, l->at / 100);
        for (int k = 0; num[k]; k++)
            *p++ = num[k];
        *p++ = '.';
        *p++ = (char)('0' + l->at / 10 % 10);
        *p++ = (char)('0' + l->at % 10);
        *p++ = ']';
        *p = 0;
        gfx_mono(x + TIME_W - gfx_mono_width(t), y, t, R_DIM);
        gfx_mono(x + TIME_W + 12, y, l->text, RAMP[l->kind]);
        y += LINE_H;
    }
    return y;
}

void splash_draw_log(void)
{
    uint32_t rows = rows_from(16 + 10, 16 + 10);
    int n = (int)(n_lines < rows ? n_lines : rows);
    gfx_panel(16, 16, LOG_W, n * LINE_H + 20, 8);
    draw_lines(16 + 8, 16 + 10, rows);
}

void splash_draw(void)
{
    gfx_panel(0, 0, gfx_w, gfx_h, 0);
    for (int i = 0; i < N_BANNER; i++)
        gfx_mono(X, Y + i * ART_H, BANNER[i], R_ACCENT);
    int y = Y + N_BANNER * ART_H + 8;
    gfx_mono(X, y, "Digital Video Interface for Boson", R_DIM);
    y += LINE_H + 8;
    y = draw_lines(X, y, rows_from(y, LINE_H + 8));     /* (the cursor under them) */
    if (ending)
        gfx_mono(X + TIME_W + 12, y, left >= 3 ? "Closing log 3" : left == 2 ? "Closing log 3..2"
                                               : "Closing log 3..2..1", R_ACCENT);
    else if (cursor)
        gfx_mono(X + TIME_W + 12, y, "_", R_TEXT);
}
