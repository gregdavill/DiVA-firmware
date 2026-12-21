/* A console in the boot RAM that the host reads over USB (`python -m diva.sw.console`):
 * `head` counts every byte written; the text is `buf[n % sizeof buf]`. */
#pragma once
#include <stdint.h>

#define CONSOLE_ADDR  0x00001F00u
#define CONSOLE_MAGIC 0x434F4E53u   /* "CONS" */

struct console {
    uint32_t magic;
    volatile uint32_t head;
    char buf[248];
};

#define CONSOLE ((struct console *)CONSOLE_ADDR)

void console_init(void);
void putch(char c);
void puts_(const char *s);
void puthex(uint32_t v);
void putdec(uint32_t v);
