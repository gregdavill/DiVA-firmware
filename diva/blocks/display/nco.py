"""A numerically controlled oscillator: a square wave at `inc` / 2**32 of its clock, for a PLL's
reference. Its edges fall on the clock's, so they jitter by up to a clock period: the PLL
following it filters some of that."""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out


__all__ = ["NCO"]


class NCO(wiring.Component):
    inc: In(32)
    out: Out(1)

    def elaborate(self, platform):
        m = Module()
        acc = Signal(32)
        inc = Signal(32)
        m.d.sync += [inc.eq(self.inc), acc.eq(acc + inc), self.out.eq(acc[31])]
        return m
