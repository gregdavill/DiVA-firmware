#include "board.h"
#include "diva.h"

char board_id[BOARD_ID_MAX + 1] = "unknown";
int board_has_uuid;

#define FAST __attribute__((section(".fast"), noinline))
#define READ_SECURITY 0x48u

/* A byte each way on the flash's pins. */
static inline __attribute__((always_inline)) uint32_t spi(uint32_t out)
{
    uint32_t in = 0;
    for (int i = 7; i >= 0; i--) {
        uint32_t v = SPI_OUT_ENABLE(1) | SPI_OUT_CS(1) | SPI_OUT_MOSI(out >> i & 1);
        SPI_OUT = v;
        SPI_OUT = v | SPI_OUT_CLK(1);
        in = in << 1 | (SPI_IN & 1u);
    }
    return in;
}

/* `n` bytes of security register `reg`. The code runs from the same flash, so this is in the
 * boot RAM, with interrupts off, and touches nothing in the flash (its reads would give 0). */
static FAST void security_read(uint32_t reg, volatile uint8_t *b, uint32_t n)
{
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus));
    /* An instruction line may still be on its way from the flash: let it land. */
    uint32_t t = TIMER_UPTIME;
    while (TIMER_UPTIME - t < 6000) {}
    SPI_OUT = SPI_OUT_ENABLE(1);
    SPI_OUT = SPI_OUT_ENABLE(1) | SPI_OUT_CS(1);
    spi(READ_SECURITY);
    spi(0);
    spi(reg);
    spi(0);
    spi(0);                                 /* a dummy byte */
    for (uint32_t i = 0; i < n; i++)
        b[i] = (uint8_t)spi(0);
    SPI_OUT = SPI_OUT_ENABLE(1);
    SPI_OUT = 0;
    (void)SPI_OUT;                          /* written, before anything is fetched from it */
    __asm__ volatile ("fence.i");
    __asm__ volatile ("csrs mstatus, %0" :: "r"(mstatus & 8u));
}

void board_read(void)
{
    static uint8_t b[256];
    security_read(1, b, sizeof b);
    if (board_uuid(b, sizeof b, board_id) == 0) {
        board_has_uuid = 1;
        return;
    }
    security_read(0, b, 13);
    int blank = 1;
    for (int i = 0; i < 13; i++)
        blank &= b[i] == 0xFF || b[i] == 0;
    if (blank)
        return;
    char *p = board_id;
    for (const char *s = "flash-"; *s; s++)
        *p++ = *s;
    for (int i = 0; i < 13; i++) {
        *p++ = "0123456789abcdef"[b[i] >> 4];
        *p++ = "0123456789abcdef"[b[i] & 15];
    }
    *p = 0;
}

const char *board_short(void)
{
    uint32_t n = 0;
    while (board_id[n])
        n++;
    return board_id + (n > 12 ? n - 12 : 0);
}
