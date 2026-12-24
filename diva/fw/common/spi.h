/* The SPI flash by its registers, a byte at a time (rdl/blocks/spiflash.rdl). While a command is
 * open (a byte without SPI_STOP) the flash's window does not answer, so whatever sends one of
 * more than a byte runs from the boot RAM. */
#pragma once
#include "diva.h"

#define SPI_START SPI_TX_START(1)       /* the first byte of a command */
#define SPI_STOP  SPI_TX_STOP(1)        /* its last */

/* A byte each way. */
static inline __attribute__((always_inline)) uint32_t spi(uint32_t tx)
{
    uint32_t rx;
    SPI_TX = tx;
    while ((rx = SPI_RX) & SPI_RX_BUSY_MASK) {}
    return rx & SPI_RX_DATA_MASK;
}
