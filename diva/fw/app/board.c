#include "clic.h"
#include "board.h"
#include "diva.h"
#include "spi.h"

char board_id[BOARD_ID_MAX + 1] = "unknown";
int board_has_uuid;

#define FAST __attribute__((section(".fast"), noinline))
#define READ_SECURITY 0x48u

/* `n` bytes of security register `reg`. In the boot RAM, with interrupts off (their handlers are
 * in the flash), as the flash does not answer meanwhile. */
static FAST void security_read(uint32_t reg, volatile uint8_t *b, uint32_t n)
{
    uint32_t mstatus = irq_off();
    spi(READ_SECURITY | SPI_START);
    spi(0);
    spi(reg);
    spi(0);
    spi(0);                                 /* a dummy byte */
    for (uint32_t i = 0; i < n; i++)
        b[i] = (uint8_t)spi(i + 1 < n ? 0 : SPI_STOP);
    irq_restore(mstatus);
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
