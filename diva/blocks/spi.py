"""The SPI controller's serialiser: clocks and data, for whoever is to use the pins.

It takes phases, a stream of them: `clocks` clocks (1 to 32) sending `data` from its top bit, on
one line or, `wide`, on four (a nibble a clock, its top bit on IO3), with `oe` which lines are
driven. A phase that is waiting when the last one ends follows it without a gap. SCK is high in
the second half of a cycle with `pulse`: every cycle of a `fast` phase, else every second one.

What comes back in a phase with `capture` is shifted into `rx`, from the one line or from four if
`wide_in`; `rx_done` is high for a cycle once it all has, with `rx` holding it until the next
such phase's data arrive. `dq_i` has the data for a `pulse` `LATENCY` cycles after it.

`abort` forgets everything under way.
"""

from amaranth import *
from amaranth.lib import data, stream, wiring
from amaranth.lib.wiring import In, Out

__all__ = ["Phase", "Serialiser", "PulsedClock", "SINGLE_OE"]

SINGLE_OE = 0b1101      # IO3..IO0 with data on one line: WP# and HOLD# driven too, IO1 the flash's

Phase = data.StructLayout({
    "data":    32,
    "clocks":  6,
    "wide":    1,
    "oe":      4,
    "fast":    1,
    "capture": 1,
    "wide_in": 1,
})


class Serialiser(wiring.Component):
    LATENCY = 2

    phases:  In(stream.Signature(Phase))
    abort:   In(1)
    rx:      Out(32)
    rx_done: Out(1)
    pulse:   Out(1)
    dq_o:    Out(4, init=0b1100)
    dq_oe:   Out(4, init=SINGLE_OE)
    dq_i:    In(4)

    def elaborate(self, platform):
        m = Module()
        now = Signal(Phase, init={"oe": SINGLE_OE})
        left = Signal(6)                    # clocks
        half = Signal()                     # the second cycle of a slow clock

        m.d.comb += self.pulse.eq((left != 0) & (now.fast | half))
        m.d.sync += half.eq((left != 0) & ~self.pulse)
        last = self.pulse & (left == 1)

        # Out: a clock's data from the end of the one before.
        m.d.comb += [
            self.dq_oe.eq(now.oe),
            self.dq_o.eq(Mux(now.wide, now.data[-4:], Cat(now.data[-1], C(0b110, 3)))),
            self.phases.ready.eq((left == 0) | last),
        ]
        with m.If(self.pulse):
            m.d.sync += [left.eq(left - 1),
                         now.data.eq(Mux(now.wide, now.data << 4, now.data << 1))]
        with m.If(self.phases.ready & self.phases.valid):
            m.d.sync += [now.eq(self.phases.payload), left.eq(self.phases.payload.clocks)]

        # In: each clock's part, following its data through the pins' registers.
        arriving = Signal(data.ArrayLayout(
            data.StructLayout({"valid": 1, "wide": 1, "last": 1}), self.LATENCY))
        m.d.sync += [
            arriving[0].valid.eq(self.pulse & now.capture),
            arriving[0].wide.eq(now.wide_in),
            arriving[0].last.eq(last),
        ]
        for a, b in zip(range(self.LATENCY), range(1, self.LATENCY)):
            m.d.sync += arriving[b].eq(arriving[a])
        arrived = arriving[self.LATENCY - 1]
        with m.If(arrived.valid):
            m.d.sync += self.rx.eq(Mux(arrived.wide, Cat(self.dq_i, self.rx),
                                       Cat(self.dq_i[1], self.rx)))
        m.d.sync += self.rx_done.eq(arrived.valid & arrived.last)

        with m.If(self.abort):
            m.d.sync += [left.eq(0), half.eq(0), now.oe.eq(SINGLE_OE), now.wide.eq(0),
                         self.rx_done.eq(0)]
            m.d.sync += [arriving[n].valid.eq(0) for n in range(self.LATENCY)]
        return m


class PulsedClock(wiring.Component):
    """A clock pin at up to the `sync` clock itself: `o` is high in the second half of a cycle
    with `pulse`. Two flip-flops, one on each edge of `sync`, of which one changes at a time, so
    the XOR of them has no glitches."""
    pulse: In(1)
    o:     Out(1)

    def elaborate(self, platform):
        m = Module()
        m.domains.half = half = ClockDomain("half", local=True, clk_edge="neg")
        m.d.comb += [half.clk.eq(ClockSignal("sync")), half.rst.eq(ResetSignal("sync"))]
        rise, fall = Signal(), Signal()
        m.d.half += rise.eq(rise ^ self.pulse)
        m.d.sync += fall.eq(fall ^ self.pulse)
        m.d.comb += self.o.eq(rise ^ fall)
        return m
