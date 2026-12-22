#include "splash.h"

void splash_format(char *out, uint32_t size, const char *fmt, va_list ap)
{
    uint32_t n = 0;
#define PUT(c) do { char c_ = (c); if (n + 1 < size) out[n++] = c_; } while (0)
    for (; *fmt; fmt++) {
        if (*fmt != '%') {
            PUT(*fmt);
            continue;
        }
        uint32_t width = 0;
        while (*++fmt >= '0' && *fmt <= '9')
            width = width * 10 + (uint32_t)(*fmt - '0');
        if (!*fmt)
            break;
        if (*fmt == 's') {
            for (const char *s = va_arg(ap, const char *); *s; s++)
                PUT(*s);
        } else if (*fmt == 'u' || *fmt == 'x' || *fmt == 'd') {
            uint32_t v = va_arg(ap, uint32_t), base = *fmt == 'x' ? 16 : 10, k = 0;
            char t[10];
            if (*fmt == 'd' && v >> 31) {
                PUT('-');
                v = -v;
            }
            do {
                t[k++] = "0123456789abcdef"[v % base];
                v /= base;
            } while (v);
            for (; width > k; width--)
                PUT('0');
            while (k)
                PUT(t[--k]);
        } else {
            PUT(*fmt);
        }
    }
    out[n] = 0;
}
