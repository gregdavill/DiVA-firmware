/* Anti-aliased fonts (font.c, mono.c: from tools/make_font.py). */
#pragma once
#include <stdint.h>

#define SYM_LEFT   "\x01"
#define SYM_RIGHT  "\x02"
#define SYM_UP     "\x03"
#define SYM_DOWN   "\x04"
#define SYM_BULLET "\x05"
#define SYM_DEGREE "\x06"
#define SYM_CHECK  "\x07"

struct glyph {
    uint8_t advance;      /* pixels to the next glyph */
    uint8_t w, h;         /* the ink box */
    int8_t x;             /* its left, from the pen */
    uint8_t y;            /* its top, from the line's top */
    uint16_t offset;      /* into data: h rows of (w + 1) / 2 bytes, 4-bit coverage, left low */
};

struct font {
    uint8_t line;         /* the line's height */
    uint8_t baseline;     /* from its top */
    struct glyph glyphs[128];
    uint8_t data[];
};

extern const struct font FONT;    /* Noto Sans: text */
extern const struct font MONO;    /* Noto Sans Mono: numbers, identifiers, the log */
