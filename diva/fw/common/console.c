#include <stdarg.h>
#include "console.h"

void console_init(void)
{
    if (CONSOLE->magic != CONSOLE_MAGIC) {
        CONSOLE->head = 0;
        CONSOLE->magic = CONSOLE_MAGIC;
    }
}

/* A record into the ring, with interrupts off so that one from an interrupt handler does not
 * land inside another. */
void log_emit(uint32_t header, ...)
{
    uint32_t n = (header >> 24) & 15u;
    va_list ap;
    va_start(ap, header);
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus));
    uint32_t h = CONSOLE->head;
    CONSOLE->buf[h++ % CONSOLE_WORDS] = header;
    while (n--)
        CONSOLE->buf[h++ % CONSOLE_WORDS] = va_arg(ap, uint32_t);
    CONSOLE->head = h;
    __asm__ volatile ("csrs mstatus, %0" :: "r"(mstatus & 8u));
    va_end(ap);
}
