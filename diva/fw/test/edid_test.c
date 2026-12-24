/* Reads EDIDs from stdin, each a 16-bit length (low byte first) and its bytes; prints a line for
 * each: valid, listed modes, preferred, Auto's choice of all and of the 720p modes, name. */
#define _DEFAULT_SOURCE
#define _DARWIN_C_SOURCE
#include <stdio.h>
#include <sys/mman.h>
#include <unistd.h>
#include "edid.h"

int main(void)
{
    /* Each EDID ends where an unreadable page starts, so reading past it is a crash. */
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    uint8_t *m = mmap(0, 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (m == MAP_FAILED || mprotect(m + page, page, PROT_NONE))
        return 1;
    struct edid some = { .valid = 1, .listed = 1 << MODE_720P60 | 1 << MODE_720P24 }, none = some;
    none.valid = 0;                     /* a mode set is kept if the display does not say */
    if (!edid_takes(&some, MODE_720P24) || edid_takes(&some, MODE_800X600) || !edid_takes(&none, MODE_800X600))
        return 1;
    int lo, hi;
    while ((lo = getchar()) != EOF && (hi = getchar()) != EOF) {
        uint32_t n = (uint32_t)(lo | hi << 8);
        uint8_t *b = m + page - n;
        if (n > page || fread(b, 1, n, stdin) != n)
            return 1;
        struct edid e;
        edid_parse(b, n, &e);
        printf("%d %d %d %d %d %s\n", e.valid, e.listed, e.preferred, edid_choose(&e, 0xFF),
               edid_choose(&e, 0x1F), e.name);
    }
    return 0;
}
