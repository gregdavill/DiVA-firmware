"""10:4 gearbox from TMDS symbols to ODDRX2F inputs, in a single clock domain.

With DDRX2 output, SCLK = ECLK / 2 = 2.5 x pixel clock, so two 10-bit symbols (20 bits) go out
over exactly five SCLK cycles of four bits each. When the pixel pipeline runs in the SCLK domain
with a 2-of-5 strobe, the gearbox needs no clock domain crossing: it collects symbol pairs and
loads them into a 20-bit shift register that shifts by four each cycle.
"""

from amaranth import *
from amaranth.lib import data, wiring
from amaranth.lib.wiring import In, Out


__all__ = ["Gearbox10to4"]


class Gearbox10to4(wiring.Component):
    """``valid`` must strobe exactly twice in every five cycles (e.g. cycles 0 and 2 mod 5).

    All lanes share ``valid``, so they stay symbol-aligned with each other. ``out[n]`` bit 0 is
    transmitted first. Latency from the second symbol of a pair to its first output bits is two
    cycles.
    """
    def __init__(self, lanes):
        self.lanes = lanes
        super().__init__({
            "valid": In(1),
            "i":     In(data.ArrayLayout(10, lanes)),
            "out":   Out(data.ArrayLayout(4, lanes)),
        })

    def elaborate(self, platform):
        m = Module()

        second = Signal()  # next symbol is the second of a pair
        load = Signal()
        with m.If(self.valid):
            m.d.sync += second.eq(~second)
        m.d.sync += load.eq(self.valid & second)

        for n in range(self.lanes):
            first_sym = Signal(10, name=f"first{n}")
            second_sym = Signal(10, name=f"second{n}")
            shreg = Signal(20, name=f"shreg{n}")
            with m.If(self.valid & ~second):
                m.d.sync += first_sym.eq(self.i[n])
            with m.If(self.valid & second):
                m.d.sync += second_sym.eq(self.i[n])
            # The next pair's first symbol arrives at least two cycles after `second_sym`, i.e.
            # after the load, so first_sym is never overwritten before it is used.
            m.d.sync += shreg.eq(Mux(load, Cat(first_sym, second_sym), shreg >> 4))
            m.d.comb += self.out[n].eq(shreg[:4])
        return m
