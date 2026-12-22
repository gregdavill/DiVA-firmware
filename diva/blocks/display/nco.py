"""A numerically controlled oscillator: a square wave at `inc` / 2**32 of its clock, for a PLL's
reference. Its edges fall on either edge of the clock, so they are up to half a period late, in a
pattern that depends on the fraction: the PLL following it filters some of that."""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out


__all__ = ["NCO"]


class NCO(wiring.Component):
    inc: In(32)
    out: Out(1)

    def elaborate(self, platform):
        m = Module()
        m.domains.half = cd_half = ClockDomain("half", clk_edge="neg", reset_less=True, local=True)
        m.d.comb += cd_half.clk.eq(ClockSignal("sync"))

        # The output's level in each half of the cycle.
        acc = Signal(32)
        mid = Signal(32)
        inc = Signal(32)
        first = Signal()
        m.d.sync += [inc.eq(self.inc), acc.eq(acc + inc),
                     first.eq(acc[31]), mid.eq(acc + (inc >> 1))]

        # Two registers, one for each clock edge, whose XOR is the output: only one changes at a
        # time, so the gate does not glitch.
        a, b, b_half = Signal(), Signal(), Signal()
        a_next = first ^ b
        m.d.sync += [a.eq(a_next), b.eq(mid[31] ^ a_next)]
        m.d.half += b_half.eq(b)
        m.d.comb += self.out.eq(a ^ b_half)
        return m
