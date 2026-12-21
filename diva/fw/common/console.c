#include "console.h"

void console_init(void)
{
    if (CONSOLE->magic != CONSOLE_MAGIC) {
        CONSOLE->head = 0;
        CONSOLE->magic = CONSOLE_MAGIC;
    }
}

void putch(char c)
{
    uint32_t h = CONSOLE->head;
    CONSOLE->buf[h % sizeof CONSOLE->buf] = c;
    CONSOLE->head = h + 1;
}

void puts_(const char *s)
{
    while (*s)
        putch(*s++);
}

void puthex(uint32_t v)
{
    putch('0');
    putch('x');
    for (int i = 28; i >= 0; i -= 4)
        putch("0123456789abcdef"[(v >> i) & 15]);
}

void putdec(uint32_t v)
{
    char tmp[11];
    int n = 0;
    do {
        tmp[n++] = '0' + v % 10;
        v /= 10;
    } while (v);
    while (n)
        putch(tmp[--n]);
}
