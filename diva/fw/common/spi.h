/* The SPI flash's pins, by the bit-bang port. The flash's window reads 0 meanwhile, so whatever
 * uses this runs from the boot RAM. */
#pragma once
#include "diva.h"

/* A byte each way. */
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
