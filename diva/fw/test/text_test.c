/* The board's UUID out of the flash's record, and the boot screen's formatter. */
#include <stdio.h>
#include <string.h>
#include "board.h"
#include "splash.h"

static int bad;
#define CHECK(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); bad = 1; } } while (0)

static const char *uuid(const char *s, uint32_t n)
{
    static char out[BOARD_ID_MAX + 1];
    out[0] = 0;
    return board_uuid((const uint8_t *)s, n, out) ? "none" : out;
}
#define U(s) uuid(s, sizeof(s) - 1)

static const char *fmt(uint32_t size, const char *f, ...)
{
    static char out[80];
    memset(out, 'Z', sizeof out);
    va_list ap;
    va_start(ap, f);
    splash_format(out, size, f, ap);
    va_end(ap);
    CHECK(strlen(out) < size && out[strlen(out) + 1] == 'Z');
    return out;
}

int main(void)
{
    const char *id = "0195f0e2-7c1a-7b3e-8f00-0123456789ab";
    CHECK(!strcmp(U("{\"boardmeta\": {\"name\": \"DiVA\", \"uuid\": \"0195f0e2-7c1a-7b3e-8f00-0123456789ab\"}}\xff\xff"), id));
    CHECK(!strcmp(U("{\"uuid\":\"0195f0e2-7c1a-7b3e-8f00-0123456789ab\"}"), id));
    CHECK(!strcmp(U("{\"name\": \"uuid\", \"uuid\" : \"abc\"}"), "abc"));     /* a value, not the key */
    CHECK(!strcmp(U("{\"uuid\": \"abc"), "none"));                            /* cut short */
    CHECK(!strcmp(U("{\"uuid\": \"\"}"), "none"));
    CHECK(!strcmp(U("{\"uuid\": \"0195f0e2-7c1a-7b3e-8f00-0123456789abc\"}"), "none"));  /* too long */
    CHECK(!strcmp(U("{\"uuid\": 12}"), "none"));
    CHECK(!strcmp(U("\"uuid\""), "none") && !strcmp(U("\"uuid\":"), "none") && !strcmp(U(""), "none"));
    char blank[256];
    memset(blank, 0xFF, sizeof blank);
    CHECK(!strcmp(uuid(blank, sizeof blank), "none"));

    CHECK(!strcmp(fmt(80, "%u of %u, %08x %x %s 100%%", 0u, 4294967295u, 0x572dcu, 0xabcu, "ok"),
                  "0 of 4294967295, 000572dc abc ok 100%"));
    CHECK(!strcmp(fmt(80, "%d %d", (uint32_t)-1, 7u), "-1 7"));
    CHECK(!strcmp(fmt(8, "a long line %u", 5u), "a long "));
    CHECK(!strcmp(fmt(4, "%u", 123456u), "123"));
    CHECK(!strcmp(fmt(80, "end %"), "end "));
    printf("text: %s\n", bad ? "FAILED" : "ok");
    return bad;
}
