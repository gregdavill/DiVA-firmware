#include "splash.h"
#include "app.h"
#include "command.h"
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
#define LINE_H  19
#define TIME_W  80
#define MAX_LINES 20            /* what fits at 800x600; then the first ones scroll off */

struct line {
    uint32_t at;                /* 10 ms ticks */
    int warn;
    char text[68];              /* what fits in the log's panel */
};
static struct line lines[MAX_LINES];
static uint32_t n_lines;        /* ever */
static int showing, ending, cursor;
static uint32_t end_at, blink_at;

static void add(int warn, const char *fmt, va_list ap)
{
    struct line *l = &lines[n_lines++ % MAX_LINES];
    l->at = ticks;
    l->warn = warn;
    splash_format(l->text, sizeof l->text, fmt, ap);
    if (showing)
        view_redraw();          /* now: the start-up does not come back to the main loop */
    else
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

void splash_start(void)
{
    showing = 1;
    ending = 0;
    view_redraw();
}

void splash_end(uint32_t ms)
{
    end_at = deadline_ms(ms);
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
    if (ticks - blink_at < 50)
        return 0;
    blink_at = ticks;
    cursor = !cursor;
    return 1;
}

void splash_wait(uint32_t ms)
{
    uint32_t t = deadline_ms(ms);
    while (!time_after(t)) {
        command_poll();         /* (the host can ask, but not change anything yet) */
        if (splash_poll())
            view_redraw();
    }
}

/* The lines at x, y; returns where the next would be. */
static int draw_lines(int x, int y)
{
    for (uint32_t i = n_lines > MAX_LINES ? n_lines - MAX_LINES : 0; i < n_lines; i++) {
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
        gfx_mono(x + TIME_W + 12, y, l->text, l->warn ? R_WARN : R_TEXT);
        y += LINE_H;
    }
    return y;
}

void splash_draw_log(void)
{
    int n = n_lines < MAX_LINES ? (int)n_lines : MAX_LINES;
    gfx_panel(16, 16, LOG_W, n * LINE_H + 20, 8);
    draw_lines(16 + 8, 16 + 10);
}

void splash_draw(void)
{
    gfx_panel(0, 0, gfx_w, gfx_h, 0);
    for (int i = 0; i < N_BANNER; i++)
        gfx_mono(X, Y + i * ART_H, BANNER[i], R_ACCENT);
    int y = Y + N_BANNER * ART_H + 8;
    gfx_mono(X, y, "Digital Video Interface for Boson", R_DIM);
    y += LINE_H + 8;
    y = draw_lines(X, y);
    if (cursor)
        gfx_mono(X + TIME_W + 12, y, "_", R_TEXT);
}
