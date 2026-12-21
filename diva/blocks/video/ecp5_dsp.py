"""A pipelined signed multiplier on an ECP5 MULT18X18D, with its own input and output
registers (yosys maps `*` to the DSP without them, and the DSP's logic alone takes ~3 ns:
too slow combinationally at 185 MHz). In simulation, two registers around a `*`.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

__all__ = ["Multiplier"]


class Multiplier(wiring.Component):
    LATENCY = 2

    def __init__(self, a_width=18, b_width=18):
        assert a_width <= 18 and b_width <= 18
        self._aw, self._bw = a_width, b_width
        super().__init__({
            "a": In(signed(a_width)),
            "b": In(signed(b_width)),
            "p": Out(signed(a_width + b_width)),   # a·b, LATENCY cycles later
        })

    def elaborate(self, platform):
        m = Module()
        if platform is None:
            a, b = Signal.like(self.a), Signal.like(self.b)
            m.d.sync += [a.eq(self.a), b.eq(self.b), self.p.eq(a * b)]
            return m

        a = self.a.as_signed()
        b = self.b.as_signed()
        a18 = Cat(a, a[-1].replicate(18 - self._aw))
        b18 = Cat(b, b[-1].replicate(18 - self._bw))
        p = Signal(36)
        ports = {
            "p_REG_INPUTA_CLK": "CLK0", "p_REG_INPUTB_CLK": "CLK0",
            "p_REG_OUTPUT_CLK": "CLK0", "p_REG_PIPELINE_CLK": "NONE",
            "p_GSR": "DISABLED", "p_RESETMODE": "SYNC",
            "i_CLK0": ClockSignal(), "i_CE0": 1, "i_RST0": 0,
            "i_SIGNEDA": 1, "i_SIGNEDB": 1, "i_SOURCEA": 0, "i_SOURCEB": 0,
        }
        for n in range(1, 4):
            ports.update({f"i_CLK{n}": 0, f"i_CE{n}": 0, f"i_RST{n}": 0})
        for n in range(18):
            ports[f"i_A{n}"] = a18[n]
            ports[f"i_B{n}"] = b18[n]
            ports[f"i_C{n}"] = 0
        for n in range(36):
            ports[f"o_P{n}"] = p[n]
        m.submodules.mult = Instance("MULT18X18D", **ports)
        m.d.comb += self.p.eq(p[:len(self.p)])
        return m
