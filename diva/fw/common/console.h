/* Logging with the format strings left out of the device.
 *
 *   LOG("hyperram: clk %u slip %u window %u\n", taps, slip, window);
 *
 * Each LOG's format string goes into the `.logstr` section, which the linker scripts keep in
 * the ELF but not in the image (INFO): the device never holds it. At run time only a record
 * goes into the console ring in the boot RAM: a header word, 0xA in [31:28], the argument count
 * in [27:24], the image in [23:20] (LOG_IMAGE: 0 the boot program, 1 the application) and the
 * string's offset in its `.logstr` in [19:0], then the arguments, a word each. The host
 * (`python -m diva.sw.console`) reads the ring over USB and formats each record with the
 * strings from the ELFs; a `%s` argument is an address it looks up in the ELF's loaded
 * sections (a constant string, in flash or the boot RAM, not one built at run time).
 * Arguments are 32 bits at most, up to 8 of them. */
#pragma once
#include <stdint.h>

#define CONSOLE_ADDR  0x00001F00u
#define CONSOLE_MAGIC 0x4C4F4731u   /* "LOG1" */
#define CONSOLE_WORDS 62u

struct console {
    uint32_t magic;
    volatile uint32_t head;        /* words written, ever: the ring holds buf[n % CONSOLE_WORDS] */
    uint32_t buf[CONSOLE_WORDS];
};

#define CONSOLE ((struct console *)CONSOLE_ADDR)

void console_init(void);
void log_emit(uint32_t header, ...);

#ifndef LOG_IMAGE
#define LOG_IMAGE 0
#endif

#define LOG_NARG_(_x, _1, _2, _3, _4, _5, _6, _7, _8, n, ...) n
#define LOG_NARG(...) LOG_NARG_(_, ##__VA_ARGS__, 8, 7, 6, 5, 4, 3, 2, 1, 0)

#define LOG(fmt, ...) do {                                                              \
        static const char log_fmt_[] __attribute__((section(".logstr"), used)) = fmt;   \
        log_emit(0xA0000000u | (uint32_t)LOG_NARG(__VA_ARGS__) << 24                    \
                 | (uint32_t)(LOG_IMAGE) << 20 | (uint32_t)(uintptr_t)log_fmt_,         \
                 ##__VA_ARGS__);                                                        \
    } while (0)
